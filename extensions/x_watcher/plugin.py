"""X (Twitter) 账号盯梢与推文速读拓展：免 Key 解析 X 链接 + 官方 X API v2 增量盯梢与聊天直接派任务。"""

from __future__ import annotations

import datetime
import logging
import re
import time
from collections import OrderedDict
from typing import Any, Callable
from urllib.parse import urlparse

import aiohttp

from dafeiyu_lite.integrations.base import (
    ActionResult,
    ActionSpec,
    BaseIntegration,
    IntegrationContext,
    PERMISSION_OWNER_WRITE,
    PERMISSION_PERSONAL_READ,
    PERMISSION_PUBLIC_QUERY,
)
from dafeiyu_lite.qq_media import image_extension

logger = logging.getLogger(__name__)

_UA = "dafeiyu-lite/x-watcher (+https://github.com/Zuo-yan/dafeiyu-lite)"
_TWEET_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x|twitter|fxtwitter|vxtwitter|fixupx)\.com/"
    r"([A-Za-z0-9_]{1,15})/status/(\d{5,25})",
    re.IGNORECASE,
)
_PROFILE_URL_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})(?:[/?#]|$)",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_TCO_URL_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+", re.IGNORECASE)
_ANY_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_FX_CACHE_TTL_SEC = 600.0
_FX_CACHE_MAX = 48
_MANUAL_CHECK_COOLDOWN_SEC = 45.0
_MAX_MEDIA_BYTES = 3584 * 1024  # 3.5 MiB
_ALLOWED_MEDIA_HOSTS = frozenset({"pbs.twimg.com", "ton.twimg.com"})

_EXT_TO_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class _XApiFatalError(RuntimeError):
    """触发自动暂停盯梢的致命 API 错误（如 402 余额耗尽或 401 Token 失效）。"""


class _XApiTransientError(RuntimeError):
    """临时可重试 API 错误（如 429 频控或网络超时）。"""


def _normalize_handle(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    m = _PROFILE_URL_RE.search(txt)
    if m:
        cand = m.group(1)
        if cand.lower() not in ("i", "home", "explore", "search", "notifications", "messages", "settings"):
            txt = cand
    txt = txt.lstrip("@").strip()
    if not _HANDLE_RE.fullmatch(txt):
        return ""
    return txt


def _clean_tweet_text(text: str, *, max_len: int = 320) -> str:
    clean = _TCO_URL_RE.sub("", str(text or ""))
    clean = _ANY_URL_RE.sub("[外链]", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > max_len:
        return clean[: max_len - 1].rstrip() + "…"
    return clean


def _fmt_count(val: Any) -> str:
    try:
        n = int(val or 0)
    except (TypeError, ValueError):
        return "0"
    if n >= 10000:
        return f"{n / 10000:.1f}万"
    return str(n)


def _match_topic_filter(text: str, topic_filter: str) -> bool:
    raw = str(topic_filter or "").strip()
    if not raw:
        return True
    tokens = [t.strip().lower() for t in re.split(r"[,，|/\s]+", raw) if t.strip()]
    if not tokens:
        return True
    low = str(text or "").lower()
    return any(tok in low for tok in tokens)


def _parse_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or val == "":
        return default
    low = str(val).strip().lower()
    if low in ("1", "true", "yes", "on", "是"):
        return True
    if low in ("0", "false", "no", "off", "否"):
        return False
    return default


def _build_exclude_param(exclude_retweets: bool, exclude_replies: bool) -> str:
    parts: list[str] = []
    if exclude_retweets:
        parts.append("retweets")
    if exclude_replies:
        parts.append("replies")
    return ",".join(parts)


class XWatcherIntegration(BaseIntegration):
    """X (Twitter) 账号盯梢与单条推文解析拓展插件。"""

    service_id = "x_watcher"
    display_name = "X (Twitter) 账号盯梢与推文速读"
    plugin_version = "1.0.0"
    region = "global"
    auth_mode = "api_key"
    category = "social"
    description = (
        "免 Key 即可自动读懂聊天中发来的 x.com / twitter.com 推文链接与引用内容；"
        "配置官方 X API v2 Bearer Token 后，支持在主人私聊中直接派任务盯着 1~5 个 X 账号"
        "（基于 since_id 增量轮询，无新帖 0 费用），有新动态时在聊天中自然顺带提一嘴或随时回顾。"
    )
    is_personal_ambient = True

    def __init__(self) -> None:
        self._fx_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._manual_cooldowns: dict[str, float] = {}
        self._daily_utc_date: str = ""
        self._daily_fetched_posts: int = 0
        # 供单元测试覆写指向本地 mock HTTP 服务
        self._fxtwitter_base: str = "https://api.fxtwitter.com"
        self._x_api_base: str = "https://api.x.com/2"
        self._allow_local_urls: bool = False

    def default_config(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "allow_in_group": False,
            "poll_interval_minutes": "10",
            "max_watched_accounts": "3",
            "daily_post_cap": "50",
            "default_exclude": "retweets,replies",
            "auto_parse_links": "on",
            "send_media": "on_request",
        }

    def config_schema(self) -> list[dict[str, Any]]:
        return [
            {
                "key": "poll_interval_minutes",
                "label": "后台增量巡检频率（since_id 无新帖不扣费）",
                "type": "select",
                "default": "10",
                "options": [
                    {"value": "5", "label": "每 5 分钟检查一次（最及时）"},
                    {"value": "10", "label": "每 10 分钟检查一次（推荐）"},
                    {"value": "15", "label": "每 15 分钟检查一次"},
                    {"value": "30", "label": "每 30 分钟检查一次（最省流）"},
                ],
            },
            {
                "key": "max_watched_accounts",
                "label": "最多同时盯梢的 X 账号数",
                "type": "select",
                "default": "3",
                "options": [
                    {"value": "2", "label": "最多 2 个账号"},
                    {"value": "3", "label": "最多 3 个账号（推荐）"},
                    {"value": "5", "label": "最多 5 个账号"},
                ],
            },
            {
                "key": "daily_post_cap",
                "label": "每日拉取推文硬上限（防突发刷屏超额）",
                "type": "select",
                "default": "50",
                "options": [
                    {"value": "20", "label": "每天最多 20 条（约 $0.10/天上限）"},
                    {"value": "50", "label": "每天最多 50 条（约 $0.25/天上限，推荐）"},
                    {"value": "100", "label": "每天最多 100 条（约 $0.50/天上限）"},
                ],
            },
            {
                "key": "default_exclude",
                "label": "默认过滤策略（服务端过滤，被过滤项不扣费）",
                "type": "select",
                "default": "retweets,replies",
                "options": [
                    {"value": "retweets,replies", "label": "仅看原创推文（过滤转发与回复，最省钱推荐）"},
                    {"value": "retweets", "label": "原创 + 回复（过滤纯转发）"},
                    {"value": "none", "label": "全部动态（含转发与回复）"},
                ],
            },
            {
                "key": "auto_parse_links",
                "label": "推文链接自动预解析（免 Key 可用）",
                "type": "select",
                "default": "on",
                "options": [
                    {"value": "on", "label": "自动预解析聊天中的 x.com / twitter.com 链接（推荐）"},
                    {"value": "off", "label": "关闭自动预解析（仅按需读取）"},
                ],
            },
            {
                "key": "send_media",
                "label": "推文配图发送策略（经 QQ 富媒体直发）",
                "type": "select",
                "default": "on_request",
                "options": [
                    {"value": "on_request", "label": "仅用户明确要求看配图时附带（推荐）"},
                    {"value": "off", "label": "仅文字摘要，不发图片"},
                ],
            },
        ]

    def secret_fields(self) -> list[dict[str, str]]:
        return [
            {
                "key": "bearer_token",
                "label": "X API v2 Bearer Token（选填；留空仍可免 Key 解析 X 链接）",
                "placeholder": "在此粘贴 X Developer Console 生成的 App Bearer Token（留空不覆盖已有值）",
            },
        ]

    def setup_guide(self) -> dict[str, Any]:
        return {
            "title": "X (Twitter) 盯梢与推文解析接入指南",
            "summary": (
                "支持「免 Key 链接速读」与「官方 X API v2 账号盯梢」两档用法：不填密钥就能在聊天里直接读懂你发来的 X 推文链接；"
                "填入 X Developer Console 按量付费（Pay-Per-Use）的 Bearer Token 后，即可在主人私聊里直接吩咐大肥鱼盯着 1~5 个账号的新消息。"
            ),
            "modes": [
                {
                    "badge": "免 Key 即用",
                    "title": "聊天发 X 链接自动读懂",
                    "items": [
                        "发来任意 x.com / twitter.com 推文链接时自动拉取正文、引用推文与互动数",
                        "无需登录、零封号风险，服务器位于美国俄勒冈直连稳定",
                    ],
                },
                {
                    "badge": "配 Token 解锁",
                    "title": "聊天派任务盯梢 1~5 个账号",
                    "items": [
                        "直接对大肥鱼说「帮我盯着 @OpenAI，只看原创」即可派发持续盯梢任务",
                        "采用官方 since_id 增量轮询：无新推文 0 费用，有新帖约 $0.005/条（盯 2 个号通常仅 $1~2/月）",
                        "抓到新动态后不会刷屏打扰，而在下次聊天合适时自然顺带提一嘴，或随问随答",
                    ],
                },
            ],
            "steps": [
                {
                    "title": "前往 X Developer Console 创建应用并充值少量按量额度",
                    "desc": "登录 X 开发者控制台，在 Billing 中启用 Pay-Per-Use（按量计费，无需订阅高价月费套餐），预充 $5 即可盯 1~2 个账号数月。",
                    "link_label": "打开 X Developer Console",
                    "link_url": "https://console.x.com/",
                },
                {
                    "title": "复制 App 的 Bearer Token 填回下方密钥栏",
                    "desc": "在项目的 Keys and Tokens 页面生成或复制 Bearer Token，粘贴到本页下方保存，点击「测试连接」验证通过即可。",
                },
                {
                    "title": "直接在 QQ 私聊里派任务",
                    "desc": "例如发送：「帮我盯着 @OpenAI 和 @GoogleDeepMind」、「你现在在盯哪几个号？」、「刚盯的账号发啥了？」或「别盯 @xxx 了」。",
                },
            ],
            "tip": (
                "安全与省钱提示：Bearer Token 仅保存在本地加密/隔离密钥文件，绝不提交到仓库；"
                "若余额耗尽（HTTP 402）或 Token 失效（401），盯梢任务会自动暂停并在控制台提示，绝不死循环报错。"
            ),
        }

    def is_configured(self, config: dict[str, Any], secrets: dict[str, str]) -> bool:
        # 免 Key 即可使用推文链接解析
        return True

    def list_actions(self) -> tuple[ActionSpec, ...]:
        return (
            ActionSpec(
                name="watch_account",
                description="主人派发盯梢任务：持续关注某个 X (Twitter) 账号的新推文（自动过滤转评省钱，支持关键词过滤）",
                permission=PERMISSION_OWNER_WRITE,
                params_hint='{"handle": "OpenAI", "topic_filter": "可选关键词过滤", "exclude_retweets": true, "exclude_replies": true}',
                needs_followup=False,
            ),
            ActionSpec(
                name="unwatch_account",
                description="取消盯梢某个 X (Twitter) 账号并移除该监控任务",
                permission=PERMISSION_OWNER_WRITE,
                params_hint='{"handle": "OpenAI"}',
                needs_followup=False,
            ),
            ActionSpec(
                name="pause_watch",
                description="暂停或恢复某个（或全部）X 账号盯梢任务",
                permission=PERMISSION_OWNER_WRITE,
                params_hint='{"handle": "留空则针对全部", "paused": true}',
                needs_followup=False,
            ),
            ActionSpec(
                name="list_watch_tasks",
                description="查看当前正在盯梢的所有 X 账号清单、过滤条件、巡检状态与未读条数",
                permission=PERMISSION_PERSONAL_READ,
                params_hint="{}",
                needs_followup=True,
            ),
            ActionSpec(
                name="check_account_now",
                description="立刻刷一眼某个或全部在盯 X 账号有没有新推文（受短冷却与日上限保护）",
                permission=PERMISSION_PERSONAL_READ,
                params_hint='{"handle": "可选，留空刷全部在盯账号"}',
                needs_followup=True,
            ),
            ActionSpec(
                name="recent_watch_updates",
                description="回顾/汇报最近抓到的 X 盯梢账号新动态（含刚顺带提过的历史记录）",
                permission=PERMISSION_PERSONAL_READ,
                params_hint='{"handle": "可选账号名", "include_read": true, "limit": 6}',
                needs_followup=True,
            ),
            ActionSpec(
                name="read_tweet",
                description="免 Key 读取单条 X (Twitter) 推文链接的正文、引用推文与互动数据（可选附带配图）",
                permission=PERMISSION_PUBLIC_QUERY,
                params_hint='{"url": "https://x.com/user/status/123456", "want_image": false}',
                needs_followup=True,
            ),
        )

    def get_cached_ambient(self, config: dict[str, Any]) -> str | None:
        hub = self.host_watch_hub()
        if hub is None:
            return None
        tasks = hub.list_tasks(plugin_id=self.service_id, status="active")
        if not tasks:
            return None
        labels = "、".join(str(t.get("target_label") or t.get("target_key")) for t in tasks[:5])
        unread = hub.count_unread(plugin_id=self.service_id)
        if unread > 0:
            return f"正在帮主人盯梢 {len(tasks)} 个 X 账号（{labels}），当前有 {unread} 条未汇报新动态"
        return f"正在帮主人盯梢 {len(tasks)} 个 X 账号（{labels}），暂无未汇报新动态"

    async def enrich_message(
        self,
        text: str,
        ctx: IntegrationContext,
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> str | None:
        if str(config.get("auto_parse_links") or "on") != "on":
            return None
        m = _TWEET_URL_RE.search(text or "")
        if not m:
            return None
        user, tweet_id = m.group(1), m.group(2)
        try:
            tw = await self._fetch_fxtwitter(user, tweet_id)
        except Exception as err:
            logger.debug("FxTwitter 预解析失败 (%s/%s): %s", user, tweet_id, err)
            return None
        return self._format_fx_tweet_summary(tw)

    # -------------------- 后台增量巡检入口 --------------------

    async def poll_watch_task(
        self,
        task: dict[str, Any],
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> dict[str, Any]:
        token = str(secrets.get("bearer_token") or "").strip()
        if not token:
            return {"events": [], "error": "未配置 X API v2 Bearer Token", "pause_task": True}

        cap = max(5, int(config.get("daily_post_cap") or 50))
        if self._daily_remaining(cap) <= 0:
            return {"events": [], "error": f"已达今日拉取上限（{cap} 条），明日自动恢复"}

        cursor = dict(task.get("cursor") or {})
        params = dict(task.get("params") or {})
        handle = str(task.get("target_key") or "").strip()
        label = str(task.get("target_label") or f"@{handle}").strip()

        try:
            user_id = str(cursor.get("user_id") or "").strip()
            if not user_id:
                user_info = await self._lookup_user_by_handle(token, handle)
                user_id = str(user_info["id"])
                cursor["user_id"] = user_id
                cursor["username"] = str(user_info.get("username") or handle)

            since_id = str(cursor.get("since_id") or "").strip()
            ex_rt = _parse_bool(params.get("exclude_retweets"), True)
            ex_rp = _parse_bool(params.get("exclude_replies"), True)
            exclude_str = _build_exclude_param(ex_rt, ex_rp)
            topic_filter = str(params.get("topic_filter") or "").strip()

            tweets = await self._fetch_user_tweets(
                token,
                user_id,
                since_id=since_id,
                exclude=exclude_str,
                max_results=5,
            )
        except _XApiFatalError as err:
            return {"events": [], "cursor": cursor, "pause_task": True, "error": str(err)}
        except _XApiTransientError as err:
            return {"events": [], "cursor": cursor, "pause_task": False, "error": str(err)}

        if not tweets:
            return {"events": [], "cursor": cursor, "error": ""}

        self._record_daily_fetched(len(tweets))
        # X API 返回按时间倒序（索引 0 最新）
        newest_id = str(tweets[0].get("id") or "").strip()
        if newest_id:
            cursor["since_id"] = newest_id

        # 首次无 since_id 时仅立锚点，避免将陈旧历史一股脑当作未读新帖
        if not since_id:
            return {"events": [], "cursor": cursor, "error": ""}

        username = str(cursor.get("username") or handle).lstrip("@")
        new_events: list[dict[str, Any]] = []
        for tw in reversed(tweets):
            tid = str(tw.get("id") or "").strip()
            if not tid:
                continue
            raw_text = self._extract_v2_tweet_text(tw)
            if not raw_text:
                continue
            if not _match_topic_filter(raw_text, topic_filter):
                continue
            clean = _clean_tweet_text(raw_text, max_len=280)
            new_events.append(
                {
                    "event_uid": f"x:{tid}",
                    "author": f"@{username}",
                    "summary": clean,
                    "raw_text": raw_text[:1200],
                    "source_url": f"https://x.com/{username}/status/{tid}",
                    "published_at": str(tw.get("created_at") or ""),
                }
            )
        return {"events": new_events, "cursor": cursor, "error": ""}

    # -------------------- 动作执行（聊天派任务 & 查询） --------------------

    async def execute_action(
        self,
        action: str,
        params: dict[str, Any],
        ctx: IntegrationContext,
        config: dict[str, Any],
        secrets: dict[str, str],
        update_config: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> ActionResult:
        if action == "read_tweet":
            return await self._act_read_tweet(params, config)
        if action == "watch_account":
            return await self._act_watch_account(params, config, secrets)
        if action == "unwatch_account":
            return self._act_unwatch_account(params)
        if action == "pause_watch":
            return self._act_pause_watch(params)
        if action == "list_watch_tasks":
            return self._act_list_watch_tasks()
        if action == "check_account_now":
            return await self._act_check_account_now(params, config, secrets)
        if action == "recent_watch_updates":
            return self._act_recent_watch_updates(params)
        return ActionResult(ok=False, summary=f"未知 X 盯梢动作：{action}", error="unknown_action")

    async def _act_read_tweet(self, params: dict[str, Any], config: dict[str, Any]) -> ActionResult:
        raw_url = str(params.get("url") or params.get("query") or "").strip()
        m = _TWEET_URL_RE.search(raw_url)
        if not m:
            return ActionResult(ok=False, summary="请提供完整的 x.com 或 twitter.com 推文链接", error="invalid_url")
        user, tweet_id = m.group(1), m.group(2)
        try:
            tw = await self._fetch_fxtwitter(user, tweet_id)
        except Exception as err:
            return ActionResult(ok=False, summary=f"读取该条推文失败：{err}", error=str(err))
        summary = self._format_fx_tweet_summary(tw)
        media_bytes: bytes | None = None
        media_mime = ""
        media_caption = ""
        want_img = _parse_bool(params.get("want_image"), False)
        if want_img and str(config.get("send_media") or "on_request") != "off":
            photo_url = self._first_fx_photo_url(tw)
            if photo_url:
                media_bytes, media_mime = await self._download_allowed_media(photo_url)
                if media_bytes:
                    media_caption = f"@{tw.get('author_handle') or user} 推文配图"
        return ActionResult(
            ok=True,
            summary=summary,
            data={"tweet_id": tweet_id, "author": tw.get("author_handle") or user},
            needs_followup=True,
            media_bytes=media_bytes,
            media_mime=media_mime,
            media_caption=media_caption,
        )

    async def _act_watch_account(
        self,
        params: dict[str, Any],
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        token = str(secrets.get("bearer_token") or "").strip()
        if not token:
            return ActionResult(
                ok=False,
                summary="还没配置 X API v2 Bearer Token，先到控制台「拓展 → X 账号盯梢」填好 Token 就能帮主人盯账号啦",
                error="missing_bearer_token",
            )
        handle = _normalize_handle(str(params.get("handle") or params.get("username") or params.get("query") or ""))
        if not handle:
            return ActionResult(
                ok=False,
                summary="请告诉我准确的 X 账号名（如 @OpenAI 或主页链接，仅限字母/数字/下划线）",
                error="invalid_handle",
            )
        low_key = handle.lower()
        existing = hub.get_task_by_target(self.service_id, "x_account", low_key)
        max_accounts = max(1, min(10, int(config.get("max_watched_accounts") or 3)))
        all_tasks = hub.list_tasks(plugin_id=self.service_id)
        if existing is None and len(all_tasks) >= max_accounts:
            cur_list = "、".join(t.get("target_label") or t.get("target_key") for t in all_tasks)
            return ActionResult(
                ok=False,
                summary=f"最多同时盯梢 {max_accounts} 个 X 账号（当前：{cur_list}），请先取消一个或在控制台调高上限",
                error="max_accounts_reached",
            )

        default_ex = str(config.get("default_exclude") or "retweets,replies")
        ex_rt = _parse_bool(params.get("exclude_retweets"), "retweets" in default_ex)
        ex_rp = _parse_bool(params.get("exclude_replies"), "replies" in default_ex)
        topic_filter = str(params.get("topic_filter") or params.get("keyword") or "").strip()[:80]
        interval_sec = max(300, int(config.get("poll_interval_minutes") or 10) * 60)

        cursor = dict(existing.get("cursor") or {}) if existing else {}
        latest_preview = ""
        try:
            if not cursor.get("user_id"):
                user_info = await self._lookup_user_by_handle(token, handle)
                cursor["user_id"] = str(user_info["id"])
                cursor["username"] = str(user_info.get("username") or handle)
                cursor["display_name"] = str(user_info.get("name") or cursor["username"])
            if not cursor.get("since_id"):
                exclude_str = _build_exclude_param(ex_rt, ex_rp)
                recent = await self._fetch_user_tweets(
                    token,
                    str(cursor["user_id"]),
                    since_id="",
                    exclude=exclude_str,
                    max_results=5,
                )
                if recent:
                    self._record_daily_fetched(len(recent))
                    cursor["since_id"] = str(recent[0].get("id") or "")
                    latest_preview = _clean_tweet_text(self._extract_v2_tweet_text(recent[0]), max_len=100)
        except (_XApiFatalError, _XApiTransientError, ValueError) as err:
            return ActionResult(ok=False, summary=f"添加盯梢 @{handle} 失败：{err}", error=str(err))

        username = str(cursor.get("username") or handle)
        task_params = {
            "exclude_retweets": ex_rt,
            "exclude_replies": ex_rp,
            "topic_filter": topic_filter,
        }
        task = hub.upsert_task(
            plugin_id=self.service_id,
            task_type="x_account",
            target_key=low_key,
            target_label=f"@{username}",
            params=task_params,
            cursor=cursor,
            status="active",
            poll_interval_sec=interval_sec,
        )
        mode_note = "仅原创" if (ex_rt and ex_rp) else ("不含转发" if ex_rt else "全部动态")
        filter_note = f"，关键词过滤「{topic_filter}」" if topic_filter else ""
        preview_note = f"；最近一条参考：{latest_preview}" if latest_preview else ""
        return ActionResult(
            ok=True,
            summary=(
                f"已开始盯梢 @{username}（{mode_note}{filter_note}，每 {interval_sec // 60} 分钟增量巡检，"
                f"之后有新推文会在聊天合适时顺带提一嘴{preview_note}）"
            ),
            data={"task_id": task["id"], "handle": username},
            needs_followup=False,
        )

    def _act_unwatch_account(self, params: dict[str, Any]) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        handle = _normalize_handle(str(params.get("handle") or params.get("username") or params.get("query") or ""))
        if not handle:
            return ActionResult(ok=False, summary="请告诉我需要取消盯梢的 X 账号名", error="invalid_handle")
        task = hub.get_task_by_target(self.service_id, "x_account", handle.lower())
        if task is None:
            return ActionResult(ok=False, summary=f"当前盯梢清单里没有 @{handle}", error="not_found")
        hub.delete_task(task["id"])
        return ActionResult(ok=True, summary=f"已取消盯梢 {task['target_label']} 并清理该任务", needs_followup=False)

    def _act_pause_watch(self, params: dict[str, Any]) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        paused = _parse_bool(params.get("paused"), True)
        new_status = "paused" if paused else "active"
        raw_handle = str(params.get("handle") or "").strip()
        if raw_handle:
            handle = _normalize_handle(raw_handle)
            task = hub.get_task_by_target(self.service_id, "x_account", handle.lower()) if handle else None
            if task is None:
                return ActionResult(ok=False, summary=f"未找到盯梢账号 @{raw_handle.lstrip('@')}", error="not_found")
            hub.set_task_status(task["id"], new_status)
            verb = "暂停" if paused else "恢复"
            return ActionResult(ok=True, summary=f"已{verb}盯梢 {task['target_label']}", needs_followup=False)
        tasks = hub.list_tasks(plugin_id=self.service_id)
        if not tasks:
            return ActionResult(ok=False, summary="当前没有任何 X 盯梢任务", error="empty")
        for t in tasks:
            hub.set_task_status(t["id"], new_status)
        verb = "暂停" if paused else "恢复"
        return ActionResult(ok=True, summary=f"已{verb}全部 {len(tasks)} 个 X 盯梢任务", needs_followup=False)

    def _act_list_watch_tasks(self) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        tasks = hub.list_tasks(plugin_id=self.service_id)
        if not tasks:
            return ActionResult(
                ok=True,
                summary="目前还没有任何 X 账号盯梢任务。主人可以随时直接说「帮我盯着 @账号名」来派发任务。",
                needs_followup=True,
            )
        lines: list[str] = []
        for t in tasks:
            st = {"active": "运行中", "paused": "已暂停", "error": "异常"}.get(t.get("status", ""), t.get("status", ""))
            p = t.get("params") or {}
            filt = f"，过滤词：{p['topic_filter']}" if p.get("topic_filter") else ""
            err = f"，最近提示：{t['last_error']}" if t.get("last_error") else ""
            unread = len(hub.list_events(plugin_id=self.service_id, task_id=t["id"], unread_only=True, limit=20))
            lines.append(
                f"- {t['target_label']}（{st}，每 {int(t.get('poll_interval_sec') or 600) // 60} 分钟检查"
                f"{filt}，未汇报 {unread} 条{err}）"
            )
        return ActionResult(
            ok=True,
            summary=f"当前共有 {len(tasks)} 个 X 盯梢任务：\n" + "\n".join(lines),
            data={"count": len(tasks)},
            needs_followup=True,
        )

    async def _act_check_account_now(
        self,
        params: dict[str, Any],
        config: dict[str, Any],
        secrets: dict[str, str],
    ) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        token = str(secrets.get("bearer_token") or "").strip()
        if not token:
            return ActionResult(
                ok=False,
                summary="还没配置 X API v2 Bearer Token，暂时无法拉取账号最新推文",
                error="missing_bearer_token",
            )
        raw_handle = str(params.get("handle") or params.get("username") or "").strip()
        if raw_handle:
            handle = _normalize_handle(raw_handle)
            task = hub.get_task_by_target(self.service_id, "x_account", handle.lower()) if handle else None
            tasks = [task] if task is not None else []
            if not tasks:
                return ActionResult(
                    ok=False,
                    summary=f"@{raw_handle.lstrip('@')} 还没加入盯梢列表，要先让我盯着它吗？",
                    error="not_watched",
                )
        else:
            tasks = hub.list_tasks(plugin_id=self.service_id, status="active")
            if not tasks:
                return ActionResult(ok=False, summary="当前没有运行中的 X 盯梢任务", error="empty")

        now_ts = time.time()
        new_lines: list[str] = []
        notes: list[str] = []
        mark_ids: list[int] = []
        for task in tasks:
            cd_key = str(task["target_key"])
            last_manual = self._manual_cooldowns.get(cd_key, 0.0)
            if (now_ts - last_manual) < _MANUAL_CHECK_COOLDOWN_SEC:
                notes.append(f"{task['target_label']} 刚刷新过，使用最近缓存结果")
                continue
            self._manual_cooldowns[cd_key] = now_ts
            res = await self.poll_watch_task(task, config, secrets)
            cursor = res.get("cursor") if isinstance(res.get("cursor"), dict) else None
            err = str(res.get("error") or "").strip()
            pause_task = bool(res.get("pause_task"))
            inserted = hub.add_events(
                task_id=task["id"],
                plugin_id=self.service_id,
                events=res.get("events") or [],
                now=now_ts,
            )
            hub.update_task_state(
                task["id"],
                status="paused" if pause_task else None,
                cursor=cursor,
                last_checked_at=now_ts,
                last_error=err,
            )
            if err:
                notes.append(f"{task['target_label']}：{err}")
            for ev in inserted:
                mark_ids.append(int(ev["id"]))
                new_lines.append(f"- [{ev['author']}] {ev['summary']}")

        if mark_ids:
            hub.mark_delivered(mark_ids, via="chat_query")
            summary = f"刚刚刷到 {len(new_lines)} 条新推文：\n" + "\n".join(new_lines)
            if notes:
                summary += "\n附加说明：" + "；".join(notes)
            return ActionResult(ok=True, summary=summary, needs_followup=True)

        # 没有新推文时顺带附带最近 3 条已存动态方便参考
        recent_evs = hub.list_events(plugin_id=self.service_id, limit=3)
        if recent_evs:
            rec_lines = [f"- [{ev['author']}] {ev['summary']}" for ev in recent_evs]
            unread_ids = [int(ev["id"]) for ev in recent_evs if not ev.get("delivered_via")]
            if unread_ids:
                hub.mark_delivered(unread_ids, via="chat_query")
            extra = f"（{'；'.join(notes)}）" if notes else ""
            return ActionResult(
                ok=True,
                summary=f"刚帮你刷了一遍，暂时没有比上次更新的新推文{extra}。最近记录的动态如下：\n" + "\n".join(rec_lines),
                needs_followup=True,
            )
        extra = f"：{'；'.join(notes)}" if notes else ""
        return ActionResult(ok=True, summary=f"刚帮你刷了一遍，所盯账号目前还没有新推文{extra}。", needs_followup=True)

    def _act_recent_watch_updates(self, params: dict[str, Any]) -> ActionResult:
        hub = self.host_watch_hub()
        if hub is None:
            return ActionResult(ok=False, summary="当前运行环境未启用任务盯梢底座", error="no_watch_hub")
        raw_handle = str(params.get("handle") or "").strip()
        task_id: int | None = None
        if raw_handle:
            handle = _normalize_handle(raw_handle)
            task = hub.get_task_by_target(self.service_id, "x_account", handle.lower()) if handle else None
            if task is None:
                return ActionResult(ok=False, summary=f"盯梢列表里没有 @{raw_handle.lstrip('@')}", error="not_found")
            task_id = int(task["id"])
        include_read = _parse_bool(params.get("include_read"), True)
        limit = max(1, min(12, int(params.get("limit") or 6)))
        events = hub.list_events(
            plugin_id=self.service_id,
            task_id=task_id,
            unread_only=not include_read,
            limit=limit,
        )
        if not events:
            return ActionResult(ok=True, summary="最近没有记录到新的 X 盯梢动态。", needs_followup=True)
        unread_ids = [int(ev["id"]) for ev in events if not ev.get("delivered_via")]
        if unread_ids:
            hub.mark_delivered(unread_ids, via="chat_query")
        lines = []
        for ev in events:
            tag = "新" if not ev.get("delivered_via") else "已提"
            pub = f" · {ev['published_at'][:16].replace('T', ' ')}" if ev.get("published_at") else ""
            lines.append(f"- [{tag}][{ev['author']}{pub}] {ev['summary']}")
        return ActionResult(
            ok=True,
            summary=f"最近 {len(lines)} 条 X 盯梢动态（回复主人时请自然概括，勿贴原始网址）：\n" + "\n".join(lines),
            needs_followup=True,
        )

    # -------------------- 连通性测试 --------------------

    async def test_connection(self, config: dict[str, Any], secrets: dict[str, str]) -> dict[str, Any]:
        token = str(secrets.get("bearer_token") or "").strip()
        hub = self.host_watch_hub()
        task_cnt = len(hub.list_tasks(plugin_id=self.service_id)) if hub is not None else 0
        if not token:
            return {
                "ok": True,
                "detail": (
                    "当前处于「免 Key 链接解析模式」：可直接读懂聊天发来的 x.com / twitter.com 推文链接。"
                    "如需解锁账号盯梢与聊天派任务，请填写 X API v2 Bearer Token 后再次测试。"
                ),
            }
        try:
            info = await self._lookup_user_by_handle(token, "X")
        except (_XApiFatalError, _XApiTransientError, ValueError) as err:
            return {"ok": False, "detail": f"X API v2 Bearer Token 验证失败：{err}"}
        return {
            "ok": True,
            "detail": (
                f"X API v2 连接正常（验证账号 @{info.get('username') or 'X'} 成功），"
                f"当前已派发 {task_cnt} 个盯梢任务，今日已拉取 {self._daily_fetched_posts} 条。"
            ),
        }

    # -------------------- HTTP 底层辅助 --------------------

    def _daily_remaining(self, cap: int) -> int:
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        if self._daily_utc_date != today:
            self._daily_utc_date = today
            self._daily_fetched_posts = 0
        return max(0, cap - self._daily_fetched_posts)

    def _record_daily_fetched(self, count: int) -> None:
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        if self._daily_utc_date != today:
            self._daily_utc_date = today
            self._daily_fetched_posts = 0
        self._daily_fetched_posts += max(0, int(count))

    async def _x_api_get(
        self,
        token: str,
        path: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._x_api_base.rstrip('/')}/{path.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": _UA,
            "Accept": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url, params=params) as resp:
                raw_text = await resp.text()
                if resp.status == 402:
                    raise _XApiFatalError(
                        "X API 预充额度已耗尽（HTTP 402），已自动暂停盯梢，请前往 console.x.com 充值"
                    )
                if resp.status in (401, 403):
                    raise _XApiFatalError(
                        f"X API Bearer Token 无效或缺少读取权限（HTTP {resp.status}），已自动暂停盯梢"
                    )
                if resp.status == 429:
                    raise _XApiTransientError("触发 X API 速率限制（HTTP 429），本轮已跳过")
                if resp.status >= 500:
                    raise _XApiTransientError(f"X API 服务临时不可用（HTTP {resp.status}）")
                if resp.status != 200:
                    raise ValueError(f"HTTP {resp.status}: {raw_text[:160]}")
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    raise ValueError("X API 返回结构异常")
                return data

    async def _lookup_user_by_handle(self, token: str, handle: str) -> dict[str, Any]:
        data = await self._x_api_get(token, f"users/by/username/{handle}")
        user = data.get("data")
        if not isinstance(user, dict) or not user.get("id"):
            errs = data.get("errors")
            detail = errs[0].get("detail") if (isinstance(errs, list) and errs and isinstance(errs[0], dict)) else "账号不存在或不可访问"
            raise ValueError(str(detail))
        return user

    async def _fetch_user_tweets(
        self,
        token: str,
        user_id: str,
        *,
        since_id: str = "",
        exclude: str = "retweets,replies",
        max_results: int = 5,
    ) -> list[dict[str, Any]]:
        q: dict[str, str] = {
            "max_results": str(max(5, min(20, int(max_results or 5)))),
            "tweet.fields": "created_at,public_metrics,note_tweet,referenced_tweets",
        }
        if since_id:
            q["since_id"] = since_id
        if exclude:
            q["exclude"] = exclude
        data = await self._x_api_get(token, f"users/{user_id}/tweets", params=q)
        rows = data.get("data")
        return rows if isinstance(rows, list) else []

    @staticmethod
    def _extract_v2_tweet_text(tw: dict[str, Any]) -> str:
        note = tw.get("note_tweet")
        if isinstance(note, dict) and note.get("text"):
            return str(note["text"]).strip()
        return str(tw.get("text") or "").strip()

    async def _fetch_fxtwitter(self, user: str, tweet_id: str) -> dict[str, Any]:
        cache_key = f"{user.lower()}/{tweet_id}"
        now_ts = time.time()
        cached = self._fx_cache.get(cache_key)
        if cached and (now_ts - cached[0]) < _FX_CACHE_TTL_SEC:
            self._fx_cache.move_to_end(cache_key)
            return cached[1]

        url = f"{self._fxtwitter_base.rstrip('/')}/{user}/status/{tweet_id}"
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _UA}) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    raise ValueError(f"FxTwitter 返回 HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        tw = payload.get("tweet") if isinstance(payload, dict) else None
        if not isinstance(tw, dict):
            raise ValueError("未找到该条推文内容")
        author = tw.get("author") if isinstance(tw.get("author"), dict) else {}
        quote = tw.get("quote") if isinstance(tw.get("quote"), dict) else None
        quote_author = (quote.get("author") or {}) if isinstance(quote, dict) else {}
        media = tw.get("media") if isinstance(tw.get("media"), dict) else {}
        photos = media.get("photos") if isinstance(media.get("photos"), list) else []
        parsed = {
            "id": str(tw.get("id") or tweet_id),
            "author_name": str(author.get("name") or "").strip(),
            "author_handle": str(author.get("screen_name") or user).strip(),
            "text": str(tw.get("text") or "").strip(),
            "created_at": str(tw.get("created_at") or "").strip(),
            "likes": tw.get("likes", 0),
            "retweets": tw.get("retweets", 0),
            "replies": tw.get("replies", 0),
            "views": tw.get("views", 0),
            "quote_author": str(quote_author.get("screen_name") or "").strip() if quote else "",
            "quote_text": str(quote.get("text") or "").strip() if quote else "",
            "photo_urls": [str(p.get("url") or "") for p in photos if isinstance(p, dict) and p.get("url")],
            "video_count": len(media.get("videos") or []) if isinstance(media.get("videos"), list) else 0,
        }
        self._fx_cache[cache_key] = (now_ts, parsed)
        while len(self._fx_cache) > _FX_CACHE_MAX:
            self._fx_cache.popitem(last=False)
        return parsed

    @staticmethod
    def _format_fx_tweet_summary(tw: dict[str, Any]) -> str:
        name = tw.get("author_name") or ""
        handle = tw.get("author_handle") or ""
        who = f"{name} (@{handle})" if (name and handle and name.lower() != handle.lower()) else f"@{handle or name}"
        body = _clean_tweet_text(tw.get("text") or "", max_len=360)
        stats: list[str] = []
        if tw.get("likes"):
            stats.append(f"赞 {_fmt_count(tw['likes'])}")
        if tw.get("retweets"):
            stats.append(f"转 {_fmt_count(tw['retweets'])}")
        if tw.get("replies"):
            stats.append(f"评 {_fmt_count(tw['replies'])}")
        stat_str = f"（{' / '.join(stats)}）" if stats else ""
        media_notes: list[str] = []
        if tw.get("photo_urls"):
            media_notes.append(f"{len(tw['photo_urls'])}张配图")
        if tw.get("video_count"):
            media_notes.append(f"{tw['video_count']}段视频")
        media_str = f" [{'、'.join(media_notes)}]" if media_notes else ""
        quote_str = ""
        if tw.get("quote_text"):
            qa = f"@{tw['quote_author']}：" if tw.get("quote_author") else ""
            quote_str = f" | 引用 {qa}{_clean_tweet_text(tw['quote_text'], max_len=140)}"
        return f"X 推文 · {who}{stat_str}{media_str}：{body}{quote_str}"

    @staticmethod
    def _first_fx_photo_url(tw: dict[str, Any]) -> str:
        urls = tw.get("photo_urls")
        if isinstance(urls, list) and urls:
            return str(urls[0]).strip()
        return ""

    async def _download_allowed_media(self, url: str) -> tuple[bytes | None, str]:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not self._allow_local_urls:
            if parsed.scheme != "https" or host not in _ALLOWED_MEDIA_HOSTS:
                return None, ""
        try:
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _UA}) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None, ""
                    buf = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        buf.extend(chunk)
                        if len(buf) > _MAX_MEDIA_BYTES:
                            return None, ""
                    raw = bytes(buf)
        except Exception:
            return None, ""
        ext = image_extension(raw)
        if ext in _EXT_TO_MIME:
            return raw, _EXT_TO_MIME[ext]
        return None, ""


def create_integration() -> BaseIntegration:
    return XWatcherIntegration()
