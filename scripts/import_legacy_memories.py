"""从历史备份快照幂等导入群聊与私聊记忆到 LiteStore（物理隔离）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from dafeiyu_lite.config import AppConfig  # noqa: E402
from dafeiyu_lite.storage import LiteStore  # noqa: E402

DEFAULT_GROUP_JSON = Path(r"D:\GPT\Codex\2026-12-06\new-chat\work\qq-local\guowang-fuxian-memory.json")
DEFAULT_PRIVATE_JSON = Path(r"D:\GPT\Codex\2026-12-06\new-chat\work\qq-local\dafeiyu-memory.json")


def import_all(
    store: LiteStore,
    *,
    group_scope: str = "group:guowang_fuxian",
    private_scope: str = "private:owner",
    group_json: Path = DEFAULT_GROUP_JSON,
    private_json: Path = DEFAULT_PRIVATE_JSON,
) -> tuple[int, int]:
    """分别将旧群聊记忆与旧私聊记忆导入各自隔离作用域，返回新增条目数。"""
    group_raw = json.loads(Path(group_json).read_text(encoding="utf-8"))
    group_items = [("legacy_group", str(item).strip()) for item in group_raw if str(item).strip()]
    g_count = store.import_legacy(group_scope, group_items)

    private_raw = json.loads(Path(private_json).read_text(encoding="utf-8"))
    private_items = []
    for item in private_raw:
        if isinstance(item, list) and len(item) == 2:
            private_items.append((str(item[0]).strip(), str(item[1]).strip()))
        elif str(item).strip():
            private_items.append(("legacy_private", str(item).strip()))
    p_count = store.import_legacy(private_scope, private_items)
    return g_count, p_count


def main() -> None:
    parser = argparse.ArgumentParser(description="导入大肥鱼历史群聊与私聊记忆")
    parser.add_argument("--db", type=Path, default=AppConfig().db_path)
    parser.add_argument("--group-scope", default="group:guowang_fuxian")
    parser.add_argument("--private-scope", default="private:owner")
    args = parser.parse_args()

    store = LiteStore(args.db)
    g_added, p_added = import_all(
        store,
        group_scope=args.group_scope,
        private_scope=args.private_scope,
    )
    g_total = len(store.list_memories(args.group_scope))
    p_total = len(store.list_memories(args.private_scope))
    print(f"导入完成：群聊新增 {g_added} 条（共 {g_total} 条），私聊新增 {p_added} 条（共 {p_total} 条）。")


if __name__ == "__main__":
    main()
