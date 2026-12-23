"""从 MaiBot 历史备份库只读导入 26 张「大肥鱼专属」表情包（含 GIF / WebP 动静图）到 dafeiyu-lite。"""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from dafeiyu_lite.config import AppConfig  # noqa: E402
from dafeiyu_lite.storage import LiteStore  # noqa: E402

DEFAULT_BACKUP_ROOT = Path(r"G:\AI\maibot-data-20261206-093943")

# 为 26 张大肥鱼专属表情设定直观简短中文别名，便于模型选图与群友点名
ALIAS_MAP: dict[int, str] = {
    338: "肥鱼晚安",
    339: "肥鱼开饭",
    340: "肥鱼无语",
    342: "肥鱼生气",
    343: "肥鱼委屈",
    346: "肥鱼秒怂",
    347: "肥鱼心虚",
    350: "肥鱼吐槽",
    351: "肥鱼累瘫",
    526: "肥鱼摇摆",
    527: "肥鱼微笑",
    599: "肥鱼害羞",
    607: "肥鱼点赞",
    616: "肥鱼花痴",
    684: "肥鱼敲锅",
    696: "肥鱼暴富",
    741: "肥鱼财迷",
    841: "肥鱼投喂",
    864: "肥鱼发钱",
    869: "肥鱼干饭",
    871: "肥鱼可怜",
    873: "肥鱼杀气",
    889: "肥鱼摸头",
    891: "肥鱼哦鲸鲸",
    895: "肥鱼挥刀",
    1664: "肥鱼讨饭",
}


def parse_desc_meta(description: str) -> tuple[str, str]:
    """从备份 description 中解析出情绪标签 tags 与适用场景 scene。"""
    text = (description or "").strip()
    tags = ""
    scene = ""
    m_tags = re.search(r"(?:标签|情绪)[：:]\s*([^；\n]+)", text)
    if m_tags:
        tags = m_tags.group(1).strip()
    m_scene = re.search(r"场景[：:]\s*([^\n]+)", text)
    if m_scene:
        scene = m_scene.group(1).strip()
    if not tags and "｜" in text:
        parts = text.split("｜")
        if len(parts) >= 2 and len(parts[-1]) <= 30:
            tags = parts[-1].strip()
    return tags, scene


def import_exclusive_stickers(
    store: LiteStore,
    *,
    stickers_dir: Path,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
) -> int:
    """只读读取历史 MaiBot.db 中已注册的 26 张大肥鱼专属表情并幂等迁入。"""
    db_path = backup_root / "data" / "MaiBot.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"未找到历史备份数据库: {db_path}")

    stickers_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """
            SELECT id, description, full_path, query_count
            FROM images
            WHERE image_type='EMOJI'
              AND is_registered=1
              AND (is_banned=0 OR is_banned IS NULL)
              AND (no_file_flag=0 OR no_file_flag IS NULL)
              AND description LIKE '%大肥鱼专属%'
            ORDER BY query_count DESC, id ASC
            """
        ).fetchall()
    finally:
        conn.close()

    count = 0
    for rid, desc, rel_path, qcnt in rows:
        legacy_id = int(rid)
        src = backup_root / rel_path
        if not src.is_file():
            continue
        alias = ALIAS_MAP.get(legacy_id, f"肥鱼_{legacy_id}")
        ext = src.suffix.lower() or ".png"
        file_name = f"{alias}{ext}"
        dst = stickers_dir / file_name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        tags, scene = parse_desc_meta(str(desc or ""))
        store.upsert_sticker(
            legacy_id=legacy_id,
            alias=alias,
            file_name=file_name,
            fmt=ext.lstrip("."),
            tags=tags,
            scene=scene,
            description=str(desc or ""),
            is_exclusive=True,
            enabled=True,
            usage_count=int(qcnt or 0),
        )
        count += 1
    return count


def main() -> None:
    cfg = AppConfig()
    cfg.load_persisted_settings()
    cfg.ensure_dirs()
    store = LiteStore(cfg.db_path)
    total = import_exclusive_stickers(store, stickers_dir=cfg.stickers_dir)
    print(f"已导入并同步 {total} 张大肥鱼专属表情包到 {cfg.stickers_dir}")


if __name__ == "__main__":
    main()
