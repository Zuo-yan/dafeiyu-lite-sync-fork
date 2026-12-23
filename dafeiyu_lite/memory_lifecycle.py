"""长寿命窗口滚动压缩（一鱼两吃：前情提要 + 事后提炼长期记忆）与定期记忆整理归纳引擎。"""

from __future__ import annotations

import array
import logging
import time
from typing import TYPE_CHECKING, Mapping, Sequence

from .embedding_client import content_sha1, cosine_dot
from .persona import _extract_json_object
from .storage import MemoryRecord, TurnRecord

if TYPE_CHECKING:
    from .runtime_hub import RuntimeHub

logger = logging.getLogger(__name__)


def pick_compaction_model(primary_model: str, catalog: Mapping[str, str]) -> str:
    """优先从模型目录挑选同族 low 思考档位执行轻量压缩，若无则回退当前主模型。"""
    cur = (primary_model or "").strip()
    if not cur:
        return cur
    low_cur = cur.lower()
    if low_cur.endswith("-low") or not catalog:
        return cur
    for suffix in ("-xhigh", "-high", "-medium", "-max"):
        if low_cur.endswith(suffix):
            cand = cur[: -len(suffix)] + "-low"
            if cand in catalog:
                return cand
    return cur


def _format_turns_for_compaction(turns: Sequence[tuple[int, TurnRecord]]) -> str:
    lines: list[str] = []
    for tid, t in turns:
        who = "大肥鱼" if t.role == "assistant" else (t.sender_label or "群友")
        body = (t.content or "").strip().replace("\n", " ")
        if len(body) > 220:
            body = body[:219].rstrip() + "…"
        extra = f" [{t.image_note}]" if t.image_note else ""
        lines.append(f"({tid}) {who}: {body}{extra}")
    return "\n".join(lines)


class ContextCompactor:
    """利用订阅额度（agy acp 独立 compact 会话）压缩即将切窗的前情并顺手提炼高价值记忆。"""

    @staticmethod
    def build_compaction_prompt(
        *,
        previous_summary: str,
        turns_slice: Sequence[tuple[int, TurnRecord]],
        related_memories: Sequence[MemoryRecord],
        scope_type: str,
    ) -> str:
        scope_label = "主人私聊" if scope_type == "private" else "群聊"
        prev_block = (previous_summary or "").strip() or "（暂无旧摘要）"
        mem_block = (
            "\n".join(f"- [#{m.id}] {m.content}" for m in related_memories[:20])
            or "（暂无相关旧记忆）"
        )
        turns_block = _format_turns_for_compaction(turns_slice)
        return (
            f"你是对话记忆整理助手，正在为「{scope_label}」执行后台静默上下文压缩。\n"
            "请通读以下材料并严格只输出一个合法 JSON 对象（不要加 markdown 围栏或多余说明）：\n"
            '{"rolling_summary": "350字以内的中文前情提要", "memories": []}\n\n'
            "要求：\n"
            "1. rolling_summary：结合旧摘要与新对话，精炼保留「当前讨论话题与进展 / 已达成的共识与结论 / 提到的图片或关键细节」，严控 350 字以内，客观第三人称。\n"
            "2. memories：顺手提炼 0~3 条值得长期记住的新事实或明确变更（宁缺毋滥，普通闲聊/打招呼/临时问答返回空数组 []）。\n"
            '   - 新增格式：{"action": "add", "target_id": null, "content": "简短自足的一句陈述"}\n'
            '   - 仅当新对话明确更正了下方某条带 [#id] 的旧记忆时才使用更新格式：{"action": "update", "target_id": 123, "content": "更正后的完整陈述"}\n\n'
            f"## 旧前情提要\n{prev_block}\n\n"
            f"## 本作用域相关旧记忆（仅供 update 对照，严禁编造 id）\n{mem_block}\n\n"
            f"## 新增对话片段\n{turns_block}"
        )

    @staticmethod
    def parse_compaction_output(raw_text: str) -> tuple[str, list[dict]]:
        data = _extract_json_object(raw_text)
        summary = str(data.get("rolling_summary") or "").strip()[:500]
        raw_mems = data.get("memories")
        ops: list[dict] = []
        if isinstance(raw_mems, list):
            for item in raw_mems[:3]:
                if not isinstance(item, dict):
                    continue
                act = str(item.get("action") or "").strip().lower()
                content = str(item.get("content") or "").strip()
                tid = item.get("target_id")
                if isinstance(tid, bool) or not isinstance(tid, int):
                    tid = None
                if act == "add" and 4 <= len(content) <= 200:
                    ops.append({"action": "add", "target_id": None, "content": content})
                elif act == "update" and tid is not None and 4 <= len(content) <= 200:
                    ops.append({"action": "update", "target_id": tid, "content": content})
        return summary, ops

    async def compact_scope(
        self,
        hub: RuntimeHub,
        scope_key: str,
        *,
        force: bool = False,
        reason: str = "idle",
    ) -> dict:
        """执行单作用域后台热压缩与事后记忆提炼，完成后优雅重置活跃 ACP 窗口。"""
        t0 = time.perf_counter()
        prev = hub.store.get_session_summary(scope_key)
        last_tid = prev.last_turn_id if prev is not None else 0
        new_turns = hub.store.turns_after_id(scope_key, last_tid, limit=60)
        min_needed = 1 if force else max(1, int(hub.config.compact_min_new_turns))
        if len(new_turns) < min_needed:
            return {
                "ok": True,
                "skipped": True,
                "reason": f"新对话不足 {min_needed} 轮（当前 {len(new_turns)} 轮）",
                "new_turns": len(new_turns),
            }

        scope_type = "private" if scope_key.startswith("private:") else "group"
        joined_q = " ".join(t.content for _, t in new_turns[-12:] if t.content)[:600]
        related_mems = hub.store.search_memories(scope_key, joined_q, limit=18)
        prev_summary = prev.summary if (prev is not None and not prev.cooled) else ""
        prompt = self.build_compaction_prompt(
            previous_summary=prev_summary,
            turns_slice=new_turns,
            related_memories=related_mems,
            scope_type=scope_type,
        )

        primary = hub.config.agy_model if hub.config.backend == "agy_acp" else hub.current_model_label()
        comp_model = pick_compaction_model(primary, hub.agy_model_catalog) if hub.config.backend == "agy_acp" else ""
        raw_text, used_model, _lat, _usage = await hub.backend.complete_text(
            scope_key=f"compact:{scope_key}",
            prompt_text=prompt,
            model_override=comp_model,
            reset_scope=True,
            timeout_sec=35.0,
        )
        summary, ops = self.parse_compaction_output(raw_text)

        emb_model = hub.embedding_client.model
        mem_added = 0
        mem_updated = 0
        mem_deduped = 0

        for op in ops:
            act = op["action"]
            content = op["content"]
            vec = None
            dup_hit = None
            if hub.embedding_client.is_available():
                emb_res = await hub.embedding_client.embed_content(
                    text=content,
                    task_type="RETRIEVAL_DOCUMENT",
                    timeout_sec=5.0,
                )
                if emb_res.used and emb_res.vector is not None:
                    vec = emb_res.vector
                    if act == "add":
                        dup_hit = hub.store.find_similar_active_memory(
                            scope_key,
                            vec,
                            model=emb_model,
                            dim=len(vec),
                            min_score=hub.config.memory_dedup_threshold,
                        )
            if dup_hit is not None:
                mem_deduped += 1
                continue
            if act == "add":
                mid = hub.store.add_memory(scope_key, content, source="learned", category="compacted")
                if mid is not None:
                    mem_added += 1
                    if vec is not None:
                        hub.store.upsert_memory_vector(
                            mid,
                            model=emb_model,
                            dim=len(vec),
                            content_hash=content_sha1(content),
                            vec=vec,
                        )
            elif act == "update" and op["target_id"] is not None:
                new_id = hub.store.update_memory(scope_key, op["target_id"], content, source="learned")
                if new_id is not None:
                    mem_updated += 1
                    if vec is not None:
                        hub.store.upsert_memory_vector(
                            new_id,
                            model=emb_model,
                            dim=len(vec),
                            content_hash=content_sha1(content),
                            vec=vec,
                        )

        newest_tid = new_turns[-1][0]
        total_compacted = (prev.turns_compacted if prev is not None else 0) + len(new_turns)
        win_start = prev.window_started_at if (prev is not None and not prev.cooled and prev.window_started_at > 0) else time.time()
        hub.store.save_session_summary(
            scope_key,
            summary=summary or prev_summary,
            last_turn_id=newest_tid,
            turns_compacted=total_compacted,
            window_started_at=win_start,
            cooled=False,
        )
        await hub.backend.reset_scope(scope_key)
        return {
            "ok": True,
            "skipped": False,
            "reason": reason,
            "summary_chars": len(summary or prev_summary),
            "turns_compacted": len(new_turns),
            "memories_added": mem_added,
            "memories_updated": mem_updated,
            "memories_deduped": mem_deduped,
            "model": used_model or comp_model or primary,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    async def cold_rollover_scope(self, hub: RuntimeHub, scope_key: str) -> dict:
        """48 小时空闲大换窗：先压缩残余新对话，再降温旧短期摘要并切新窗口。"""
        compact_res = await self.compact_scope(hub, scope_key, force=True, reason="cold_rollover_48h")
        hub.store.mark_session_summary_cooled(scope_key)
        await hub.backend.reset_scope(scope_key)
        return {"ok": True, "action": "cold_rollover", "compact": compact_res}


class MemoryConsolidator:
    """达到容量限额后，基于向量聚类定期合并碎片记忆、归档过期事件（绝对保护 pinned = 1）。"""

    @staticmethod
    def cluster_memories(
        items: Sequence[tuple[MemoryRecord, array.array]],
        *,
        sim_threshold: float = 0.62,
        max_cluster: int = 12,
    ) -> list[list[MemoryRecord]]:
        used: set[int] = set()
        clusters: list[list[MemoryRecord]] = []
        n = len(items)
        for i in range(n):
            rec_i, vec_i = items[i]
            if rec_i.id in used or not vec_i:
                continue
            group: list[MemoryRecord] = [rec_i]
            used.add(rec_i.id)
            for j in range(i + 1, n):
                if len(group) >= max_cluster:
                    break
                rec_j, vec_j = items[j]
                if rec_j.id in used or not vec_j:
                    continue
                if cosine_dot(vec_i, vec_j) >= sim_threshold:
                    group.append(rec_j)
                    used.add(rec_j.id)
            if len(group) >= 2:
                clusters.append(group)
        clusters.sort(key=lambda g: -len(g))
        if not clusters and items:
            # 没有高相似碎片时，抽最早的最多 15 条扫描已过期一次性事件
            clusters.append([rec for rec, _ in items[:15]])
        return clusters

    @staticmethod
    def build_consolidation_prompt(cluster: Sequence[MemoryRecord], *, now_label: str) -> str:
        lines = "\n".join(
            f"- [#{m.id} | {m.source}] {m.content}" for m in cluster
        )
        return (
            f"你是长期记忆整理助手（当前参考时间：{now_label}）。请审阅下面这组非置顶记忆，仅做高把握度的精炼归纳：\n"
            "严格只输出一个合法 JSON 对象：\n"
            '{"merges": [{"source_ids": [1, 2], "content": "合并后完整陈述", "reason": "简短原因"}], '
            '"archives": [{"id": 3, "reason": "过期一次性事件"}]}\n\n'
            "安全守则：\n"
            "1. 仅合并明显表述同一件事或互补碎片的条目（保留全部关键事实与人名/设备/数值，不丢信息）。\n"
            "2. 仅归档确定早已过期、无长期参考价值的一次性临时事件；拿不准的一律保留不操作。\n"
            "3. 若本组都清晰有用，返回空列表 {\"merges\": [], \"archives\": []}。\n\n"
            f"## 待整理记忆组\n{lines}"
        )

    @staticmethod
    def parse_consolidation_output(raw_text: str) -> tuple[list[dict], list[dict]]:
        data = _extract_json_object(raw_text)
        merges: list[dict] = []
        archives: list[dict] = []
        raw_merges = data.get("merges")
        if isinstance(raw_merges, list):
            for item in raw_merges[:6]:
                if not isinstance(item, dict):
                    continue
                sids = [x for x in (item.get("source_ids") or []) if isinstance(x, int) and not isinstance(x, bool)]
                content = str(item.get("content") or "").strip()
                reason = str(item.get("reason") or "合并重复/碎片记忆").strip()
                if len(set(sids)) >= 2 and 4 <= len(content) <= 220:
                    merges.append({"source_ids": list(dict.fromkeys(sids)), "content": content, "reason": reason})
        raw_archives = data.get("archives")
        if isinstance(raw_archives, list):
            for item in raw_archives[:8]:
                if not isinstance(item, dict):
                    continue
                mid = item.get("id")
                reason = str(item.get("reason") or "归档过期临时记忆").strip()
                if isinstance(mid, int) and not isinstance(mid, bool):
                    archives.append({"id": mid, "reason": reason})
        return merges, archives

    async def consolidate_scope(
        self,
        hub: RuntimeHub,
        scope_key: str,
        *,
        force: bool = False,
    ) -> dict:
        t0 = time.perf_counter()
        vol = hub.store.scope_memory_volume(scope_key, exclude_pinned=True)
        over_cap = (
            vol["count"] >= int(hub.config.consolidate_min_memories)
            or vol["total_chars"] >= int(hub.config.consolidate_min_chars)
        )
        enough_delta = vol["new_since_last"] >= int(hub.config.consolidate_min_delta)
        if not force and not (over_cap and enough_delta):
            return {
                "ok": True,
                "skipped": True,
                "reason": "未达容量整理阈值",
                "volume": vol,
            }

        emb_model = hub.embedding_client.model
        emb_dim = hub.embedding_client.dim
        items = hub.store.list_active_memories_with_vectors(
            scope_key, model=emb_model, dim=emb_dim, exclude_pinned=True
        )
        if len(items) < 2:
            return {"ok": True, "skipped": True, "reason": "非置顶活跃记忆不足 2 条", "volume": vol}

        clusters = self.cluster_memories(items, sim_threshold=0.62, max_cluster=12)[:2]
        primary = hub.config.agy_model if hub.config.backend == "agy_acp" else hub.current_model_label()
        target_model = (hub.config.consolidation_model or "").strip() or (
            primary if hub.config.backend == "agy_acp" else ""
        )
        now_label = time.strftime("%Y-%m-%d %H:%M")

        merges_done = 0
        archives_done = 0
        logs_created = 0
        used_model = target_model or primary

        for cluster in clusters:
            allowed_ids = {m.id for m in cluster}
            prompt = self.build_consolidation_prompt(cluster, now_label=now_label)
            raw_text, ret_model, _lat, _usage = await hub.backend.complete_text(
                scope_key=f"consolidate:{scope_key}",
                prompt_text=prompt,
                model_override=target_model,
                reset_scope=True,
                timeout_sec=40.0,
            )
            if ret_model:
                used_model = ret_model
            merges, archives = self.parse_consolidation_output(raw_text)

            for m_op in merges:
                valid_src = [sid for sid in m_op["source_ids"] if sid in allowed_ids]
                if len(valid_src) < 2:
                    continue
                res = hub.store.apply_consolidation_merge(
                    scope_key,
                    valid_src,
                    m_op["content"],
                    reason=m_op["reason"],
                )
                if res is None:
                    continue
                new_mid, _log_id = res
                merges_done += 1
                logs_created += 1
                allowed_ids.difference_update(valid_src)
                if hub.embedding_client.is_available():
                    emb = await hub.embedding_client.embed_content(
                        text=m_op["content"],
                        task_type="RETRIEVAL_DOCUMENT",
                        timeout_sec=5.0,
                    )
                    if emb.used and emb.vector is not None:
                        hub.store.upsert_memory_vector(
                            new_mid,
                            model=emb_model,
                            dim=len(emb.vector),
                            content_hash=content_sha1(m_op["content"]),
                            vec=emb.vector,
                        )

            for a_op in archives:
                mid = a_op["id"]
                if mid not in allowed_ids:
                    continue
                log_id = hub.store.apply_consolidation_archive(scope_key, mid, reason=a_op["reason"])
                if log_id is not None:
                    archives_done += 1
                    logs_created += 1
                    allowed_ids.discard(mid)

        return {
            "ok": True,
            "skipped": False,
            "merges": merges_done,
            "archives": archives_done,
            "logs_created": logs_created,
            "model": used_model,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
