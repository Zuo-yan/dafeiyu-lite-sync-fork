"""人设加载、上下文组装与结构化输出校验。"""

from __future__ import annotations

import datetime
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from .storage import EpisodeRecord, MemoryRecord, RefEntry, StickerRecord, TurnRecord


PLAIN_TEXT_RULE = (
    "文本格式规范：QQ 聊天气泡不支持任何 Markdown 渲染，reply 中严禁使用双星号加粗、单星号斜体、星号或短横线列表、"
    "反引号/代码块、井号标题等语法，一律用自然的纯文本口语表达（需要分点时用「首先/其次」或换行直接叙述）；"
    "正常标点与单个感叹号语气照常使用。"
)
PLAIN_TEXT_RULE_SHORT = "纯文本输出：QQ 不支持 Markdown，禁用双星号加粗、星号/短横线列表、反引号与井号标题，感叹号照常。"

_CODE_FENCE_RE = re.compile(r"^[ \t]*`{3,}[^\n`]*$", re.MULTILINE)
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_STAR_BULLET_RE = re.compile(r"^[ \t]*\*[ \t]+(?=\S)", re.MULTILINE)
_BOLD_STAR_RE = re.compile(r"\*{2,}(?=\S)(.+?)(?<=\S)\*{2,}", re.DOTALL)
_BOLD_UNDERSCORE_RE = re.compile(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])", re.DOTALL)
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.DOTALL)
_ITALIC_STAR_RE = re.compile(r"(?<![*A-Za-z0-9])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*A-Za-z0-9])")
_WORDISH_RE = re.compile(r"[A-Za-z0-9\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def _italic_star_sub(match: re.Match[str]) -> str:
    inner = match.group(1)
    # 内部没有任何文字/数字时多半是颜文字（如 *^_^* / (*´▽`*)），原样保留
    if not _WORDISH_RE.search(inner):
        return match.group(0)
    return inner


def sanitize_qq_plain_text(text: str) -> str:
    """QQ 气泡为纯文本环境：确定性剥离 Markdown 加粗/斜体/列表/标题/代码标记，保留内部文字与正常标点。

    幂等；不会误伤数学乘号（2*3*4、5 * 3）、颜文字中的单个星号与感叹号。
    """
    if not text:
        return text
    out = text.replace("\r\n", "\n")
    out = _CODE_FENCE_RE.sub("", out)
    out = out.replace("`", "")
    out = _HEADING_RE.sub("", out)
    out = _STAR_BULLET_RE.sub("", out)
    out = _BOLD_STAR_RE.sub(r"\1", out)
    out = _BOLD_UNDERSCORE_RE.sub(r"\1", out)
    out = _STRIKE_RE.sub(r"\1", out)
    out = _ITALIC_STAR_RE.sub(_italic_star_sub, out)
    # 兜底：配对失败残留的连续星号（如被截断的 **加粗）
    out = re.sub(r"\*{2,}", "", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def load_persona_text(path: Path) -> str:
    """读取清洗后的纯文本人设卡。"""
    return Path(path).read_text(encoding="utf-8").strip()


def load_reply_schema(path: Path) -> dict:
    """读取统一结构化回复 JSON Schema。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


@dataclass(slots=True)
class PromptBundle:
    """单轮组装后的完整提示词上下文。"""

    prompt_text: str
    schema: dict


def build_turn_prompt(
    *,
    persona_text: str,
    schema: dict,
    scope_type: str,  # "group" | "private"
    scope_name: str,
    sender_label: str,
    is_owner: bool,
    current_text: str,
    recent_turns: list[TurnRecord],
    recalled_memories: list[MemoryRecord],
    quoted_ref: RefEntry | None,
    quoted_raw_text: str,
    image_status: str,
    available_stickers: Iterable[str | StickerRecord],
    allow_memory_write: bool,
    allow_sticker: bool = True,
    sticker_mode: str = "normal",  # "normal" | "soft_cooldown" | "blocked"
    runtime_context_note: str = "",
    spacetime_note: str = "",
    topic_gap_sec: int = 900,
    pinned_memories: Iterable[MemoryRecord] = (),
    recalled_episodes: Iterable[EpisodeRecord] = (),
    user_tz: str = "Asia/Shanghai",
    rolling_summary: str = "",
    allow_native_web_search: bool = False,
    suggest_web_search: bool = False,
    rewrite_feedback: str = "",
) -> PromptBundle:
    """将人设、隔离边界、记忆、短期上下文、引用和图片状态组装为高可读 Prompt。"""
    sections: list[str] = [persona_text]

    # 1. 当前会话与身份边界
    role_desc = "已确认的唯一主人（佐言）" if is_owner else "普通群友/熟人"
    if scope_type == "private":
        if allow_memory_write:
            scope_line = (
                f"当前会话：主人私聊（{scope_name}）。当前允许独立记住私聊重要约定；"
                "记忆仅限本私聊独立存储，绝不与群聊互通。"
            )
        else:
            scope_line = f"当前会话：主人私聊（{scope_name}）。记忆仅限私聊，本轮 memory_op.action 必须为 \"none\"。"
    else:
        scope_line = (
            f"当前会话：群聊「{scope_name}」。发言人：{sender_label}（{role_desc}）。"
            "严格保持群聊与私聊隔离，绝不透露任何私聊信息。"
        )
    if spacetime_note:
        scope_line = f"{scope_line}\n{spacetime_note}"
    if runtime_context_note:
        scope_line = f"{scope_line}\n{runtime_context_note}"
    sections.append("## 当前会话上下文\n" + scope_line)

    # 2. 常驻置顶记忆与按需召回记忆（带 #id 供 update 纠错定位，并自动去重）
    pinned_list = list(pinned_memories)
    pinned_ids = {m.id for m in pinned_list}
    if pinned_list:
        pin_lines = [f"- [#{m.id}] {m.content}" for m in pinned_list]
        sections.append(
            "## 核心常驻记忆（高优先级·必须严格遵守，优先于常规常识推断）\n"
            + "\n".join(pin_lines)
        )

    dedup_recalled = [m for m in recalled_memories if m.id not in pinned_ids]
    if dedup_recalled:
        mem_lines = [
            f"- [#{m.id} | {m.source}] {m.content}" for m in dedup_recalled
        ]
        sections.append("## 相关持久化记忆（仅相关时自然参考，勿背清单）\n" + "\n".join(mem_lines))
    else:
        sections.append("## 相关持久化记忆\n（无命中相关记忆）")

    # 2.5 L3 高相关历史情景切片（严格按需注入，控制总字符预算 <= 700）
    episode_list = list(recalled_episodes)
    if episode_list:
        try:
            tz_obj = ZoneInfo(user_tz or "Asia/Shanghai")
        except Exception:
            tz_obj = ZoneInfo("Asia/Shanghai")
        ep_blocks: list[str] = []
        used_ep_chars = 0
        for ep in episode_list[:2]:
            ts_label = ""
            if ep.ended_at or ep.started_at:
                dt = datetime.datetime.fromtimestamp(ep.ended_at or ep.started_at, tz=tz_obj)
                ts_label = dt.strftime("%m-%d %H:%M")
            body = (ep.content or "").strip()
            if len(body) > 350:
                body = body[:349].rstrip() + "…"
            block = f"[{ts_label}]\n{body}" if ts_label else body
            if ep_blocks and used_ep_chars + len(block) > 700:
                break
            ep_blocks.append(block)
            used_ep_chars += len(block)
        if ep_blocks:
            sections.append(
                "## 相关过往对话片段（仅高相关旧事参考，自然衔接勿生硬背诵）\n"
                + "\n\n".join(ep_blocks)
            )

    # 2.8 上一窗口滚动前情提要（长话题无缝接棒）
    clean_summary = (rolling_summary or "").strip()
    if clean_summary:
        sections.append(
            "## 上一段对话前情提要（滚动压缩摘要，用于无缝衔接话题，勿逐字复读）\n"
            + clean_summary[:600]
        )

    # 3. 短期对话轮次（含时间戳与话题断档标记）
    if recent_turns:
        turn_lines: list[str] = []
        prev_ts: float | None = None
        for t in recent_turns:
            if prev_ts is not None and (t.created_at - prev_ts) >= topic_gap_sec:
                turn_lines.append("---（距上一轮超过15分钟，可能是新话题）---")
            who = "大肥鱼" if t.role == "assistant" else (t.sender_label or "群友")
            extra = f" [图注: {t.image_note}]" if t.image_note else ""
            stk = f" [表情包: {t.sticker}]" if t.sticker else ""
            turn_lines.append(f"{who}: {t.content}{extra}{stk}")
            prev_ts = t.created_at
        sections.append("## 最近几轮对话\n" + "\n".join(turn_lines))
    else:
        sections.append("## 最近几轮对话\n（本会话暂无最近对话记录）")

    # 4. 引用上下文与图片状态
    ref_parts: list[str] = []
    if quoted_ref is not None:
        q_img = f" [图注: {quoted_ref.image_note}]" if quoted_ref.image_note else ""
        ref_parts.append(f"引用原消息（来自 {quoted_ref.sender_label}）：{quoted_ref.content}{q_img}")
    elif quoted_raw_text:
        ref_parts.append(f"引用消息原文：{quoted_raw_text}")
    if image_status.startswith("available:"):
        ref_parts.append(f"图片输入：{image_status}（已随本条请求附上原图，请依据实际看到的画面回答）。")
    elif image_status == "unavailable":
        ref_parts.append(
            "图片输入：unavailable（本条消息引用的或附带的图片未获取到原图。若对方是在追问最近几轮对话里你已经看过并描述过的同一张图，可结合已有上文回答；若是未见过的新图，必须明确说没看到原图，请对方把原图附在当前消息中重发，严禁猜图）。"
        )
    else:
        ref_parts.append(
            "图片输入：none（本条消息未附带新图片；若对方在继续追问最近几轮对话中已看过并描述过的图片，直接结合上文自然回答即可；仅当对方要求看一张你从未见过的新图时才说明没收到原图）。"
        )
    sections.append("## 引用与图片状态\n" + "\n".join(ref_parts))

    if allow_native_web_search:
        if suggest_web_search:
            sections.append(
                "## 联网工具指引\n"
                "本轮涉及较强的实时或最新外部信息需求：请先调用内置 search_web 工具查证最新事实后再用大肥鱼口吻自然回答，"
                "切勿只凭旧记忆猜测；严禁调用除 search_web 之外的任何文件、终端或代理工具，也不要向对方报幕“我刚搜了一下”。"
            )
        else:
            sections.append(
                "## 联网工具指引\n"
                "若对方询问最新新闻、新发布版本、实时价格、天气、赛果或你不确定的外部事实时，"
                "可直接调用内置 search_web 工具核实后再自然回答；普通闲聊无需搜索。"
                "严禁调用除 search_web 之外的任何文件、终端或代理工具。"
            )
    else:
        sections.append(
            "## 工具边界\n当前已关闭联网与全部工具调用，请直接基于上下文与记忆作答，切勿调用任何工具。"
        )

    if rewrite_feedback and rewrite_feedback.strip():
        sections.append(
            "## 本轮内部纠偏指令（上版草稿有偏差，请结合此诊断直接重新给出自然、准确的新回复，切勿向对方提及“刚才说错了”或“审校”）\n"
            + rewrite_feedback.strip()
        )

    # 5. 可用表情包（正常克制 / 软冷却可破例 / 连发硬休息）与结构化输出要求
    effective_mode = "blocked" if not allow_sticker else (sticker_mode or "normal")
    if effective_mode != "blocked":
        sticker_labels: list[str] = []
        for item in available_stickers:
            if isinstance(item, StickerRecord):
                hint_parts = [p for p in (item.tags, item.scene) if p]
                hint = "｜".join(hint_parts)
                sticker_labels.append(f"{item.alias}（{hint}）" if hint else item.alias)
            else:
                sticker_labels.append(str(item))
        stickers_str = "、".join(sticker_labels) if sticker_labels else "（无）"
        if effective_mode == "soft_cooldown":
            sticker_rule = (
                "表情包节奏规则（软冷却）：最近刚发过表情包，本轮默认保持纯文字回复（sticker 留空 \"\"）；"
                "仅当本轮对话情绪张力极强、刚好撞上上方某个表情包的绝佳名场面或神级梗点（不发太可惜）时，才破例选那 1 张最贴切的图，宁缺毋滥。"
            )
        else:
            sticker_rule = (
                "表情包节奏规则：sticker 默认留空字符串 \"\"。普通闲聊、问答、科普或解释性回复直接纯文字回答、不要配图；"
                "当情绪饱满、撒娇、吐槽、心虚或正好贴合某个表情包的名场面/整活语境时，自然挑 1 张最贴切的配图（保持克制，不要每句都发）。"
            )
        sticker_section = f"可用表情包名称：{stickers_str}\n{sticker_rule}"
    else:
        sticker_section = "表情包节奏规则：刚才已连续发过表情包，本轮必须纯文字自然回复休息一下，sticker 必须填为空字符串 \"\"。"

    mem_rule = (
        "主动学习与记忆纠错规则："
        "(1) 若本轮对话出现了值得长期记住的明确信息——例如：个人偏好、称呼外号、常用设备与项目、长期约定、生日/纪念日（写明阳历或农历的具体月日，例如「主人生日是阳历5月20日」）、新群梗，或对方明确说「帮我记住/以后记得」，"
        "请主动填 action=\"add\"、target_id=null、content=简短自足的一句陈述（写清主体与核心事实）；"
        "(2) 若对方明确更正了上方某条带 [#id] 的旧记忆（换设备、改约定、信息有误），请填 action=\"update\"、target_id=对应整数id、content=更正后的完整陈述；"
        "(3) 其余普通一次性闲聊、打招呼、临时天气时间问答、纯情绪感叹或不确定是否长期有效时，保持 action=\"none\"、target_id=null、content=\"\"。"
        if allow_memory_write
        else "当前会话禁止写入/修改长期记忆：memory_op 必须固定为 {\"action\": \"none\", \"target_id\": null, \"content\": \"\"}。"
    )
    if scope_type == "private":
        bubble_rule = (
            "气泡分段规则（主人私聊）："
            "(1) 日常聊天、吐槽、关心或分享想法时收放自如：随口接话可以干脆简短，聊得起劲或认真回应时也允许单条写得饱满自然一些（但不冗长啰嗦）；"
            "仅在情绪转折、补一句吐槽或换个小意思时自然拆成 2~3 条气泡放进 reply 数组（例如 [\"哈哈真的假的\", \"不过说起来本鱼昨晚也遇到差不多的事...\"]），"
            "一条就能说完就直接放 1 条，绝不为了拆而强行拆碎或硬凑多条；"
            "(2) 遇到正经提问、技术排查、联网查资料、详细科普或写清单方案时，"
            "把结构清晰、完整的回答放进 1 条完整长文本（[\"完整的一整段回答...\"]），不要拆碎。"
        )
    else:
        bubble_rule = (
            "气泡分段规则（群聊）："
            "(1) 日常闲聊、吐槽或接梗时收放自如：可以简短利落，也可以单条写得饱满自然（但别长篇大论刷屏）；"
            "有自然停顿或补刀时可拆成 1~2 条气泡放进 reply 数组（最多不超过 3 条），一条能说完就直接 1 条，不硬凑多条；"
            "(2) 遇到正经提问、技术排查、联网查资料或详细解答时，"
            "把结构清晰、完整的回答放进 1 条完整长文本（[\"完整的一整段回答...\"]），不要拆碎。"
        )

    sections.append(
        "## 本轮用户消息与输出要求\n"
        f"{sticker_section}\n"
        f"{bubble_rule}\n"
        f"当前用户消息（{sender_label}）：{current_text}\n\n"
        "请只输出一个合法 JSON 对象（不要加额外前后缀说明），严格匹配字段：\n"
        "{\"reply\": [\"第一条气泡（正经长答时只放1条完整长文）\"], \"sticker\": \"\", \"memory_op\": {\"action\": \"none|add|update\", \"target_id\": null, \"content\": \"\"}}\n"
        f"{PLAIN_TEXT_RULE}\n"
        f"记忆规则：{mem_rule}"
    )

    return PromptBundle(prompt_text="\n\n".join(sections), schema=schema)


def build_delta_turn_prompt(
    *,
    schema: dict,
    scope_type: str,
    sender_label: str,
    is_owner: bool,
    current_text: str,
    new_memories: Iterable[MemoryRecord] = (),
    new_episodes: Iterable[EpisodeRecord] = (),
    user_tz: str = "Asia/Shanghai",
    quoted_ref: RefEntry | None = None,
    quoted_raw_text: str = "",
    image_status: str = "none",
    available_stickers: Iterable[str | StickerRecord] = (),
    allow_memory_write: bool = True,
    allow_sticker: bool = True,
    sticker_mode: str = "normal",
    runtime_context_note: str = "",
    spacetime_note: str = "",
    allow_native_web_search: bool = False,
    suggest_web_search: bool = False,
    rewrite_feedback: str = "",
) -> PromptBundle:
    """同热窗口第 2~N 轮增量瘦身提示词：只发动态变化量，避免人设与历史对话叠罗汉。"""
    lines: list[str] = []

    meta_parts: list[str] = []
    if spacetime_note:
        meta_parts.append(spacetime_note.strip())
    if runtime_context_note:
        meta_parts.append(runtime_context_note.strip())
    if scope_type == "group":
        role_desc = "主人" if is_owner else "群友"
        meta_parts.append(f"发言人：{sender_label}（{role_desc}）")
    if meta_parts:
        lines.append("【本轮状态】" + " | ".join(meta_parts))

    mem_list = list(new_memories)
    if mem_list:
        lines.append("【本轮新增相关记忆】\n" + "\n".join(f"- [#{m.id}] {m.content}" for m in mem_list))

    ep_list = list(new_episodes)
    if ep_list:
        try:
            tz_obj = ZoneInfo(user_tz or "Asia/Shanghai")
        except Exception:
            tz_obj = ZoneInfo("Asia/Shanghai")
        ep_parts: list[str] = []
        used = 0
        for ep in ep_list[:2]:
            ts_label = ""
            if ep.ended_at or ep.started_at:
                ts_label = datetime.datetime.fromtimestamp(ep.ended_at or ep.started_at, tz=tz_obj).strftime("%m-%d %H:%M")
            body = (ep.content or "").strip()
            if len(body) > 350:
                body = body[:349].rstrip() + "…"
            blk = f"[{ts_label}] {body}" if ts_label else body
            if ep_parts and used + len(blk) > 700:
                break
            ep_parts.append(blk)
            used += len(blk)
        if ep_parts:
            lines.append("【本轮新增过往片段（仅高相关参考）】\n" + "\n".join(ep_parts))

    ref_bits: list[str] = []
    if quoted_ref is not None:
        q_img = f" [图注: {quoted_ref.image_note}]" if quoted_ref.image_note else ""
        ref_bits.append(f"引用（{quoted_ref.sender_label}）：{quoted_ref.content}{q_img}")
    elif quoted_raw_text:
        ref_bits.append(f"引用：{quoted_raw_text}")
    if image_status.startswith("available:"):
        ref_bits.append(f"新附原图 {image_status}，请按画面回答。")
    elif image_status == "unavailable":
        ref_bits.append("引用/附带的新图未拿到原图，若非已看过的图请明确说没看到勿猜图。")
    if ref_bits:
        lines.append("【引用与图片】" + "；".join(ref_bits))

    if allow_native_web_search:
        if suggest_web_search:
            lines.append("【联网】本轮涉最新外部信息，请先调内置 search_web 查证后再自然回答（禁用其他工具）。")
        else:
            lines.append("【联网】需核实实时/最新事实时可调 search_web（禁用其他工具）。")
    else:
        lines.append("【工具】已关闭全部工具调用。")

    if rewrite_feedback and rewrite_feedback.strip():
        lines.append(f"【内部纠偏】{rewrite_feedback.strip()}（勿提及刚才说错或审校）")

    eff_mode = "blocked" if not allow_sticker else (sticker_mode or "normal")
    if eff_mode != "blocked":
        stk_labels = []
        for item in available_stickers:
            if isinstance(item, StickerRecord):
                hint = "｜".join(p for p in (item.tags, item.scene) if p)
                stk_labels.append(f"{item.alias}（{hint}）" if hint else item.alias)
            else:
                stk_labels.append(str(item))
        stk_str = "、".join(stk_labels) if stk_labels else "（无）"
        if eff_mode == "soft_cooldown":
            lines.append(f"【表情包·软冷却】默认留空\"\"，仅绝佳名场面破例选1张：{stk_str}")
        else:
            lines.append(f"【表情包】默认留空\"\"，情绪贴合时选1张：{stk_str}")
    else:
        lines.append("【表情包·硬休息】本轮 sticker 必须为 \"\"。")

    mem_hint = "有长期价值可 add/update，否则 action=\"none\"" if allow_memory_write else "本轮禁写记忆，action 必须为 \"none\""
    lines.append(f"【当前消息（{sender_label}）】{current_text}")
    lines.append(
        "沿用人设与前文约定，仅输出合法 JSON："
        "{\"reply\": [\"气泡（闲聊自然分1~3条或单条饱满，正经问答仅1条完整长文）\"], "
        "\"sticker\": \"\", \"memory_op\": {\"action\": \"none|add|update\", \"target_id\": null, \"content\": \"\"}}"
        f"（记忆：{mem_hint}）。"
        f"{PLAIN_TEXT_RULE_SHORT}"
    )
    return PromptBundle(prompt_text="\n".join(lines), schema=schema)


def _extract_json_object(raw_text: str) -> dict:
    """从纯 JSON、带代码围栏或含尾随杂项字符的响应文本中容错提取首个合法 JSON 对象。"""
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            text = "\n".join(lines[1:-1]).strip()
            if text.startswith("json"):
                text = text[4:].strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 使用 raw_decode 顺序扫描，彻底避免模型在 JSON 后多吐字符触发 Extra data 误报
    decoder = json.JSONDecoder()
    first_dict: dict | None = None
    pos = 0
    while pos < len(text):
        start = text.find("{", pos)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(obj, dict):
            if "reply" in obj or "sticker" in obj:
                return obj
            if first_dict is None:
                first_dict = obj
        pos = max(end, start + 1)

    if first_dict is not None:
        return first_dict
    raise ValueError("Model output does not contain a valid JSON object")


def _truncate_at_natural_boundary(text: str, max_chars: int) -> str:
    """超长文本优先在尾部窗口按段落/句末标点优雅截断，避免拦腰砍断句子。"""
    if len(text) <= max_chars:
        return text
    min_cut = max_chars // 2
    window = text[:max_chars]
    for sep in ("\n\n", "\n"):
        pos = window.rfind(sep, min_cut)
        if pos != -1:
            return window[:pos].rstrip()
    for ch in ("。", "！", "？", "；", "!", "?"):
        pos = window.rfind(ch, min_cut)
        if pos != -1:
            return window[: pos + 1].rstrip()
    return text[: max(1, max_chars - 1)].rstrip() + "…"


def parse_model_output_bubbles(
    raw_text: str,
    *,
    valid_stickers: Iterable[str],
    allow_memory: bool,
    allow_sticker_hint: bool = False,
    max_reply_chars: int = 3000,
    max_bubbles: int = 4,
    max_memory_chars: int = 200,
) -> tuple[str, tuple[str, ...], str, dict]:
    """校验并清洗模型输出，同时兼容数组气泡与旧版纯字符串，返回 `(reply, reply_bubbles, sticker, memory_op)`。"""
    valid_set = set(valid_stickers)
    data = _extract_json_object(raw_text)

    raw_reply = data.get("reply")
    items: list[str] = []
    if isinstance(raw_reply, list):
        for elem in raw_reply:
            s = sanitize_qq_plain_text(str(elem if elem is not None else "").strip())
            if s:
                items.append(s)
        if len(items) > max_bubbles:
            items = items[: max_bubbles - 1] + ["\n".join(items[max_bubbles - 1 :])]
    elif raw_reply is not None:
        s = sanitize_qq_plain_text(str(raw_reply).strip())
        if s:
            items.append(s)

    kept_bubbles: list[str] = []
    total_chars = 0
    for idx, item in enumerate(items):
        sep_cost = 1 if kept_bubbles else 0
        remain = max_reply_chars - total_chars - sep_cost
        if remain <= 0:
            break
        if len(item) > remain:
            clipped = _truncate_at_natural_boundary(item, remain).strip()
            if clipped:
                kept_bubbles.append(clipped)
            break
        kept_bubbles.append(item)
        total_chars += len(item) + sep_cost

    bubbles = tuple(kept_bubbles)
    reply = "\n".join(bubbles).strip()
    sticker = str(data.get("sticker") or "").strip()
    if sticker and not allow_sticker_hint and sticker not in valid_set:
        sticker = ""

    if not bubbles and not sticker:
        raise ValueError("Model output missing both reply and valid sticker")

    default_op = {"action": "none", "target_id": None, "content": ""}
    if not allow_memory:
        return reply, bubbles, sticker, default_op

    raw_op = data.get("memory_op")
    if not isinstance(raw_op, dict):
        return reply, bubbles, sticker, default_op

    action = str(raw_op.get("action") or "none").strip()
    content = str(raw_op.get("content") or "").strip()
    target_id = raw_op.get("target_id")
    if isinstance(target_id, bool) or not isinstance(target_id, int):
        target_id = None

    if action == "add" and content and len(content) <= max_memory_chars:
        return reply, bubbles, sticker, {"action": "add", "target_id": None, "content": content}
    if action == "update" and target_id is not None and content and len(content) <= max_memory_chars:
        return reply, bubbles, sticker, {"action": "update", "target_id": target_id, "content": content}
    return reply, bubbles, sticker, default_op


def parse_model_output(
    raw_text: str,
    *,
    valid_stickers: Iterable[str],
    allow_memory: bool,
    allow_sticker_hint: bool = False,
    max_reply_chars: int = 3000,
    max_memory_chars: int = 200,
) -> tuple[str, str, dict]:
    """兼容旧调用签名，返回 `(reply, sticker, memory_op)`。"""
    reply, _bubbles, sticker, memory_op = parse_model_output_bubbles(
        raw_text,
        valid_stickers=valid_stickers,
        allow_memory=allow_memory,
        allow_sticker_hint=allow_sticker_hint,
        max_reply_chars=max_reply_chars,
        max_memory_chars=max_memory_chars,
    )
    return reply, sticker, memory_op
