"""智能动态模型调度（fixed / dual / auto）、动态思考强度、热窗复用与低额度省电单元测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from dafeiyu_lite.backends import ReplyRequest
from dafeiyu_lite.backends.agy_acp import AgyAcpBackend, _RpcTimeoutError, _SessionMeta
from dafeiyu_lite.config import AppConfig
from dafeiyu_lite.dynamic_router import (
    decide_dynamic_model,
    resolve_effort_variant,
    same_model_family,
    split_model_effort,
    step_down_effort_to_low,
)
from dafeiyu_lite.guardrails import QuotaPool, QuotaSnapshot
from dafeiyu_lite.runtime_hub import RuntimeHub
from dafeiyu_lite.webui import WebUIServer


_SAMPLE_CATALOG = {
    "gemini-4-neon-low": "Gemini Neon (Low)",
    "gemini-4-neon-medium": "Gemini Neon (Medium)",
    "gemini-4-neon-high": "Gemini Neon (High)",
    "gemini-4-carbon-low": "Gemini Carbon (Low)",
    "gemini-4-carbon-medium": "Gemini Carbon (Medium)",
    "gemini-helium-low": "Gemini Helium (Low)",
    "gemini-helium-medium": "Gemini Helium (Medium)",
    "gemini-helium-high": "Gemini Helium (High)",
    "gemini-helium-xhigh": "Gemini Helium (XHigh)",
    "claude-sonnet-5-5-low": "Claude Sonnet 5.5 (Low)",
    "claude-sonnet-5-5-medium": "Claude Sonnet 5.5 (Medium)",
    "claude-sonnet-5-5-high": "Claude Sonnet 5.5 (High)",
    "claude-opus-5-5-low": "Claude Opus 5.5 (Low)",
    "claude-opus-5-5-medium": "Claude Opus 5.5 (Medium)",
    "claude-opus-5-5-high": "Claude Opus 5.5 (High)",
}


def _quota(gem_5h: float, gem_wk: float, claude_5h: float, claude_wk: float) -> QuotaSnapshot:
    return QuotaSnapshot(
        five_hour_remaining_pct=gem_5h,
        weekly_remaining_pct=gem_wk,
        raw_summary="test",
        checked_at=1000.0,
        pools=(
            QuotaPool("gemini", "Gemini 模型池", gem_5h, gem_wk),
            QuotaPool("claude", "Claude & GPT 模型池", claude_5h, claude_wk),
        ),
        active_pool="gemini",
    )


class DynamicRouterTests(unittest.TestCase):
    def test_effort_resolution_and_family_matching(self) -> None:
        self.assertEqual(split_model_effort("gemini-helium-medium"), ("gemini-helium", "medium"))
        self.assertTrue(same_model_family("gemini-helium-low", "gemini-helium-high"))
        self.assertFalse(same_model_family("gemini-helium-low", "claude-opus-5-5-low"))
        self.assertEqual(resolve_effort_variant("gemini-helium-medium", "high", _SAMPLE_CATALOG), "gemini-helium-high")
        # Carbon 目录没有 xhigh 时自动就近回退到 medium
        self.assertEqual(resolve_effort_variant("gemini-4-carbon-low", "xhigh", _SAMPLE_CATALOG), "gemini-4-carbon-medium")
        self.assertEqual(step_down_effort_to_low("claude-opus-5-5-high", _SAMPLE_CATALOG), "claude-opus-5-5-low")

    def test_dual_and_auto_modes_with_decision2_and_heuristic(self) -> None:
        q_ok = _quota(80.0, 80.0, 100.0, 100.0)

        # 1) fixed 模式关闭省电：完全保持原主模型
        p_fixed = decide_dynamic_model(
            mode="fixed",
            base_model="gemini-helium-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="帮我写一个分布式一致性架构",
            d2_used=True,
            d2_complexity="deep",
            d2_confidence=0.95,
        )
        self.assertFalse(p_fixed.used)
        self.assertEqual(p_fixed.selected_model, "gemini-helium-medium")

        # 2) dual 模式：日常闲聊用主模型 Low；深度任务高置信度升舱至 Opus High；低置信度不误升舱
        p_casual = decide_dynamic_model(
            mode="dual",
            base_model="gemini-helium-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="吃了吗",
            d2_used=True,
            d2_complexity="casual",
            d2_confidence=0.92,
            deep_model="claude-opus-5-5-medium",
        )
        self.assertEqual(p_casual.selected_model, "gemini-helium-low")
        self.assertEqual(p_casual.task_level, "casual")

        p_deep = decide_dynamic_model(
            mode="dual",
            base_model="gemini-helium-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="帮我排查这个 Python asyncio 死锁并重构架构",
            d2_used=True,
            d2_complexity="deep",
            d2_confidence=0.88,
            deep_model="claude-opus-5-5-medium",
            deep_threshold=0.68,
        )
        self.assertEqual(p_deep.selected_model, "claude-opus-5-5-high")
        self.assertEqual(p_deep.task_level, "deep")

        p_deep_low_conf = decide_dynamic_model(
            mode="dual",
            base_model="gemini-helium-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="这个好像有点复杂",
            d2_used=True,
            d2_complexity="deep",
            d2_confidence=0.52,
            deep_model="claude-opus-5-5-medium",
            deep_threshold=0.68,
        )
        self.assertEqual(p_deep_low_conf.task_level, "standard")
        self.assertEqual(p_deep_low_conf.selected_model, "gemini-helium-medium")

        # 3) 附图或联网查证保底 standard（不压成 casual Low）
        p_img = decide_dynamic_model(
            mode="dual",
            base_model="gemini-helium-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="看这张图",
            has_images=True,
            d2_used=True,
            d2_complexity="casual",
            d2_confidence=0.85,
            boost_on_media_search=True,
        )
        self.assertEqual(p_img.task_level, "standard")
        self.assertEqual(p_img.selected_model, "gemini-helium-medium")

        # 4) auto 全权模式：无指定 deep_model 时自动选轻量 Neon Low 聊日常、旗舰 Helium High 干重活
        p_auto_c = decide_dynamic_model(
            mode="auto",
            base_model="gemini-4-carbon-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="哈哈笑死",
            d2_used=True,
            d2_complexity="casual",
            d2_confidence=0.90,
        )
        self.assertEqual(p_auto_c.selected_model, "gemini-4-neon-low")

        p_auto_d = decide_dynamic_model(
            mode="auto",
            base_model="gemini-4-carbon-medium",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_ok,
            user_text="写一个高性能 SQLite 索引方案",
            d2_used=False,  # 测试无 Decision 2 时的启发式兜底
        )
        self.assertEqual(p_auto_d.source, "heuristic")
        self.assertEqual(p_auto_d.task_level, "deep")
        self.assertEqual(p_auto_d.selected_model, "gemini-helium-high")

    def test_quota_saver_two_stages(self) -> None:
        q_tight = _quota(12.0, 40.0, 95.0, 100.0)

        # 仅压低思考档（cross_pool=False）：保持 Gemini Helium 家族但压到 Low
        p_step = decide_dynamic_model(
            mode="fixed",
            base_model="gemini-helium-high",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_tight,
            user_text="帮我分析一下",
            quota_saver_enabled=True,
            quota_saver_threshold_pct=20,
            quota_saver_cross_pool=False,
        )
        self.assertTrue(p_step.quota_saver_triggered)
        self.assertEqual(p_step.selected_model, "gemini-helium-low")

        # 允许切用户指定省电模型（如 Neon Low）
        p_saver = decide_dynamic_model(
            mode="dual",
            base_model="gemini-helium-high",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_tight,
            user_text="随便聊聊",
            d2_used=True,
            d2_complexity="standard",
            d2_confidence=0.80,
            quota_saver_enabled=True,
            quota_saver_threshold_pct=20,
            quota_saver_cross_pool=True,
            quota_saver_model="gemini-4-neon-medium",
        )
        self.assertTrue(p_saver.quota_saver_triggered)
        self.assertEqual(p_saver.selected_model, "gemini-4-neon-low")

        # 未指定省电模型且开启借道富余池 -> 自动从 Gemini(12%) 借道 Claude(95%) Low
        p_borrow = decide_dynamic_model(
            mode="fixed",
            base_model="gemini-helium-high",
            catalog=_SAMPLE_CATALOG,
            quota_snap=q_tight,
            user_text="你好",
            quota_saver_enabled=True,
            quota_saver_threshold_pct=20,
            quota_saver_cross_pool=True,
            quota_saver_model="",
            fallback_models=("claude-sonnet-5-5-medium",),
        )
        self.assertTrue(p_borrow.quota_saver_triggered)
        self.assertEqual(p_borrow.selected_model, "claude-sonnet-5-5-low")
        self.assertIn("借道claude池", p_borrow.quota_saver_detail)

    def test_missing_catalog_and_real_cross_pool_selection(self) -> None:
        self.assertEqual(resolve_effort_variant("custom-high", "low", {}), "custom-high")
        catalog = {"gemini-5-something-high": "Default", "gemini-5-something-low": "Lite",
                   "gemini-5-neon-low": "Neon", "gpt-invalid-low": "Orchestrator"}
        base = dict(mode="fixed", base_model="gemini-5-something-high", user_text="日常",
                    quota_snap=_quota(100, 18, 95, 93), quota_saver_enabled=True,
                    quota_saver_cross_pool=True, catalog=catalog)
        direct = decide_dynamic_model(**base)
        self.assertEqual(direct.selected_model, "gemini-5-something-low")
        self.assertNotIn("借道", direct.quota_saver_detail)
        catalog["gpt-other-low"] = "Other"
        borrowed = decide_dynamic_model(**base)
        self.assertEqual(borrowed.selected_model, "gpt-other-low")
        both_tight = decide_dynamic_model(**(base | {"quota_snap": _quota(100, 15, 19, 90)}))
        self.assertEqual(both_tight.selected_model, "gemini-5-something-low")
        auto = decide_dynamic_model(**(base | {"mode": "auto", "quota_saver_enabled": False}))
        self.assertEqual(auto.selected_model, "gemini-5-neon-low")

    def test_effort_change_failure_retries_with_full_context(self) -> None:
        async def run(error):
            with tempfile.TemporaryDirectory() as tmp:
                backend = AgyAcpBackend(AppConfig(runtime_dir=Path(tmp)))
                backend._proc = SimpleNamespace(returncode=None)
                backend._sessions["private:test"] = "old"
                backend._session_models["private:test"] = "gemini-helium-low"
                backend._session_meta["private:test"] = _SessionMeta(
                    session_id="old", model_id="gemini-helium-low", turns_in_window=1)
                backend._ensure_started = AsyncMock()
                backend._terminate_proc = AsyncMock()
                backend._open_session = AsyncMock(return_value="new")
                calls = []

                async def rpc(method, params, **kwargs):
                    calls.append(method)
                    if method == "session/set_model":
                        raise error
                    self.assertEqual(params["prompt"][0]["text"], "完整上下文")
                    self.assertEqual(kwargs["expected_session_id"], "new")
                    return {}, '{"reply":["ok"],"sticker":"","memory_op":{"action":"none"}}'

                backend._rpc_call = rpc
                result = await backend.generate(ReplyRequest(
                    scope_key="private:test", prompt_text="只发送增量", schema={},
                    model_override="gemini-helium-high", full_prompt_fallback="完整上下文"))
                self.assertEqual(result.reply, "ok")
                self.assertEqual(calls, ["session/set_model", "session/prompt"])
                self.assertEqual(backend._terminate_proc.await_count, int(isinstance(error, TimeoutError)))

        asyncio.run(run(_RpcTimeoutError("session/set_model", 12.0)))
        asyncio.run(run(RuntimeError("session unavailable")))

    def test_warm_session_reuses_same_family_effort_and_resets_cross_family(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(runtime_dir=Path(tmp))
            be = AgyAcpBackend(cfg)

            class _AliveProc:
                returncode = None

            be._proc = _AliveProc()  # type: ignore[assignment]
            be._sessions["private:u1"] = "sid-1"
            be._session_models["private:u1"] = "gemini-helium-low"
            be._session_tokens["private:u1"] = 1200
            be._session_meta["private:u1"] = _SessionMeta(
                session_id="sid-1",
                model_id="gemini-helium-low",
                persona_hash="abc123",
                turns_in_window=3,
                tokens=1200,
            )

            # 同家族思考档位切换 Low -> High 复用热窗
            self.assertTrue(
                be.has_warm_session(
                    "private:u1",
                    target_model="gemini-helium-high",
                    persona_hash="abc123",
                    max_age_sec=3600,
                    max_tokens=30000,
                    max_turns=25,
                )
            )
            # 跨家族切换 Gemini -> Claude Opus 回退全量首轮 Prompt
            self.assertFalse(
                be.has_warm_session(
                    "private:u1",
                    target_model="claude-opus-5-5-high",
                    persona_hash="abc123",
                    max_age_sec=3600,
                    max_tokens=30000,
                    max_turns=25,
                )
            )

    def test_webui_routing_dynamic_config_persistence(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                rt = Path(tmp) / "rt"
                cfg = AppConfig(
                    runtime_dir=rt,
                    db_path=rt / "dyn.sqlite3",
                    settings_path=rt / "settings.json",
                )
                hub = RuntimeHub(cfg, load_persisted=False)
                hub.agy_model_catalog = dict(_SAMPLE_CATALOG)
                ui = WebUIServer(hub)
                async with TestClient(TestServer(ui.app)) as client:
                    r = await client.post(
                        "/api/routing",
                        json={
                            "dynamic": {
                                "mode": "dual",
                                "effort_enabled": True,
                                "deep_model": "claude-opus-5-5-medium",
                                "deep_threshold": 0.72,
                                "casual_effort": "low",
                                "standard_effort": "medium",
                                "deep_effort": "high",
                                "boost_on_media_search": True,
                                "quota_saver_enabled": True,
                                "quota_saver_threshold_pct": 25,
                                "quota_saver_cross_pool": True,
                                "quota_saver_model": "gemini-4-neon-low",
                            }
                        },
                    )
                    self.assertEqual(r.status, 200)
                    d = await r.json()
                    dyn = d["routing"]["dynamic"]
                    self.assertEqual(dyn["mode"], "dual")
                    self.assertEqual(dyn["deep_model"], "claude-opus-5-5-medium")
                    self.assertEqual(dyn["quota_saver_threshold_pct"], 25)
                    self.assertEqual(dyn["quota_saver_model"], "gemini-4-neon-low")

                # 校验已持久化写入 settings.json，重启可完整恢复
                cfg2 = AppConfig(runtime_dir=rt, db_path=rt / "dyn.sqlite3", settings_path=rt / "settings.json")
                cfg2.load_persisted_settings()
                self.assertEqual(cfg2.dynamic_routing_mode, "dual")
                self.assertEqual(cfg2.dynamic_deep_model, "claude-opus-5-5-medium")
                self.assertTrue(cfg2.quota_saver_enabled)
                self.assertEqual(cfg2.quota_saver_threshold_pct, 25)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
