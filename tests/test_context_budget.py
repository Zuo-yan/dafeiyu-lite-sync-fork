"""长对话的隐私过滤、细节定位与本地摘录。"""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from dafeiyu_lite.context_budget import MAX_INPUT_CHARS, TOOL_CHARS, condense_tool, excerpt, head_tail
from dafeiyu_lite.memory_cues import explicit_memory, safe_detail, summarize_episode_cue
from dafeiyu_lite.storage import LiteStore


class ContextBudget(unittest.TestCase):
    def test_small_limits_and_long_output(self):
        text = "天气预报\n" + "\n".join(f"小岛 {i} 晴天" for i in range(1000)) + "\n天气结论"
        for limit in (0, 1, 2, 3, 5, 8, 13, 32, 60, TOOL_CHARS):
            self.assertLessEqual(len(head_tail(text, limit)), limit)
            self.assertLessEqual(len(excerpt(text, {"782"}, limit)), limit)
            self.assertLessEqual(len(condense_tool(text, "782 小岛", limit)), limit)
        short = condense_tool(text, "782 小岛")
        self.assertIn("小岛 782 晴天", short)
        self.assertIn("天气预报", short)
        self.assertIn("天气结论", short)
        self.assertEqual(condense_tool("很短", "不相关"), "很短")
        unbroken = "甲" * 2600 + "珊瑚花是一种海洋动物" + "乙" * 2600
        self.assertIn("珊瑚花是一种海洋动物", condense_tool(unbroken, "珊瑚花"))

    def test_consecutive_text_respects_privacy_and_explicit_memory(self):
        self.assertTrue(safe_detail("长" * MAX_INPUT_CHARS))
        for msg in ("这是秘密，别\n记", "我的邮箱是 fish.demo+test@example.invalid", "一串数字 1234\n5678"):
            self.assertFalse(safe_detail(msg))
        self.assertIn("牛奶加桂花", explicit_memory("我回来了\n记住我喜欢牛奶加桂花")["content"])
        self.assertIsNone(explicit_memory("不要记\n记住这件小事"))

    def test_keyword_in_middle_of_a_long_turn_is_visible_in_short_recall(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LiteStore(Path(tmp) / "long.sqlite3")
            body = "看" * 2500 + "我给猫咪起名叫杏仁奶盖" + "啦" * 2600
            store.append_turn("private:self", role="user", sender_id="self", content=body)
            store.append_turn("private:other", role="user", sender_id="other", content=body.replace("猫咪", "鹦鹉"))
            rows = store.search_turn_details("private:self", "猫咪杏仁奶盖还好吗", before_id=999)
            self.assertEqual(len(rows), 1)
            self.assertIn("我给猫咪起名叫杏仁奶盖", summarize_episode_cue(rows[0].content))
            self.assertNotIn("鹦鹉", rows[0].content)
            self.assertLessEqual(len(rows[0].content), 308)
            # 模拟需要补建索引的旧库。新库首次启动时已经完成一次空表回填。
            with closing(store._connect()) as db, db:
                db.execute("DELETE FROM kv_state WHERE key='detail_backfill_before'")
                db.execute("DELETE FROM turn_details_fts")
            self.assertEqual(store.backfill_turn_details(10), 2)
            self.assertTrue(store.search_turn_details("private:self", "杏仁奶盖", before_id=999))
            self.assertEqual(store.backfill_turn_details(10), 0)
