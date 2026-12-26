"""主人私聊的轻互动。快捷建议只填写可手动输入的短句，不携带账号或命令。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .memory_cues import safe_detail

if TYPE_CHECKING:
    from .runtime_hub import RuntimeHub

_LIFE_ACTIONS = {
    "摸摸鱼头": "praise",
    "投喂大白饭": "feed_rice",
    "投喂小鱼干": "feed_snack",
    "给鱼盖被子": "nap",
}
_POKE = "戳戳大肥鱼"
_NOW = "看看鱼在干嘛"
_CALENDAR = "看看陪伴日历"
DRAW_MEMORY = "捞一条回忆"
READ_WATCH = "看看未读动态"
PRIVATE_ACTIONS = frozenset((*_LIFE_ACTIONS, _POKE, _NOW, _CALENDAR, DRAW_MEMORY, READ_WATCH))

# 官方戳一戳事件只触发被动文本回复，不模拟客户端回戳。
_POKES = {
    "sleepy": ("唔……刚把尾巴卷进被子里。给你留了个角，要一起窝会儿吗？", "给鱼盖被子"),
    "hungry": ("咕噜……你听到了？刚才响的是肚子，不是消息提示音。", "投喂大白饭"),
    "focused": ("诶！被你这么一戳，本鱼刚数到第几颗泡泡来着？", "摸摸鱼头"),
    "pouty": ("刚才还在嘴硬呢。你一来，尾巴先偷偷摇起来了。", "摸摸鱼头"),
    "caring": ("嗯，我在。你靠过来一点，今天想说多少就说多少。", "摸摸鱼头"),
    "bubbly": ("抓到一根戳鱼的手指！罚你陪本鱼转一圈～", "投喂小鱼干"),
    "cozy": ("咕噜。刚好游到你手边，你就发现我啦。", "摸摸鱼头"),
}


def watch_digest(events: list[dict]) -> str:
    """展示本地已收到的三条动态，去掉外链与多余换行。"""
    if not events:
        return "海面静悄悄的，暂时没有新的未读动态。"
    def plain(value: str, limit: int) -> str:
        return " ".join(re.sub(r"https?://\S+", "", value, flags=re.I).split())[:limit]

    lines = ["刚捞到这些动态，按时间从早到晚排好啦。"]
    for event in reversed(events[:3]):
        author = plain(str(event.get("author") or ""), 32) or "关注账号"
        summary = plain(str(event.get("summary") or ""), 180) or "分享了一条链接"
        lines.append(f"· {author}　{summary}")
    return "\n".join(lines)


def draw_memory(hub: RuntimeHub, scope_key: str, previous: int) -> tuple[str, tuple[str, ...], int]:
    """按主人主动请求，从此私聊置顶项中轮换，不读群聊、归档、聊天原文或其它账户。"""
    memories = [m for m in hub.store.list_pinned_memories(scope_key, limit=12)
                if m.pinned and 3 <= len(m.content) <= 180 and safe_detail(m.content)]
    if not memories:
        return "小网兜里还是空的。等你把咱俩的小事置顶，再来捞捞看吧。", (_NOW, _CALENDAR), 0
    last = next((i for i, m in enumerate(memories) if m.id == previous), -1)
    picked = memories[(last + 1) % len(memories)]
    choices = (DRAW_MEMORY, _CALENDAR, _NOW) if len(memories) > 1 else (_CALENDAR, _NOW)
    return f"咕噜，捞到一张咱俩的纸条。\n「{picked.content}」", choices, picked.id


def play_reply(hub: RuntimeHub, command: str, *, repeated: bool = False) -> tuple[str, tuple[str, ...]]:
    """只读当前日程和陪伴天数。只有主人明确点选的生活动作会改变状态。"""
    if command in _LIFE_ACTIONS:
        result = hub.life.apply_interaction(_LIFE_ACTIONS[command], **hub._life_context_kwargs())
        return result["reply"], (_NOW, _CALENDAR)
    snap = hub.get_life_snapshot()
    line, suggestion = _POKES.get(snap["mood_key"], _POKES["cozy"])
    if command == _CALENDAR:
        cal = snap["companion"]
        together = cal.get("together_day")
        met = f"今天是咱俩认识的第 {together} 天。" if together else "还没记下咱俩初见的日子。"
        approx = "大概" if cal["estimated"] else ""
        age = f'{cal["age_years"]} 岁' if cal["age_years"] else f'{cal["age_days"]} 天'
        birthday = (f"从上线那天算起，本鱼{approx}已经 {age} 大啦！" if cal["age_days"]
                    else "今天是本鱼上线的第一天，还是条小鱼苗呢！")
        return met + birthday, (DRAW_MEMORY, suggestion, _NOW)
    if command == _NOW:
        activity = snap["current_slot"]["activity"]
        choices = (suggestion, _CALENDAR)
        if hub.watch_hub.count_unread():
            choices += (READ_WATCH,)
        return f'我这边 {snap["bot_clock_hm"]}，{activity}。现在的心情嘛，{snap["mood_label"]}～', choices
    if repeated:
        line = "怎么又戳！这回本鱼把尾巴藏到你手心里了。"
    return line, (suggestion, _NOW, _CALENDAR)
