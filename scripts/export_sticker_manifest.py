"""从 dafeiyu-lite 运行时 SQLite 数据库只读导出表情包元数据清单（供公开仓库启动种子导入）。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote


def export_manifest(db_path: Path) -> dict:
    """以只读方式读取 stickers 表非隐私元数据并构造清单字典。"""
    resolved = db_path.resolve()
    uri = f"file:{quote(resolved.as_posix())}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT alias, file_name, fmt, is_exclusive, tags, scene, description, enabled
            FROM stickers
            ORDER BY id ASC
            """
        ).fetchall()
    finally:
        conn.close()

    stickers = [
        {
            "alias": str(row["alias"]),
            "file_name": str(row["file_name"]),
            "fmt": str(row["fmt"]),
            "is_exclusive": bool(row["is_exclusive"]),
            "tags": str(row["tags"] or ""),
            "scene": str(row["scene"] or ""),
            "description": str(row["description"] or ""),
            "enabled": bool(row["enabled"]),
        }
        for row in rows
    ]
    return {"version": 1, "stickers": stickers}


def main() -> None:
    parser = argparse.ArgumentParser(description="只读导出 dafeiyu-lite 表情包元数据清单 JSON。")
    parser.add_argument("db_path", type=Path, help="SQLite 数据库路径（如 /opt/dafeiyu-lite/runtime/dafeiyu_lite.sqlite3）")
    args = parser.parse_args()
    manifest = export_manifest(args.db_path)
    # 明确以 UTF-8 输出到 stdout，避免非 UTF-8 locale 下中文转义
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
