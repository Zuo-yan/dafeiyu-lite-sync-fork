"""记忆更新、过期退役、后台 Mem0 相似对账与版本历史测试（v0.41.0）。"""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from aiohttp.test_utils import AioHTTPTestCase

from dafeiyu_lite.config import AppConfig
from dafeiyu_lite.memory_cues import detect_conflict_update, infer_expiry_days, is_refinement_update
from dafeiyu_lite.memory_lifecycle import MemoryReconciler
from dafeiyu_lite.persona import build_turn_prompt, load_reply_schema, parse_model_output_bubbles
from dafeiyu_lite.runtime_hub import RuntimeHub
from dafeiyu_lite.storage import LiteStore
from dafeiyu_lite.webui import WebUIServer


class MemoryUpdateExpiryUnitTests(unittest.TestCase):
    def test_refinement_conflict_and_expiry_heuristics(self) -> None:
        self.assertTrue(
            is_refinement_update(
                "主人喜欢喝生椰拿铁",
                "主人喜欢喝生椰拿铁，平时一般点半糖少冰",
            )
        )
        self.assertFalse(
            is_refinement_update(
                "主人每周三晚上去健身房跑步",
                "主人每周五晚上去健身房举铁",
            )
        )
        self.assertTrue(
            detect_conflict_update(
                "主人最近在打黑神话悟空",
                "主人已经通关了黑神话悟空，改玩绝区零",
            )
        )
        self.assertEqual(infer_expiry_days("主人明天早上九点要开会"), 3)
        self.assertEqual(infer_expiry_days("主人下周要去南京出差三天"), 10)
        self.assertEqual(infer_expiry_days("主人最近感冒发烧有点难受"), 14)
        self.assertIsNone(infer_expiry_days("主人每天早上习惯喝一杯美式咖啡"))
        self.assertIsNone(infer_expiry_days("主人的主力显卡是 RX 9060 XT"))

    def test_schema_and_parser_archive_and_expiry(self) -> None:
        schema = load_reply_schema(Path(__file__).resolve().parent.parent / "data" / "group_reply_schema.json")
        self.assertIn("archive", schema["properties"]["memory_op"]["properties"]["action"]["enum"])
        self.assertIn("expires_in_days", schema["properties"]["memory_op"]["properties"])

        bundle = build_turn_prompt(
            persona_text="你是大肥鱼。",
            schema=schema,
            scope_type="private",
            scope_name="私聊",
            sender_label="主人",
            is_owner=True,
            current_text="明天去出差",
            recent_turns=[],
            recalled_memories=[],
            quoted_ref=None,
            quoted_raw_text="",
            image_status="none",
            available_stickers=[],
            allow_memory_write=True,
        )
        self.assertIn("action=\"archive\"", bundle.prompt_text)
        self.assertIn("expires_in_days", bundle.prompt_text)

        raw_arch = json.dumps(
            {
                "reply": ["好的，那条旧计划我先收起来啦"],
                "sticker": "",
                "memory_op": {"action": "archive", "target_id": 42, "content": "出差已结束"},
            },
            ensure_ascii=False,
        )
        _r, _b, _s, op_arch = parse_model_output_bubbles(raw_arch, valid_stickers=(), allow_memory=True)
        self.assertEqual(op_arch["action"], "archive")
        self.assertEqual(op_arch["target_id"], 42)
        self.assertEqual(op_arch["content"], "出差已结束")

        raw_add = json.dumps(
            {
                "reply": ["记住啦，明天早起加油"],
                "sticker": "",
                "memory_op": {
                    "action": "add",
                    "target_id": None,
                    "content": "主人明天早上要开产品评审会",
                    "tier": "sonnet",
                    "expires_in_days": 3,
                },
            },
            ensure_ascii=False,
        )
        _r2, _b2, _s2, op_add = parse_model_output_bubbles(raw_add, valid_stickers=(), allow_memory=True)
        self.assertEqual(op_add["action"], "add")
        self.assertEqual(op_add["expires_in_days"], 3)

    def test_store_expiry_sweep_history_restore_and_reconcile(self) -> None:
        with TemporaryDirectory() as tmp:
            store = LiteStore(Path(tmp) / "test.sqlite3")
            scope = "private:owner_u1"
            now_ts = time.time()

            # 1) 到期记忆自动软归档（严格保护 pinned 与 tier_locked）
            exp_id = store.add_memory(scope, "主人明天上午十点要去体检", tier="sonnet", expires_at=now_ts - 60)
            locked_exp_id = store.add_memory(
                scope, "主人本周要提交报销单", tier="opus", tier_locked=True, expires_at=now_ts - 60
            )
            pin_id = store.add_memory(scope, "主人生日是 10 月 1 日", tier="mythos", expires_at=now_ts - 60)
            self.assertIsNotNone(exp_id)
            self.assertIsNotNone(locked_exp_id)
            self.assertIsNotNone(pin_id)

            swept = store.sweep_expired_memories(scope, now=now_ts)
            self.assertEqual([item["id"] for item in swept], [exp_id])
            self.assertEqual(store.get_memory_by_id(scope, exp_id).status, "archived")
            self.assertEqual(store.get_memory_by_id(scope, locked_exp_id).status, "active")
            self.assertEqual(store.get_memory_by_id(scope, pin_id).status, "active")

            # 恢复被归档记忆并自动清除已过期的 TTL
            restored = store.restore_memory(scope, exp_id, clear_expiry=True)
            self.assertIsNotNone(restored)
            self.assertEqual(restored.status, "active")
            self.assertEqual(restored.expires_at, 0.0)

            # 2) Mem0 式事务更新 + 版本链追踪 + 一键撤销
            m1 = store.add_memory(scope, "主人喜欢喝生椰拿铁", subject="主人")
            m2 = store.add_memory(scope, "主人喝咖啡偏爱半糖少冰生椰拿铁", subject="主人")
            assert m1 is not None and m2 is not None
            upd = store.apply_memory_reconcile_update(
                scope,
                [m1, m2],
                "主人喜欢喝生椰拿铁，平时固定点半糖少冰",
                reason="合并相似饮品偏好",
                subject="主人",
            )
            self.assertIsNotNone(upd)
            merged_id, log_id = upd
            self.assertEqual(store.get_memory_by_id(scope, m1).status, "superseded")
            self.assertEqual(store.get_memory_by_id(scope, m2).status, "superseded")
            self.assertEqual(store.get_memory_by_id(scope, merged_id).status, "active")

            # 再做一次单条定向更新，形成 3 代版本链
            upd2 = store.apply_memory_reconcile_update(
                scope,
                [merged_id],
                "主人现在改喝无糖去冰生椰拿铁",
                reason="甜度偏好变更",
                subject="主人",
            )
            self.assertIsNotNone(upd2)
            latest_id, log_id2 = upd2
            chain = store.get_memory_history(scope, latest_id)
            self.assertEqual([m.id for m in chain], [latest_id, merged_id, m1])

            counts = store.count_inactive_memories(scope)
            self.assertGreaterEqual(counts["superseded"], 3)

            # 撤销最近一次更新（action='update'），merged_id 恢复活跃，latest_id 归档
            self.assertTrue(store.revert_consolidation_log(scope, log_id2))
            self.assertEqual(store.get_memory_by_id(scope, merged_id).status, "active")
            self.assertEqual(store.get_memory_by_id(scope, latest_id).status, "archived")
            self.assertTrue(store.revert_consolidation_log(scope, log_id))
            self.assertEqual(store.get_memory_by_id(scope, m1).status, "active")

            # 3) set_memory_pin 原地修改主语/触发词必须同步更新海马体图谱边
            pin_upd = store.set_memory_pin(scope, m1, subject="星海实验室", trigger_tags="手冲咖啡,深烘")
            self.assertIsNotNone(pin_upd)
            stats = store.get_memory_graph_stats(scope, top_entities=20)
            ent_names = {e["entity"] for e in stats["top_entities"]}
            self.assertIn("星海实验室", ent_names)
            self.assertIn("手冲咖啡", ent_names)

            # 4) 版本链真回退（supersede_active_id）同步归档当前新版，绝不留下新旧双活
            v2_id = store.update_memory(scope, m1, "主人改为偏爱浅烘手冲咖啡", source="manual")
            assert v2_id is not None
            rolled = store.restore_memory(scope, m1, supersede_active_id=v2_id)
            self.assertIsNotNone(rolled)
            self.assertEqual(store.get_memory_by_id(scope, m1).status, "active")
            self.assertEqual(store.get_memory_by_id(scope, v2_id).status, "archived")

            # 5) 记忆备份覆盖还原后必须自动重建海马体图谱边
            from dafeiyu_lite.memory_backup import export_memory_bundle, restore_memory_bundle

            bundle = export_memory_bundle(store, scope_key=scope)
            store2 = LiteStore(Path(tmp) / "restored.sqlite3")
            restore_memory_bundle(store2, bundle, mode="replace", target_scope=scope)
            stats2 = store2.get_memory_graph_stats(scope, top_entities=20)
            self.assertGreater(stats2["edges_count"], 0)
            self.assertIn("星海实验室", {e["entity"] for e in stats2["top_entities"]})


class MemoryReconcilerAndApiTests(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        cfg = AppConfig(
            runtime_dir=root / "runtime",
            db_path=root / "runtime" / "test.sqlite3",
            settings_path=root / "runtime" / "settings.json",
            api_secrets_path=root / "runtime" / "api_secrets.json",
            integrations_config_path=root / "runtime" / "integrations.json",
            integrations_secrets_path=root / "runtime" / "integration_secrets.json",
            owner_profile_path=root / "runtime" / "owner_profile.json",
            cognition_secrets_path=root / "runtime" / "cognition_secrets.json",
            life_state_path=root / "runtime" / "life_state.json",
            persona_backup_dir=root / "runtime" / "persona_backups",
            memory_backup_dir=root / "runtime" / "memory_backups",
            plugins_dir=root / "runtime" / "plugins",
            turn_media_dir=root / "runtime" / "turn_media",
            embedding_enabled=False,
        )
        self.hub = RuntimeHub(cfg, load_persisted=False)
        self.server = WebUIServer(self.hub)
        return self.server.app

    async def tearDownAsync(self) -> None:
        await self.hub.close()
        self._tmp.cleanup()
        await super().tearDownAsync()

    async def test_reconciler_and_webui_endpoints(self) -> None:
        scope = "private:test_owner"
        # 1) 新增两条高度相似记忆，再调用 /api/memories/similar 探测
        m_old = self.hub.store.add_memory(scope, "主人主力显卡是 RTX 4070 用来玩游戏和跑本地渲染", subject="主人")
        assert m_old is not None

        resp_sim = await self.client.post(
            "/api/memories/similar",
            json={"scope_key": scope, "content": "主人主力显卡换成 RX 9060 XT 用来玩游戏和本地渲染"},
        )
        self.assertEqual(resp_sim.status, 200)
        sim_data = await resp_sim.json()
        self.assertTrue(sim_data["ok"])
        self.assertTrue(any(it["id"] == m_old for it in sim_data["items"]))

        # 2) PATCH 更新原记忆并附带有效期，验证 /history 与 source=superseded
        resp_upd = await self.client.patch(
            f"/api/memories/{m_old}",
            json={
                "scope_key": scope,
                "content": "主人主力显卡换成 RX 9060 XT 用来玩游戏和本地渲染",
                "expires_in_days": 30,
            },
        )
        self.assertEqual(resp_upd.status, 200)
        upd_data = await resp_upd.json()
        self.assertTrue(upd_data["ok"])
        new_id = upd_data["id"]
        self.assertNotEqual(new_id, m_old)

        resp_hist = await self.client.get(f"/api/memories/{new_id}/history?scope={scope}")
        self.assertEqual(resp_hist.status, 200)
        hist_data = await resp_hist.json()
        self.assertEqual([it["id"] for it in hist_data["items"]], [new_id, m_old])
        self.assertGreater(hist_data["items"][0]["expires_at"], time.time())

        resp_sup = await self.client.get(f"/api/memories?scope={scope}&source=superseded")
        self.assertEqual(resp_sup.status, 200)
        sup_data = await resp_sup.json()
        self.assertEqual(sup_data["inactive_counts"]["superseded"], 1)
        self.assertEqual([it["id"] for it in sup_data["items"]], [m_old])

        # 3) 恢复旧记忆 + 模拟后台 Mem0 对账器合并两条相似记忆
        resp_rest = await self.client.post(f"/api/memories/{m_old}/restore", json={"scope_key": scope})
        self.assertEqual(resp_rest.status, 200)
        self.assertTrue((await resp_rest.json())["ok"])

        m_a = self.hub.store.add_memory(scope, "主人喜欢喝冰美式咖啡提神", subject="主人")
        m_b = self.hub.store.add_memory(scope, "主人每天下午喜欢喝冰美式咖啡提神加双份浓缩", subject="主人")
        m_exp = self.hub.store.add_memory(scope, "主人昨天要去医院复查", tier="sonnet", expires_at=time.time() - 120)
        assert m_a and m_b and m_exp

        # 模拟 LLM 对账返回 update 决策
        self.hub.backend.complete_text = AsyncMock(
            return_value=(
                json.dumps(
                    {
                        "decision": "update",
                        "merge_ids": [m_a],
                        "archive_ids": [],
                        "content": "主人每天下午喜欢喝双份浓缩冰美式咖啡提神",
                        "trigger_tags": "咖啡,冰美式",
                        "reason": "合并相似咖啡习惯",
                    },
                    ensure_ascii=False,
                ),
                "mock-low",
                12.0,
                {},
            )
        )
        rec = MemoryReconciler()
        rec_res = await rec.reconcile_new_memory(self.hub, scope, m_b)
        self.assertEqual(rec_res["decision"], "update")
        self.assertEqual(self.hub.store.get_memory_by_id(scope, m_a).status, "superseded")
        self.assertEqual(self.hub.store.get_memory_by_id(scope, m_b).status, "superseded")
        self.assertEqual(self.hub.store.get_memory_by_id(scope, rec_res["new_memory_id"]).status, "active")

        # 4) 调用 POST /api/memory/reconcile 验证过期自动归档 + 生命周期返回
        self.hub.backend.complete_text = AsyncMock(
            return_value=(json.dumps({"merges": [], "archives": []}), "mock-low", 8.0, {})
        )
        resp_reconcile = await self.client.post("/api/memory/reconcile", json={"scope_key": scope})
        self.assertEqual(resp_reconcile.status, 200)
        r_data = await resp_reconcile.json()
        self.assertTrue(r_data["ok"])
        self.assertEqual(r_data["expired_archived"], 1)
        self.assertEqual(self.hub.store.get_memory_by_id(scope, m_exp).status, "archived")
        self.assertIn("inactive_counts", r_data["lifecycle"])


if __name__ == "__main__":
    unittest.main()
