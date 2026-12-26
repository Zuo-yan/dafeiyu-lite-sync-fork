"""QQ 官方事件图片安全解析与下载。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 10  # 单轮最多处理并送入模型的图片数量（当前消息、引用消息与合并图片统一限额）
AUTH_CDN = "multimedia.nt.qq.com.cn"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def scene_indexes(data: dict) -> dict[str, str]:
    """ext 中还含有鉴权数据。只取两个引用索引，保留值末尾的等号。"""
    scene = data.get("message_scene")
    indexes = {}
    for entry in (scene.get("ext") or ()) if isinstance(scene, dict) else ():
        if isinstance(entry, str):
            key, _, value = entry.partition("=")
            if key in ("msg_idx", "ref_msg_idx") and 0 < len(value) <= 256:
                indexes[key] = value
    return indexes


def extract_media_and_ref(data: dict) -> tuple[tuple[str, ...], bool, str, str]:
    """解析入站事件中的图片 URL、引用标记、被引用 msg_id 与事件附带引用原文。"""
    reference = data.get("message_reference") or {}
    ref_msg_id = scene_indexes(data).get("ref_msg_idx", "")
    quoted = data.get("message_type") in (103, "103") or bool(reference or ref_msg_id)
    reference = reference if isinstance(reference, dict) else {}
    ref_msg_id = ref_msg_id or str(reference.get("message_id") or "").strip()
    ref_raw_text = str(reference.get("content") or "").strip()

    attachments = list(data.get("attachments") or ())
    if quoted:
        # 103 事件可能含多个元素。只解析指向的原消息，不展开转发或嵌套记录。
        elements = [e for e in data.get("msg_elements") or () if isinstance(e, dict)]
        matched = next((e for e in elements if ref_msg_id and e.get("msg_idx") == ref_msg_id), None)
        if not matched and len(elements) == 1 and (not ref_msg_id or not elements[0].get("msg_idx")):
            matched = elements[0]
        if matched:
            ref_msg_id = ref_msg_id or str(matched.get("msg_idx") or "").strip()
            ref_raw_text = ref_raw_text or str(matched.get("content") or "").strip()
            attachments.extend(matched.get("attachments") or ())
        attachments.extend(reference.get("attachments") or ())

    return attachment_urls(attachments), quoted, ref_msg_id[:256], ref_raw_text[:6000]


def attachment_urls(attachments: list) -> tuple[str, ...]:
    urls: dict[str, None] = {}
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        kind = str(attachment.get("content_type") or "").lower().strip()
        filename = str(attachment.get("filename") or "").strip()
        ext = Path(filename).suffix.lower() if filename else ""
        url = attachment.get("url")
        has_dims = bool(attachment.get("width") and attachment.get("height"))
        is_image = (
            kind == "image"
            or kind.startswith("image/")
            or ext in IMAGE_EXTS
            or ((not kind or kind == "application/octet-stream") and has_dims)
        )
        if isinstance(url, str) and url.strip() and len(url) <= 8192 and is_image:
            urls[url.strip()] = None
            if len(urls) >= MAX_IMAGES:
                break
    return tuple(urls)


def image_extension(data: bytes | bytearray) -> str | None:
    """依据文件魔数识别图片扩展名（支持 JPG / PNG / WEBP / GIF）。"""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    return None


async def download_image(
    session: aiohttp.ClientSession,
    token: object,
    url: str,
    directory: Path,
    index: int,
) -> Path | None:
    """从官方白名单图片域名安全下载单张图片并写入临时目录。"""
    if url.startswith("//"):
        url = "https:" + url
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.port not in (None, 443)
            or not (host == AUTH_CDN or host.endswith((".qpic.cn", ".ugcimg.cn")))
        ):
            return None

        headers: dict[str, str] = {}
        if host == AUTH_CDN and token is not None:
            await token.check_token()
            headers["Authorization"] = token.get_string()

        for attempt in range(2):
            try:
                async with session.get(url, headers=headers, allow_redirects=False) as response:
                    if response.status != 200 or (response.content_length or 0) > MAX_IMAGE_BYTES:
                        if attempt == 0 and response.status >= 500:
                            await asyncio.sleep(0.5)
                            continue
                        print(f"Image download skipped: host={host} status={response.status}", flush=True)
                        return None
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        data.extend(chunk)
                        if len(data) > MAX_IMAGE_BYTES:
                            return None
                extension = image_extension(data)
                if extension:
                    path = directory / f"attachment-{index}{extension}"
                    path.write_bytes(data)
                    return path
                print(f"Image download unsupported magic: host={host} bytes={len(data)}", flush=True)
                return None
            except (OSError, TimeoutError, aiohttp.ClientError) as err:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                print(f"Image download failed: host={host} err={type(err).__name__}", flush=True)
                return None
    except (ValueError, RuntimeError) as err:
        print(f"Image download rejected: err={type(err).__name__}", flush=True)
        return None
    return None


async def download_images(token: object, urls: tuple[str, ...], directory: Path) -> list[Path]:
    """并发下载一组候选图片（去重并按 MAX_IMAGES 截断；单张异常不影响其余图片）。"""
    unique_urls = tuple(dict.fromkeys(urls))[:MAX_IMAGES]
    if not unique_urls:
        return []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        results = await asyncio.gather(
            *(download_image(session, token, url, directory, index) for index, url in enumerate(unique_urls)),
            return_exceptions=True,
        )
    # 某个附件令牌刷新失败时，保留同一条消息的文字和其它正常图片。
    paths: list[Path] = []
    for item in results:
        if isinstance(item, asyncio.CancelledError):
            raise item
        if isinstance(item, BaseException):
            print(f"Image download unexpected error: err={type(item).__name__}", flush=True)
            continue
        if isinstance(item, Path):
            paths.append(item)
    return paths
