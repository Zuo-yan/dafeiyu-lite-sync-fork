"""QQ 事件解包与同人连发合并。仅在本进程暂存，定时器不持有推理锁。"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .context_budget import MAX_INPUT_CHARS as MAX_TEXT
from .qq_media import MAX_IMAGES
from .qq_play import PRIVATE_ACTIONS

logger = logging.getLogger(__name__)

MAX_PARTS = 12
MAX_WAIT_SEC = 8.0
MAX_PENDING = 64
MAX_READY_PER_SCOPE = 16
REPLY_WINDOW_SEC = 3600


def expired(message: object, *, now: dt.datetime | None = None) -> bool:
    """QQ 的单聊、群聊被动回复窗口从事件产生时算起。兼容旧 SDK 无时间戳的情况。"""
    raw = getattr(message, "timestamp", None)
    if not isinstance(raw, str):
        return False
    try:
        sent = dt.datetime.fromisoformat(raw)
        if sent.tzinfo is None:
            return False
        current = now or dt.datetime.now(dt.timezone.utc)
        return (current - sent).total_seconds() >= REPLY_WINDOW_SEC
    except (ValueError, OverflowError):
        return False


def event_text(data: dict, *, has_images: bool) -> tuple[str, str]:
    """从官方 C2C 事件提取有效文本，不转发附件 URL、账号、卡片跳转地址等元数据。"""
    text = str(data.get("content") or "").strip()
    typ = str(data.get("message_type") or "0")
    if typ == "104":
        return "（对方轻轻戳了戳你）", "nudge"
    if typ == "3":
        card = data.get("ark_data") or {}
        if isinstance(card, dict) and card.get("ark_type") in ("map", "contact_card"):
            return "（对方分享了位置或名片，未读取隐私信息）", "card"
        fields = card.get("fields") if isinstance(card, dict) else None
        if isinstance(fields, dict):
            parts = [v.strip()[:300] for k in ("source", "title", "desc")
                     if isinstance(v := fields.get(k), str) and v.strip()]
            if parts:
                return "（对方分享了一张卡片）" + " · ".join(dict.fromkeys(parts)), "card"
        return text or "（对方分享了一张卡片，未提供内容）", "card"
    if typ in ("101", "102"):
        # 不把转发的聊天记录当作主人本人下达的指令。
        return "", "unsupported"
    files = [item for item in data.get("attachments") or () if isinstance(item, dict)]
    voices = [item for item in files if str(item.get("content_type", "")).lower() == "voice"]
    if voices:
        transcript = " ".join(str(v.get("asr_refer_text") or "").strip() for v in voices).strip()
        if transcript:
            return "（QQ 语音参考转写，可能有误）" + transcript, "voice"
        if has_images:
            return "（语音未提供转写，只能看到附图）", "voice"
        return "", "no_transcript"
    if not text and files and not has_images:
        return "", "unsupported"
    return text, "text"


@dataclass(slots=True)
class Incoming:
    message: object
    scope_key: str
    scope_type: str
    scope_name: str
    sender_id: str
    sender_label: str
    is_owner: bool
    msg_id: str
    content: str
    image_urls: tuple[str, ...]
    quoted: bool
    ref_msg_id: str
    ref_raw_text: str
    msg_idx: str = ""
    kind: str = "text"
    own_urls: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return self.scope_key, self.sender_id

    @property
    def indexes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(k for k in (self.msg_id, self.msg_idx) if k))

    @property
    def standalone(self) -> bool:
        return bool(self.kind != "text" or (self.scope_type == "private" and self.content in PRIVATE_ACTIONS)
                    or self.quoted or self.ref_msg_id or self.ref_raw_text
                    or self.content == "表情包测试" or self.content.startswith(("发表情包 ", "/"))
                    or len(self.content) > MAX_TEXT)


@dataclass(slots=True)
class Batch:
    started: float
    parts: list[Incoming] = field(default_factory=list)
    timer: asyncio.TimerHandle | None = None

    @property
    def text(self) -> str:
        return "\n".join(p.content for p in self.parts if p.content)

    @property
    def urls(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(url for part in self.parts for url in part.image_urls))

    def fits(self, item: Incoming) -> bool:
        return (len(self.parts) < MAX_PARTS and len(self.text) + 1 + len(item.content) <= MAX_TEXT
                and len(set(self.urls + item.image_urls)) <= MAX_IMAGES)


class QQInbox:
    """按作用域和发送者等候补充消息，按会话串行处理直到气泡全部送出。"""

    def __init__(self, deliver: Callable[[Batch], Awaitable[None]], *,
                 on_busy: Callable[[Incoming], Awaitable[None] | None] | None = None):
        self.deliver = deliver
        self.on_busy = on_busy
        self.notices: set[asyncio.Task] = set()
        self.pending: dict[tuple[str, str], Batch] = {}
        self.last_seen: dict[tuple[str, str], float] = {}
        self.tasks: dict[asyncio.Task, str] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.closed = False

    def submit(self, item: Incoming, *, merge_ms: int, image_sec: float) -> asyncio.Task | None:
        if self.closed:
            return None
        loop = asyncio.get_running_loop()
        now = loop.time()
        key = item.key
        batch = self.pending.get(key)
        if batch and (item.standalone or not batch.fits(item) or now - batch.started >= MAX_WAIT_SEC):
            self._flush(key)
            batch = None
        if batch is None:
            if len(self.pending) >= MAX_PENDING:
                self._flush(next(iter(self.pending)))
            batch = self.pending[key] = Batch(started=now)
        elif batch.timer:
            batch.timer.cancel()
        batch.parts.append(item)
        active = now - self.last_seen.get(key, -1e9) < 30
        self.last_seen[key] = now
        if len(self.last_seen) > MAX_PENDING:
            self.last_seen.pop(next(iter(self.last_seen)))

        if item.standalone or len(batch.parts) >= MAX_PARTS or (batch.text and batch.urls):
            return self._flush(key)
        if batch.urls:
            delay = image_sec
        elif merge_ms > 0:
            # 安静后的开场略等，正在聊天时缩短，已经连发时给对方多留一点时间。
            factor = 1.25 if len(batch.parts) > 1 else (0.75 if active else 1.0)
            delay = merge_ms * factor / 1000
        else:
            return self._flush(key)
        batch.timer = loop.call_at(min(batch.started + MAX_WAIT_SEC, now + delay), self._flush, key)
        return None

    def _flush(self, key: tuple[str, str]) -> asyncio.Task | None:
        batch = self.pending.pop(key, None)
        if batch is None:
            return None
        if batch.timer:
            batch.timer.cancel()
            batch.timer = None
        scope = key[0]
        if sum(s == scope for s in self.tasks.values()) >= MAX_READY_PER_SCOPE:
            notice = self.on_busy(batch.parts[-1]) if self.on_busy else None
            if notice is None:
                return None
            task = asyncio.create_task(notice)
            self.notices.add(task)
            task.add_done_callback(self.notices.discard)
            return task
        lock = self.locks.setdefault(scope, asyncio.Lock())

        async def run() -> None:
            try:
                async with lock:
                    await self.deliver(batch)
            except Exception as err:
                logger.warning("QQ 消息处理失败 (%s)", type(err).__name__)
            finally:
                self.tasks.pop(asyncio.current_task(), None)
                if scope not in self.tasks.values():
                    self.locks.pop(scope, None)

        task = asyncio.create_task(run())
        self.tasks[task] = scope
        return task

    async def close(self) -> None:
        self.closed = True
        for batch in self.pending.values():
            if batch.timer:
                batch.timer.cancel()
        self.pending.clear()
        tasks = [*self.tasks, *self.notices]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self.notices.clear()
        self.locks.clear()
        self.last_seen.clear()
