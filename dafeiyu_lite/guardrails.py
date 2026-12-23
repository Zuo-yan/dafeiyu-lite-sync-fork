"""合规与限流护栏：配额缓存熔断、每小时硬上限与全局单并发锁。"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Awaitable, Callable


@dataclass(slots=True)
class QuotaPool:
    """单个模型分组（如 Gemini / Claude & GPT）的配额明细。"""

    key: str
    label: str
    five_hour_remaining_pct: float
    weekly_remaining_pct: float
    five_hour_reset_at: str = ""
    weekly_reset_at: str = ""
    description: str = ""


@dataclass(slots=True)
class QuotaSnapshot:
    """订阅配额快照（顶层字段代表当前激活模型对应的额度池，pools 包含全部分组）。"""

    five_hour_remaining_pct: float
    weekly_remaining_pct: float
    checked_at: float
    raw_summary: str = ""
    active_pool: str = ""
    pools: tuple[QuotaPool, ...] = ()

    def to_dict(self) -> dict:
        """序列化为 WebUI 与 API 使用的 JSON 结构。"""
        return {
            "five_hour_remaining_pct": self.five_hour_remaining_pct,
            "weekly_remaining_pct": self.weekly_remaining_pct,
            "raw_summary": self.raw_summary,
            "active_pool": self.active_pool,
            "pools": [
                {
                    "key": p.key,
                    "label": p.label,
                    "five_hour_remaining_pct": p.five_hour_remaining_pct,
                    "weekly_remaining_pct": p.weekly_remaining_pct,
                    "five_hour_reset_at": p.five_hour_reset_at,
                    "weekly_reset_at": p.weekly_reset_at,
                    "description": p.description,
                    "active": bool(self.active_pool and p.key == self.active_pool),
                }
                for p in self.pools
            ],
        }


class QuotaGuard:
    """带缓存与后台异步刷新的配额守卫（Stale-While-Revalidate），避免对话被冷启动查额度卡死或超时。"""

    def __init__(
        self,
        *,
        ttl_sec: int = 300,
        stale_max_sec: int = 3600,
        min_five_hour_pct: float = 0.0,
        min_weekly_pct: float = 0.0,
        failure_cooldown_sec: int = 300,
    ) -> None:
        self.ttl_sec = ttl_sec
        self.stale_max_sec = stale_max_sec
        self.min_five_hour_pct = min_five_hour_pct
        self.min_weekly_pct = min_weekly_pct
        self.failure_cooldown_sec = failure_cooldown_sec
        self._cache: QuotaSnapshot | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._refresh_pending: bool = False
        self._last_failure_at: float | None = None

    @property
    def cached_snapshot(self) -> QuotaSnapshot | None:
        return self._cache

    def _in_failure_cooldown(self, ts: float) -> bool:
        """近期查额度刚失败时返回 True，避免反复撞超时消耗资源。"""
        if self._last_failure_at is None or self.failure_cooldown_sec <= 0:
            return False
        return (ts - self._last_failure_at) < self.failure_cooldown_sec

    def cancel_background_refresh(self) -> None:
        """关闭后端时取消挂起的后台刷新任务。"""
        task = self._refresh_task
        self._refresh_task = None
        self._refresh_pending = False
        if task is not None and not task.done():
            task.cancel()

    def is_healthy(self, snapshot: QuotaSnapshot) -> bool:
        if self.min_five_hour_pct <= 0.0 and self.min_weekly_pct <= 0.0:
            return True
        return (
            snapshot.five_hour_remaining_pct >= self.min_five_hour_pct
            and snapshot.weekly_remaining_pct >= self.min_weekly_pct
        )

    def is_pool_healthy(self, snapshot: QuotaSnapshot, pool_key: str) -> bool:
        """按指定模型池判断是否有余量（默认仅在 0% 耗尽时返回 False 供跨池容灾优先切换）。"""
        if snapshot.pools:
            for pool in snapshot.pools:
                if pool.key == pool_key:
                    if self.min_five_hour_pct <= 0.0 and self.min_weekly_pct <= 0.0:
                        return pool.five_hour_remaining_pct > 0.0 and pool.weekly_remaining_pct > 0.0
                    return (
                        pool.five_hour_remaining_pct >= self.min_five_hour_pct
                        and pool.weekly_remaining_pct >= self.min_weekly_pct
                    )
        return self.is_healthy(snapshot)

    def _schedule_background_refresh(self, fetcher: Callable[[], Awaitable[QuotaSnapshot]]) -> None:
        """在后台静默刷新配额（单飞去重，失败不影响前台对话）。"""
        if self._refresh_task is not None and not self._refresh_task.done():
            return

        async def _bg() -> None:
            try:
                snap = await fetcher()
                snap.checked_at = time.monotonic()
                self._cache = snap
                self._last_failure_at = None
                self._refresh_pending = False
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._last_failure_at = time.monotonic()
                print(f"Background quota refresh warning: {type(err).__name__}: {err}", flush=True)
            finally:
                self._refresh_task = None

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refresh_task = loop.create_task(_bg())

    def schedule_deferred_refresh(
        self,
        fetcher: Callable[[], Awaitable[QuotaSnapshot]],
        *,
        delay_sec: float = 3.0,
        is_busy: Callable[[], bool] | None = None,
    ) -> bool:
        """在系统空闲窗口错峰执行配额刷新，避免与大模型推理并发抢占内存。"""
        ts = time.monotonic()
        if not self._refresh_pending:
            return False
        if self._refresh_task is not None and not self._refresh_task.done():
            return False
        if self._in_failure_cooldown(ts):
            return False

        async def _bg() -> None:
            try:
                if delay_sec > 0:
                    await asyncio.sleep(delay_sec)
                if is_busy is not None and is_busy():
                    return
                self._refresh_pending = False
                snap = await fetcher()
                snap.checked_at = time.monotonic()
                self._cache = snap
                self._last_failure_at = None
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._last_failure_at = time.monotonic()
                self._refresh_pending = False
                print(f"Background quota refresh warning: {type(err).__name__}: {err}", flush=True)
            finally:
                self._refresh_task = None

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._refresh_task = loop.create_task(_bg())
        return True

    async def check(
        self,
        fetcher: Callable[[], Awaitable[QuotaSnapshot]],
        *,
        force: bool = False,
        now: float | None = None,
        defer_refresh: bool = False,
    ) -> tuple[bool, QuotaSnapshot]:
        ts = time.monotonic() if now is None else float(now)
        if not force and self._cache is not None:
            age = ts - self._cache.checked_at
            if age < self.ttl_sec:
                return self.is_healthy(self._cache), self._cache
            # 缓存已超 TTL 但仍在容忍期内且健康：立即放行对话；若处于冷却期或要求错峰，则不并发拉起刷新
            if age < self.stale_max_sec and self.is_healthy(self._cache):
                if not self._in_failure_cooldown(ts):
                    if defer_refresh:
                        self._refresh_pending = True
                    else:
                        self._schedule_background_refresh(fetcher)
                return True, self._cache
            # 已超 stale_max_sec 但处于失败冷却期且缓存健康时，暂沿用旧缓存避免每轮卡死
            if self._in_failure_cooldown(ts) and self.is_healthy(self._cache):
                return True, self._cache

        try:
            snap = await fetcher()
        except Exception as err:
            self._last_failure_at = ts
            self._refresh_pending = False
            # 非强制刷新时，若曾有健康缓存，瞬时查额度超时/报错则优雅降级，不中断正常聊天
            if not force and self._cache is not None and self.is_healthy(self._cache):
                print(f"Quota refresh degraded to cached snapshot: {type(err).__name__}: {err}", flush=True)
                return True, self._cache
            raise

        snap.checked_at = ts
        self._cache = snap
        self._last_failure_at = None
        self._refresh_pending = False
        return self.is_healthy(snap), snap


class RateLimiter:
    """滑动 1 小时硬上限限流器与全局单并发控制。"""

    def __init__(self, *, max_per_hour: int = 60) -> None:
        self.max_per_hour = max_per_hour
        self._timestamps: deque[float] = deque()
        self.lock = asyncio.Lock()

    def try_acquire(self, *, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - 3600.0
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_per_hour:
            return False
        self._timestamps.append(ts)
        return True

    def current_hour_count(self, *, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - 3600.0
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()
        return len(self._timestamps)
