"""从只读表情包清单文件在启动时幂等导入初始表情包元数据。"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .storage import LiteStore

logger = logging.getLogger(__name__)


def seed_stickers_from_manifest(
    store: LiteStore,
    sticker_dir: Path,
    manifest_path: Path,
) -> int:
    """读取表情包清单并幂等写入缺失的条目；已存在别名或缺少图片文件时安全跳过。"""
    if not manifest_path.is_file():
        logger.debug("未找到表情包种子清单，跳过初始化: %s", manifest_path)
        return 0

    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        logger.warning("读取表情包种子清单失败 (%s): %s", manifest_path, err)
        return 0

    items = payload.get("stickers") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        logger.warning("表情包种子清单格式无效（缺少 stickers 列表）: %s", manifest_path)
        return 0

    inserted = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        alias = str(item.get("alias") or "").strip()
        file_name = str(item.get("file_name") or "").strip()
        if not alias or not file_name or Path(file_name).name != file_name:
            continue
        if store.get_sticker_by_alias(alias) is not None:
            continue
        img_path = sticker_dir / file_name
        if not img_path.is_file():
            continue

        fmt = str(item.get("fmt") or img_path.suffix.lstrip(".")).strip().lower() or "png"
        store.upsert_sticker(
            alias=alias,
            file_name=file_name,
            fmt=fmt,
            tags=str(item.get("tags") or ""),
            scene=str(item.get("scene") or ""),
            description=str(item.get("description") or ""),
            is_exclusive=bool(item.get("is_exclusive", True)),
            enabled=bool(item.get("enabled", True)),
        )
        inserted += 1
    return inserted
