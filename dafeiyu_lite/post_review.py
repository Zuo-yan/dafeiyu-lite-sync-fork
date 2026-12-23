"""极简后置质检门控：仅使用 Gemini Decision 2 毫秒级判定，检出问题直接打回原主力模型自修 1 次。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .config import AppConfig
from .decision_client import GeminiDecisionClient
from .storage import LiteStore, MemoryRecord, TurnRecord

VALID_REVIEW_MODES: tuple[str, ...] = ("off", "smart", "always")


@dataclass(slots=True)
class ReviewTriggerDecision:
    """质检触发判定结果。"""

    should_review: bool
    reasons: tuple[str, ...] = ()
    draft_missed_memories: tuple[MemoryRecord, ...] = ()


@dataclass(slots=True)
class ReviewOutcome:
    """单轮后置质检网关最终产出。"""

    triggered: bool
    revised: bool
    final_reply: str
    action: str = "pass"  # "pass" | "rewrite"
    model_used: str = ""
    latency_ms: float = 0.0
    trigger_reasons: tuple[str, ...] = ()
    issue_reason: str = ""
    rewrite_feedback: str = ""
    need_search: bool = False
    decision_used: bool = False
    decision_latency_ms: float = 0.0
    decision_scores: dict = field(default_factory=dict)
    rewritten_by_primary: bool = False
    search_triggered: bool = False
    search_stage: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "triggered": self.triggered,
            "revised": self.revised,
            "action": self.action,
            "model_used": self.model_used,
            "latency_ms": round(self.latency_ms, 1),
            "trigger_reasons": list(self.trigger_reasons),
            "issue_reason": self.issue_reason,
            "need_search": self.need_search,
            "decision_used": self.decision_used,
            "decision_latency_ms": round(self.decision_latency_ms, 1),
            "decision_scores": self.decision_scores,
            "rewritten_by_primary": self.rewritten_by_primary,
            "search_triggered": self.search_triggered,
            "search_stage": self.search_stage,
            "error": self.error,
        }

    def metric_badge(self) -> str:
        """返回适合总览观测表展示的短状态文本。"""
        if not self.triggered and not self.search_triggered:
            return ""
        search_suffix = "+联网" if self.search_triggered else ""
        if self.error and not self.rewritten_by_primary:
            return f"放行({self.error[:20]}){search_suffix}"
        if self.rewritten_by_primary:
            reason_part = f": {self.issue_reason[:26]}" if self.issue_reason else ""
            return f"自修(主力{search_suffix}){reason_part}"
        if self.action == "rewrite" and not self.rewritten_by_primary:
            return f"自修待回(放行{search_suffix})"
        if self.decision_used:
            return f"放行(D2{search_suffix})"
        if self.search_triggered:
            return "已联网"
        return ""


def evaluate_review_trigger(
    *,
    mode: str,
    user_text: str = "",
    draft_reply: str,
    draft_missed_memories: Iterable[MemoryRecord],
    routed_from: str = "",
    decision_enabled: bool = False,
) -> ReviewTriggerDecision:
    """内容无关的质检门控：off 关闭、D2 不可用不触发；always 全量，smart 跳过极简应声。"""
    missed = tuple(draft_missed_memories)
    clean_draft = (draft_reply or "").strip()
    clean_user = (user_text or "").strip()
    if mode == "off" or not clean_draft or not decision_enabled:
        return ReviewTriggerDecision(False, (), missed)
    if mode == "always":
        return ReviewTriggerDecision(True, ("全量质检",), missed)

    reasons: list[str] = []
    if missed:
        reasons.append("草稿反查命中记忆")
    if routed_from:
        reasons.append("容灾切换护航")
    if len(clean_draft) > 4 or len(clean_user) > 4:
        reasons.append("D2毫秒级质检")
    return ReviewTriggerDecision(bool(reasons), tuple(reasons), missed)


def collect_review_memories(
    store: LiteStore,
    scope_key: str,
    *,
    pinned_memories: Iterable[MemoryRecord],
    recalled_memories: Iterable[MemoryRecord],
    draft_missed_memories: Iterable[MemoryRecord],
    max_full_count: int = 60,
    max_chars: int = 3200,
) -> list[MemoryRecord]:
    """收集送入 Decision 2 质检的本作用域记忆（严格物理隔离、在预算内尽力全量覆盖）。"""
    all_active = store.list_memories(scope_key, status="active")
    if not all_active:
        return []

    ordered: list[MemoryRecord] = []
    seen: set[int] = set()

    def _push_all(items: Iterable[MemoryRecord]) -> None:
        for rec in items:
            if rec.scope_key != scope_key or rec.id in seen:
                continue
            seen.add(rec.id)
            ordered.append(rec)

    _push_all(pinned_memories)
    _push_all(draft_missed_memories)
    _push_all(recalled_memories)
    if len(all_active) <= max_full_count:
        _push_all(all_active)
    else:
        _push_all(all_active[:10])
        ordered = ordered[:35]

    result: list[MemoryRecord] = []
    used_chars = 0
    for rec in ordered:
        line_len = len(rec.content) + 16
        if result and used_chars + line_len > max_chars:
            break
        result.append(rec)
        used_chars += line_len
    return result


class PostReviewGateway:
    """极简双态闭环网关：Decision 2 毫秒级质检 → pass 放行 / rewrite 打回原主力模型自修 1 次 / 异常 Fail-Open。"""

    async def review(
        self,
        *,
        config: AppConfig,
        store: LiteStore,
        scope_key: str,
        scope_type: str,
        user_text: str,
        draft_reply: str,
        spacetime_note: str,
        pinned_memories: Iterable[MemoryRecord],
        recalled_memories: Iterable[MemoryRecord],
        draft_missed_memories: Iterable[MemoryRecord],
        persona_text: str = "",
        recent_turns: Iterable[TurnRecord] = (),
        routed_from: str = "",
        decision_client: GeminiDecisionClient | None = None,
        has_web_search: bool = False,
        has_images: bool = False,
    ) -> ReviewOutcome:
        """执行 Decision 2 质检；未配置或任何异常均 Fail-Open 直接放行原稿，不再调用额外微调模型。"""
        pinned_list = list(pinned_memories)
        recalled_list = list(recalled_memories)
        missed_list = list(draft_missed_memories)
        d2_available = bool(decision_client is not None and decision_client.is_available())
        decision = evaluate_review_trigger(
            mode=config.post_review_mode,
            user_text=user_text,
            draft_reply=draft_reply,
            draft_missed_memories=missed_list,
            routed_from=routed_from,
            decision_enabled=d2_available,
        )
        if not decision.should_review or decision_client is None:
            return ReviewOutcome(triggered=False, revised=False, final_reply=draft_reply, action="pass")

        review_memories = collect_review_memories(
            store,
            scope_key,
            pinned_memories=pinned_list,
            recalled_memories=recalled_list,
            draft_missed_memories=missed_list,
        )

        try:
            post_dec = await decision_client.postflight(
                persona_text=persona_text,
                recent_turns=recent_turns,
                spacetime_note=spacetime_note,
                review_memories=review_memories,
                user_text=user_text,
                draft_reply=draft_reply,
                scope_type=scope_type,
                has_web_search=has_web_search,
                has_images=has_images,
            )
        except Exception as err:
            return ReviewOutcome(
                triggered=True,
                revised=False,
                final_reply=draft_reply,
                action="pass",
                trigger_reasons=decision.reasons,
                error=f"D2异常:{type(err).__name__}",
            )

        if not post_dec.used:
            return ReviewOutcome(
                triggered=True,
                revised=False,
                final_reply=draft_reply,
                action="pass",
                trigger_reasons=decision.reasons,
                error=(post_dec.error or "D2未响应")[:60],
            )

        d2_lat = post_dec.latency_ms
        d2_scores = post_dec.scores_dict()
        if post_dec.action == "rewrite":
            d2_risks = post_dec.describe_risks()
            need_search = bool(
                config.web_search_enabled
                and not has_web_search
                and post_dec.stale_risk >= float(config.web_search_threshold)
            )
            fb_items = list(d2_risks) or ["上版草稿偏离核心诉求、记忆或事实，请结合原图与完整上下文重新作答"]
            if need_search:
                fb_items.append("本轮涉及时效或待核实外部事实且上版未联网，请先调用内置 search_web 工具查证最新信息后再重新作答")
            return ReviewOutcome(
                triggered=True,
                revised=False,
                final_reply=draft_reply,
                action="rewrite",
                model_used=config.decision_model,
                latency_ms=d2_lat,
                trigger_reasons=decision.reasons,
                issue_reason="、".join(fb_items)[:100],
                rewrite_feedback="；".join(fb_items),
                need_search=need_search,
                decision_used=True,
                decision_latency_ms=d2_lat,
                decision_scores=d2_scores,
            )

        return ReviewOutcome(
            triggered=True,
            revised=False,
            final_reply=draft_reply,
            action="pass",
            model_used=config.decision_model,
            latency_ms=d2_lat,
            trigger_reasons=decision.reasons,
            decision_used=True,
            decision_latency_ms=d2_lat,
            decision_scores=d2_scores,
        )
