"""通用聊天派任务底座（WatchTaskHub）与 X 账号盯梢拓展（x_watcher）单元测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp import web

from dafeiyu_lite.integrations.base import IntegrationContext, IntegrationHost
from dafeiyu_lite.integrations.manager import IntegrationManager
from dafeiyu_lite.storage import LiteStore
from dafeiyu_lite.watch_tasks import WatchTaskHub


class WatchTasksAndXWatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_dir = Path(self._tmp.name)
        self.store = LiteStore(self.tmp_dir / "test.sqlite3")
        self.watch_hub = WatchTaskHub(self.store)
        self.repo_ext_dir = Path(__file__).resolve().parent.parent / "extensions"
        self.mgr = IntegrationManager(
            self.tmp_dir / "integrations.json",
            self.tmp_dir / "secrets.json",
            plugins_dir=self.tmp_dir / "plugins",
            extensions_local_dir=self.repo_ext_dir,
            catalog_url="",
            host=IntegrationHost(get_watch_hub=lambda: self.watch_hub),
        )
        # 本地 mock server 模拟 FxTwitter 与 X API v2
        self.x_state = {
            "tweets_by_user": {
                "1001": [
                    {"id": "500", "text": "Old baseline tweet before watching", "created_at": "2026-12-26T00:00:00Z"}
                ],
                "1002": [
                    {"id": "800", "text": "DeepMind baseline post", "created_at": "2026-12-26T00:00:00Z"}
                ],
            },
            "force_status": 200,
            "calls": [],
        }

        async def handle_fx(request: web.Request) -> web.Response:
            user = request.match_info["user"]
            tid = request.match_info["tid"]
            return web.json_response(
                {
                    "code": 200,
                    "tweet": {
                        "id": tid,
                        "text": f"Hello from {user}! Check https://t.co/abc123 breaking news.",
                        "created_at": "Sat Dec 26 12:00:00 +0000 2026",
                        "likes": 12500,
                        "retweets": 340,
                        "replies": 89,
                        "author": {"name": "OpenAI Official", "screen_name": user},
                        "quote": {
                            "text": "Quoted context here",
                            "author": {"screen_name": "sama"},
                        },
                        "media": {"photos": [{"url": "https://pbs.twimg.com/media/demo.jpg"}]},
                    },
                }
            )

        async def handle_x_user(request: web.Request) -> web.Response:
            self.x_state["calls"].append(("user", request.match_info["username"]))
            if self.x_state["force_status"] != 200:
                return web.json_response({"title": "err"}, status=self.x_state["force_status"])
            uname = request.match_info["username"].lower()
            mapping = {
                "openai": {"id": "1001", "username": "OpenAI", "name": "OpenAI"},
                "googledeepmind": {"id": "1002", "username": "GoogleDeepMind", "name": "Google DeepMind"},
                "x": {"id": "783214", "username": "X", "name": "X"},
            }
            if uname not in mapping:
                return web.json_response({"errors": [{"detail": "Not found"}]})
            return web.json_response({"data": mapping[uname]})

        async def handle_x_tweets(request: web.Request) -> web.Response:
            uid = request.match_info["uid"]
            since_id = request.query.get("since_id", "")
            exclude = request.query.get("exclude", "")
            self.x_state["calls"].append(("tweets", uid, since_id, exclude))
            if self.x_state["force_status"] != 200:
                return web.json_response({"title": "err"}, status=self.x_state["force_status"])
            all_rows = list(self.x_state["tweets_by_user"].get(uid, []))
            if since_id:
                rows = [r for r in all_rows if int(r["id"]) > int(since_id)]
            else:
                rows = all_rows
            return web.json_response({"data": rows, "meta": {"result_count": len(rows)}})

        app = web.Application()
        app.router.add_get("/fx/{user}/status/{tid}", handle_fx)
        app.router.add_get("/2/users/by/username/{username}", handle_x_user)
        app.router.add_get("/2/users/{uid}/tweets", handle_x_tweets)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()
        port = self._site._server.sockets[0].getsockname()[1]
        self.mock_base = f"http://127.0.0.1:{port}"

    async def asyncTearDown(self) -> None:
        await self._runner.cleanup()
        self._tmp.cleanup()

    async def _install_x_watcher(self, *, bearer_token: str = "test-bearer-token"):
        await self.mgr.install_catalog_plugin("x_watcher")
        entry = self.mgr.get_service_entry("x_watcher")
        self.assertIsNotNone(entry)
        svc, _cfg, _sec = entry
        svc._fxtwitter_base = f"{self.mock_base}/fx"
        svc._x_api_base = f"{self.mock_base}/2"
        svc._allow_local_urls = True
        if bearer_token:
            self.mgr.update_service("x_watcher", secret_updates={"bearer_token": bearer_token})
        return svc

    async def test_watch_hub_unread_prompt_and_smart_mention_mark(self) -> None:
        task = self.watch_hub.upsert_task(
            plugin_id="x_watcher",
            task_type="x_account",
            target_key="openai",
            target_label="@OpenAI",
            poll_interval_sec=600,
        )
        inserted = self.watch_hub.add_events(
            task_id=task["id"],
            plugin_id="x_watcher",
            events=[
                {
                    "event_uid": "x:901",
                    "author": "@OpenAI",
                    "summary": "发布全新轻量推理模型 https://x.com/openai/status/901",
                    "source_url": "https://x.com/openai/status/901",
                },
                {
                    "event_uid": "x:901",  # 重复去重
                    "author": "@OpenAI",
                    "summary": "重复条不应重复入库",
                },
            ],
        )
        self.assertEqual(len(inserted), 1)
        self.assertEqual(self.watch_hub.count_unread(), 1)

        block, events = self.watch_hub.build_unread_prompt_block()
        self.assertIn("@OpenAI", block)
        self.assertNotIn("https://x.com", block)  # 防 QQ 外链拦截
        self.assertEqual(len(events), 1)

        # 回复未提及时保持未读（例如主人正在倾诉情绪，大肥鱼选择先不打岔）
        marked_none = self.watch_hub.mark_mentioned_in_reply("抱抱主人，今天辛苦啦，早点休息。", events)
        self.assertEqual(marked_none, [])
        self.assertEqual(self.watch_hub.count_unread(), 1)

        # 下一轮顺带提一嘴后自动标记已汇报
        marked = self.watch_hub.mark_mentioned_in_reply(
            "晚饭吃番茄牛腩不错呀！对了，顺便提一嘴，OpenAI 刚刚发了条新模型动态。",
            events,
        )
        self.assertEqual(marked, [inserted[0]["id"]])
        self.assertEqual(self.watch_hub.count_unread(), 0)

    async def test_x_watcher_install_zero_key_fxtwitter_enrich_and_owner_gate(self) -> None:
        await self._install_x_watcher(bearer_token="")
        owner_ctx = IntegrationContext(scope_type="private", scope_key="private:owner", is_owner=True)
        guest_ctx = IntegrationContext(scope_type="group", scope_key="group:1", is_owner=False)

        # 免 Key 预解析 X 链接
        ctx_text, _guide, trace = await self.mgr.build_prompt_context_with_trace(
            owner_ctx, "看看这条推文 https://x.com/OpenAI/status/1234567890"
        )
        self.assertIn("OpenAI Official", ctx_text)
        self.assertIn("breaking news", ctx_text)
        self.assertIn("Quoted context here", ctx_text)
        self.assertNotIn("https://t.co/", ctx_text)
        self.assertTrue(any(t["kind"] == "enriched" and t["service"] == "x_watcher" for t in trace))

        # 群友无权派发盯梢任务
        res = await self.mgr.execute_op(
            {"service": "x_watcher", "action": "watch_account", "params": {"handle": "OpenAI"}},
            guest_ctx,
        )
        self.assertIsNotNone(res)
        self.assertFalse(res.ok)
        self.assertEqual(res.error, "owner_only")

    async def test_x_watcher_chat_dispatch_incremental_poll_topic_filter_and_402_pause(self) -> None:
        svc = await self._install_x_watcher(bearer_token="valid-token")
        owner_ctx = IntegrationContext(scope_type="private", scope_key="private:owner", is_owner=True)

        # 1) 聊天直接派任务盯梢 @OpenAI（带关键词过滤）
        res = await self.mgr.execute_op(
            {
                "service": "x_watcher",
                "action": "watch_account",
                "params": {"handle": "@OpenAI", "topic_filter": "release|模型"},
            },
            owner_ctx,
        )
        self.assertTrue(res.ok, res.summary)
        self.assertIn("@OpenAI", res.summary)
        # 锚定历史基线推文 500，不应把历史推文算作未读新动态
        self.assertEqual(self.watch_hub.count_unread(), 0)
        task = self.watch_hub.get_task_by_target("x_watcher", "x_account", "openai")
        self.assertIsNotNone(task)
        self.assertEqual(task["cursor"]["user_id"], "1001")
        self.assertEqual(task["cursor"]["since_id"], "500")

        # 2) 空增量巡检（无新帖返回 0 条）
        r0 = await self.watch_hub.poll_due_tasks(self.mgr, force_plugin="x_watcher")
        self.assertEqual(r0["checked"], 1)
        self.assertEqual(r0["new_events"], 0)
        self.assertEqual(self.watch_hub.count_unread(), 0)

        # 3) 模拟账号发了 2 条新推文：1 条不匹配关键词，1 条匹配关键词
        self.x_state["tweets_by_user"]["1001"] = [
            {
                "id": "502",
                "text": "Big new model release today! https://t.co/xyz",
                "created_at": "2026-12-26T15:00:00Z",
            },
            {
                "id": "501",
                "text": "Happy weekend everyone!",
                "created_at": "2026-12-26T14:00:00Z",
            },
            *self.x_state["tweets_by_user"]["1001"],
        ]
        r1 = await self.watch_hub.poll_due_tasks(self.mgr, force_plugin="x_watcher")
        self.assertEqual(r1["new_events"], 1)
        self.assertEqual(self.watch_hub.count_unread(), 1)
        updated_task = self.watch_hub.get_task(task["id"])
        self.assertEqual(updated_task["cursor"]["since_id"], "502")

        # 4) 主人主动问起最近动态 -> 完整返回并标为 chat_query
        recent_res = await self.mgr.execute_op(
            {"service": "x_watcher", "action": "recent_watch_updates", "params": {"handle": "OpenAI"}},
            owner_ctx,
        )
        self.assertTrue(recent_res.ok)
        self.assertIn("Big new model release today!", recent_res.summary)
        self.assertEqual(self.watch_hub.count_unread(), 0)

        # 5) HTTP 402 余额耗尽时自动暂停任务防止死循环
        self.x_state["force_status"] = 402
        r2 = await self.watch_hub.poll_due_tasks(self.mgr, force_task_id=task["id"])
        self.assertTrue(r2["errors"])
        paused_task = self.watch_hub.get_task(task["id"])
        self.assertEqual(paused_task["status"], "paused")
        self.assertIn("402", paused_task["last_error"])

        # 6) 取消盯梢清理任务
        rm_res = await self.mgr.execute_op(
            {"service": "x_watcher", "action": "unwatch_account", "params": {"handle": "@OpenAI"}},
            owner_ctx,
        )
        self.assertTrue(rm_res.ok)
        self.assertEqual(self.watch_hub.list_tasks(plugin_id="x_watcher"), [])

    async def test_webui_watch_tasks_api_endpoints(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from dafeiyu_lite.config import AppConfig
        from dafeiyu_lite.runtime_hub import RuntimeHub
        from dafeiyu_lite.webui import WebUIServer

        tmp2 = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        try:
            cfg = AppConfig(runtime_dir=Path(tmp2.name) / "rt")
            hub = RuntimeHub(cfg, load_persisted=False)
            server = WebUIServer(hub)
            app = server._build_app()
            async with TestClient(TestServer(app)) as client:
                task = hub.watch_hub.upsert_task(
                    plugin_id="x_watcher",
                    task_type="x_account",
                    target_key="openai",
                    target_label="@OpenAI",
                )
                hub.watch_hub.add_events(
                    task_id=task["id"],
                    plugin_id="x_watcher",
                    events=[{"event_uid": "x:777", "author": "@OpenAI", "summary": "Test launch"}],
                )
                r_list = await client.get("/api/watch-tasks")
                self.assertEqual(r_list.status, 200)
                data = await r_list.json()
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["tasks"]), 1)
                self.assertEqual(data["unread_count"], 1)

                r_tog = await client.post(f"/api/watch-tasks/{task['id']}/toggle")
                self.assertEqual(r_tog.status, 200)
                self.assertEqual((await r_tog.json())["task"]["status"], "paused")

                r_read = await client.post("/api/watch-tasks/events/mark-read", json={})
                self.assertEqual(r_read.status, 200)
                d_read = await r_read.json()
                self.assertEqual(d_read["marked"], 1)
                self.assertEqual(d_read["unread_count"], 0)

                r_del = await client.delete(f"/api/watch-tasks/{task['id']}")
                self.assertEqual(r_del.status, 200)
                self.assertEqual(len((await r_del.json())["tasks"]), 0)
        finally:
            tmp2.cleanup()


if __name__ == "__main__":
    unittest.main()
