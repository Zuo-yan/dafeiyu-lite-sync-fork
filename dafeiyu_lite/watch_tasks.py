"""通用聊天派任务与盯梢动态播报底座（供 X 盯梢 / GitHub / B站 / 定时提醒等拓展统一复用）。"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import re
import time
from typing import Any

from .storage import LiteStore

logger = logging.getLogger(__name__)

_URL_STRIP_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{3,}|[\u4e00-\u9fff]{2,}")


def _clean_mention_text(text: str) -> str:
    return _URL_STRIP_RE.sub("", str(text or "")).strip()


def _format_relative_age(ts: float, now_ts: float) -> str:
    delta = max(0.0, now_ts - float(ts or 0.0))
    if delta < 90:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)}分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)}小时前"
    return f"{int(delta // 86400)}天前"


class WatchTaskHub:
    """统一管理聊天派发的持续监控/盯梢任务、后台巡检调度与未读动态自然播报。"""

    MAX_PROMPT_UNREAD = 4
    PROMPT_MAX_AGE_SEC = 24 * 3600.0

    def __init__(self, store: LiteStore) -> None:
        self.store = store
        self._poll_lock = asyncio.Lock()
        self._deferred: ContextVar[set[int] | None] = ContextVar("watch_chat_reads", default=None)

    # -------------------- 任务 CRUD --------------------

    def upsert_task(
        self,
        *,
        plugin_id: str,
        task_type: str,
        target_key: str,
        target_label: str,
        params: dict[str, Any] | None = None,
        cursor: dict[str, Any] | None = None,
        status: str = "active",
        poll_interval_sec: int = 600,
    ) -> dict[str, Any]:
        return self.store.upsert_watch_task(
            plugin_id=plugin_id,
            task_type=task_type,
            target_key=target_key,
            target_label=target_label,
            params=params,
            cursor=cursor,
            status=status,
            poll_interval_sec=poll_interval_sec,
        )

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        return self.store.get_watch_task(task_id)

    def get_task_by_target(self, plugin_id: str, task_type: str, target_key: str) -> dict[str, Any] | None:
        return self.store.get_watch_task_by_target(plugin_id, task_type, target_key)

    def list_tasks(self, *, plugin_id: str = "", status: str = "") -> list[dict[str, Any]]:
        return self.store.list_watch_tasks(plugin_id=plugin_id, status=status)

    def set_task_status(self, task_id: int, status: str, *, clear_error: bool = True) -> dict[str, Any] | None:
        return self.store.update_watch_task_state(
            task_id,
            status=status,
            last_error="" if clear_error else None,
        )

    def update_task_state(
        self,
        task_id: int,
        *,
        status: str | None = None,
        cursor: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        poll_interval_sec: int | None = None,
        last_checked_at: float | None = None,
        last_error: str | None = None,
    ) -> dict[str, Any] | None:
        return self.store.update_watch_task_state(
            task_id,
            status=status,
            cursor=cursor,
            params=params,
            poll_interval_sec=poll_interval_sec,
            last_checked_at=last_checked_at,
            last_error=last_error,
        )

    def delete_task(self, task_id: int) -> bool:
        return self.store.delete_watch_task(task_id)

    # -------------------- 事件队列与播报 --------------------

    def add_events(
        self,
        *,
        task_id: int,
        plugin_id: str,
        events: list[dict[str, Any]],
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        return self.store.insert_watch_events(
            task_id=task_id,
            plugin_id=plugin_id,
            events=events,
            now=now,
        )

    def list_events(
        self,
        *,
        plugin_id: str = "",
        task_id: int | None = None,
        unread_only: bool = False,
        since_ts: float = 0.0,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        return self.store.list_watch_events(
            plugin_id=plugin_id,
            task_id=task_id,
            unread_only=unread_only,
            since_ts=since_ts,
            limit=limit,
        )

    @contextmanager
    def defer_chat_reads(self, *, enabled: bool):
        """把当前插件调用的转达意图留给 QQ 回执处理，不影响同时进行的后台巡检或控制台已读。"""
        ids: set[int] = set()
        token = self._deferred.set(ids if enabled else None)
        try:
            yield ids
        finally:
            self._deferred.reset(token)

    def mark_delivered(self, event_ids: list[int], *, via: str = "chat_mention") -> int:
        pending = self._deferred.get()
        if pending is not None and via in ("chat_query", "chat_mention"):
            pending.update(event_ids)
            return 0
        return self.store.mark_watch_events_delivered(event_ids, via=via)

    def count_unread(self, *, plugin_id: str = "") -> int:
        return self.store.count_unread_watch_events(plugin_id=plugin_id)

    def build_unread_prompt_block(
        self,
        *,
        limit: int | None = None,
        now: float | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """构造主人私聊可见的「待转达盯梢新动态」提示块，返回 `(prompt_text, unread_events)`。"""
        ts = time.time() if now is None else float(now)
        lim = int(limit or self.MAX_PROMPT_UNREAD)
        since_ts = ts - self.PROMPT_MAX_AGE_SEC
        events = self.store.list_watch_events(unread_only=True, since_ts=since_ts, limit=lim)
        if not events:
            return "", []
        tasks_by_id = {t["id"]: t for t in self.store.list_watch_tasks()}
        lines: list[str] = []
        enriched_events: list[dict[str, Any]] = []
        for ev in reversed(events):
            task = tasks_by_id.get(ev["task_id"])
            label = str((task or {}).get("target_label") or ev.get("author") or ev.get("plugin_id") or "关注对象").strip()
            age = _format_relative_age(ev.get("created_at") or ts, ts)
            clean_summary = _clean_mention_text(ev.get("summary") or "")[:220]
            lines.append(f"- [{label} · {age}] {clean_summary}")
            # 回执阶段只需要匹配摘要与作者，不把抓取原文和来源链接传出这一层。
            enriched = {"id": ev["id"], "author": ev.get("author"), "summary": clean_summary}
            enriched["_target_label"] = label
            enriched["_target_key"] = str((task or {}).get("target_key") or "").strip().lower()
            enriched_events.append(enriched)
        block = (
            f"待转达的盯梢任务新动态（仅主人私聊可见，共 {len(lines)} 条未汇报）：\n"
            + "\n".join(lines)
            + "\n说明：如果当前聊天氛围轻松合适，可在正常回应主人之后用一两句话自然顺带提一嘴（严禁附带任何原始网址）；"
            "若主人正在倾诉情绪或忙急事，则先不打岔留到下次；若主人主动问起盯梢账号动态，请直接完整汇报。"
        )
        return block, enriched_events

    def mark_mentioned_in_reply(
        self,
        reply_text: str,
        candidate_events: list[dict[str, Any]],
    ) -> list[int]:
        """检测本轮回复是否已顺带提及某条未读盯梢动态，命中则标记已汇报避免重复唠叨。"""
        if not reply_text or not candidate_events:
            return []
        low_reply = str(reply_text).lower()
        generic_cue = any(kw in low_reply for kw in (
            "盯着", "盯梢", "刚发", "刚刚发", "新推文", "新动态", "发推", "推特", "发消息了", "发布",
        )) and not re.search(r"(?:没|暂无|未|还没).{0,7}(?:发|更新|动态|推文)", low_reply)

        def features(ev: dict) -> tuple[set[str], set[str]]:
            authors = {str(ev.get(k) or "").strip().lstrip("@").lower()
                       for k in ("author", "_target_label", "_target_key")}
            words = _WORD_TOKEN_RE.findall(_clean_mention_text(ev.get("summary") or "").lower()[:500])
            tokens = set()
            for word in words:
                if word.isascii() or len(word) <= 4:
                    if len(word) >= 3:
                        tokens.add(word)
                else:
                    tokens.update(word[i:i+4] for i in range(len(word) - 3))
            return {a for a in authors if len(a) >= 2}, tokens - authors

        features_by_id = {int(ev["id"]): features(ev) for ev in candidate_events if ev.get("id")}
        matched_ids = []
        for eid, (authors, tokens) in features_by_id.items():
            author = any(a in low_reply for a in authors)
            # 同一作者可能连发，不能仅凭作者名把其它未读也一并标记。只比较可区分的摘要片段。
            others = [v for key, v in features_by_id.items() if eid != key and v[0] & authors]
            unique = tokens.difference(*(other[1] for other in others))
            hits = sum(t in low_reply for t in unique)
            if ((not others and author and generic_cue) or (author and hits)
                    or (generic_cue and hits >= 2)):
                matched_ids.append(eid)
        if matched_ids:
            self.mark_delivered(matched_ids, via="chat_mention")
        return matched_ids

    # -------------------- 后台巡检调度 --------------------

    async def poll_due_tasks(
        self,
        integrations: Any,
        *,
        force_plugin: str = "",
        force_task_id: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """巡检所有到期的活跃监控任务，调用各插件的 `poll_watch_task` 并落库去重。"""
        ts = time.time() if now is None else float(now)
        if self._poll_lock.locked():
            return {"checked": 0, "new_events": 0, "skipped": "busy", "errors": []}

        async with self._poll_lock:
            if force_task_id is not None:
                one = self.store.get_watch_task(force_task_id)
                tasks = [one] if one is not None else []
            else:
                tasks = self.store.list_watch_tasks(plugin_id=force_plugin, status="active")

            checked = 0
            new_events_total = 0
            errors: list[str] = []
            details: list[dict[str, Any]] = []

            for task in tasks:
                if force_task_id is None:
                    interval = max(60, int(task.get("poll_interval_sec") or 600))
                    last_chk = float(task.get("last_checked_at") or 0.0)
                    if not force_plugin and last_chk > 0 and (ts - last_chk) < interval:
                        continue
                pid = str(task.get("plugin_id") or "").strip()
                entry = integrations.get_service_entry(pid) if hasattr(integrations, "get_service_entry") else None
                if entry is None:
                    continue
                svc, cfg, secrets = entry
                if not cfg.get("enabled", False):
                    continue
                if not hasattr(svc, "poll_watch_task"):
                    continue
                try:
                    result = await svc.poll_watch_task(task, cfg, secrets)
                except NotImplementedError:
                    continue
                except Exception as err:
                    msg = f"{type(err).__name__}: {err}"
                    self.store.update_watch_task_state(task["id"], last_checked_at=ts, last_error=msg, now=ts)
                    errors.append(f"{task.get('target_label')}: {msg}")
                    logger.warning("巡检盯梢任务 %s (%s) 失败: %s", task.get("id"), pid, err)
                    continue

                checked += 1
                res_dict = result if isinstance(result, dict) else {}
                new_cursor = res_dict.get("cursor")
                err_msg = str(res_dict.get("error") or "").strip()
                pause_task = bool(res_dict.get("pause_task"))
                raw_events = res_dict.get("events") if isinstance(res_dict.get("events"), list) else []

                inserted: list[dict[str, Any]] = []
                if raw_events:
                    inserted = self.add_events(task_id=task["id"], plugin_id=pid, events=raw_events, now=ts)
                    new_events_total += len(inserted)

                next_status = "paused" if pause_task else (task.get("status") if not err_msg else None)
                self.store.update_watch_task_state(
                    task["id"],
                    status=next_status,
                    cursor=new_cursor if isinstance(new_cursor, dict) else None,
                    last_checked_at=ts,
                    last_error=err_msg,
                    now=ts,
                )
                if err_msg:
                    errors.append(f"{task.get('target_label')}: {err_msg}")
                details.append(
                    {
                        "task_id": task["id"],
                        "target_label": task.get("target_label") or "",
                        "new_count": len(inserted),
                        "paused": pause_task,
                        "error": err_msg,
                    }
                )

            return {
                "checked": checked,
                "new_events": new_events_total,
                "errors": errors,
                "details": details,
            }

    def snapshot(self, *, limit_events: int = 20) -> dict[str, Any]:
        tasks = self.store.list_watch_tasks()
        events = self.store.list_watch_events(limit=limit_events)
        unread_by_task: dict[int, int] = {}
        for ev in self.store.list_watch_events(unread_only=True, limit=100):
            tid = int(ev.get("task_id") or 0)
            unread_by_task[tid] = unread_by_task.get(tid, 0) + 1
        enriched_tasks: list[dict[str, Any]] = []
        for t in tasks:
            item = dict(t)
            item["unread_count"] = unread_by_task.get(int(t["id"]), 0)
            enriched_tasks.append(item)
        return {
            "tasks": enriched_tasks,
            "events": events,
            "unread_count": self.count_unread(),
        }
