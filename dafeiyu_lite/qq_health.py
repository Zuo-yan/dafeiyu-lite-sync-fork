"""单进程收发计数与事件循环延迟采样，不保存消息和用户标识。"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import logging

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class QQCounts:
    private_events: int = 0
    group_events: int = 0
    merged_extra: int = 0
    duplicates: int = 0
    expired: int = 0
    busy: int = 0
    delivered: int = 0
    partial: int = 0
    unconfirmed: int = 0
    interactions: int = 0
    typing_errors: int = 0


class QQHealth:
    INTERVAL = 1.0
    LIMIT = 0.5

    def __init__(self):
        self.counts = QQCounts()
        self._timer: asyncio.TimerHandle | None = None
        self._peak = 0.0
        self._last = 0.0
        self._stalls = 0

    def start(self) -> None:
        if self._timer is None:
            loop = asyncio.get_running_loop()
            self._schedule(loop, loop.time())

    def _schedule(self, loop: asyncio.AbstractEventLoop, now: float) -> None:
        due = now + self.INTERVAL
        self._timer = loop.call_at(due, self._sample, loop, due)

    def _sample(self, loop: asyncio.AbstractEventLoop, due: float) -> None:
        now = loop.time()
        self._last = max(0.0, now - due)
        self._peak = max(self._peak, self._last)
        if self._last >= self.LIMIT:
            self._stalls += 1
            logger.warning("事件循环调度延迟 %.0f ms，QQ 收发可能受影响", self._last * 1000)
        # 从实际唤醒时间重新计时，长时间阻塞只算一次。
        self._schedule(loop, now)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def snapshot(self) -> dict:
        return {
            **asdict(self.counts),
            "running": self._timer is not None,
            "lag_ms": round(self._last * 1000, 1),
            "peak_ms": round(self._peak * 1000, 1),
            "stalls": self._stalls,
        }
