"""QQ 被动回复协议。入站 id 只作当前事件的回复凭据，REFIDX 只作本地引用键。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import re

from botpy import errors
from botpy.http import Route

from .integrations import sanitize_qq_outbound_urls
from .qq_inbox import expired

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Receipt:
    content: str = ""
    msg_id: str = ""
    ref_idx: str = ""

    @property
    def indexes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(k for k in (self.msg_id, self.ref_idx) if k))


def response_dict(raw: object) -> dict:
    # qq-botpy 1.2.1 对带 charset 的 JSON 响应返回 str。
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    if raw.get("code") not in (None, 0, "0"):
        raise errors.ServerError(f'{raw["code"]} {raw.get("message", "")}')
    return raw


def receipt(raw: object, content: str = "") -> Receipt | None:
    reply = response_dict(raw)
    if not (reply.get("id") or reply.get("timestamp")):
        return None
    ext = reply.get("ext_info")
    ref_idx = ext.get("ref_idx") if isinstance(ext, dict) else ""
    return Receipt(content, str(reply.get("id") or ""), str(ref_idx or "")[:256])


def _category(err: Exception) -> str:
    # SDK 有时仅保留 message。40034005 在现行文档表示过期，旧网关也曾用于外链错误。
    text = str(err).lower()
    if any(k in text for k in ("已过期", "回复时间或次数超限", "expired", "越权", "用户拒收")):
        return "expired_or_denied"
    if "消息被去重" in text or "40054005" in text:
        return "duplicate"
    if "非法链接" in text or ("url" in text and any(w in text for w in ("不允许", "备案", "非法", "白名单"))):
        return "url"
    if "消息长度超限" in text or "消息过长" in text or "40054007" in text or "40054018" in text:
        return "length"
    if "引用消息" in text or "message_reference" in text or "ref_idx" in text:
        return "unsupported"
    if (isinstance(err, (errors.AuthenticationFailedError, errors.NotFoundError,
                         errors.MethodNotAllowedError, errors.SequenceNumberError))
            or re.search(r"\b(?:304103|40034\d{3}|40054004|40054013)\b", text)
            or any(k in text for k in ("内容违规", "内容无效", "无好友关系", "频控", "无效", "未授权"))):
        return "rejected"
    if (isinstance(err, errors.ForbiddenError)
            or any(k in text for k in ("无权限", "不支持", "参数", "unsupported", "suggest_prompt", "invalid field"))):
        return "unsupported"
    return "retry"


async def private_request(http: object, message: object, **payload) -> object:
    """走 SDK 的已鉴权 HTTP 客户端，补充旧版 C2CMessage.reply 尚未暴露的字段。"""
    if not getattr(message, "id", "") or expired(message):
        raise ValueError("被动消息已过期")
    route = Route("POST", "/v2/users/{openid}/messages", openid=message.author.user_openid)
    return await http.request(route, json={"msg_id": message.id, **payload})


class TypingNotice:
    """慢私聊只发一次正在输入；发出尝试后保守预留一个被动序号，绝不等它才发正文。"""

    DELAY_SEC = 2.5

    def __init__(self, http: object, message: object):
        self.http = http
        self.message = message
        self.attempted = False
        self.failed = False

    async def run(self) -> None:
        await asyncio.sleep(self.DELAY_SEC)
        if expired(self.message):
            return
        self.attempted = True
        try:
            async with asyncio.timeout(2):
                result = response_dict(await private_request(
                    self.http, self.message, msg_type=6, msg_seq=1,
                    input_notify={"input_type": 1, "input_second": 12},
                ))
                self.failed = not result
        except Exception:
            self.failed = True


async def send_text(message: object, content: str, *, sequence: int = 1, max_attempts: int = 3,
                    http: object | None = None, suggestions: tuple[str, ...] = (),
                    reply_to_idx: str = "") -> Receipt | None:
    """确定性拒发立即结束；网络结果未知才按原 msg_seq 重试，防止超时重复回复。"""
    ambiguous_content = ""
    extra = {}
    if suggestions and http is not None:
        extra["suggest_prompt"] = [{"text": s[:20]} for s in suggestions[:3]]
    if reply_to_idx and http is not None:
        extra["message_reference"] = {"message_id": reply_to_idx}
    for attempt in range(1, max_attempts + 1):
        if expired(message):
            return None
        try:
            if extra:
                raw = await private_request(http, message, content=content, msg_type=0, msg_seq=sequence, **extra)
            else:
                raw = await message.reply(content=content, msg_seq=sequence)
            sent = receipt(raw, content)
            if sent:
                return sent
            category = "retry"
        except Exception as err:
            category = _category(err)
        if category == "duplicate":
            return Receipt(ambiguous_content) if ambiguous_content else None
        if extra and category in ("unsupported", "retry"):
            # 无回执也保持原序号，以免建议和降级文本都送达。
            if category == "retry":
                ambiguous_content = content
            extra.clear()
            continue
        if category == "url":
            cleaned = sanitize_qq_outbound_urls(content)
            if cleaned != content:
                content = cleaned
                continue
        if category == "length" and len(content) > 450:
            content = content[:449].rstrip() + "…"
            continue
        if category != "retry":
            logger.warning("QQ 文字未送达 (%s)", category)
            return None
        ambiguous_content = content
        if attempt < max_attempts:
            await asyncio.sleep(1.2 * attempt)
    return None
