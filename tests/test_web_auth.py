"""dafeiyu-lite 公网登录鉴权与静态白名单单元测试。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from dafeiyu_lite import __version__  # noqa: E402
from dafeiyu_lite.web_auth import COOKIE, ConsoleAuth, password_digest  # noqa: E402


TEST_PASSWORD = "correct-horse-battery-staple"


def _build_test_app(auth: ConsoleAuth) -> web.Application:
    app = web.Application(middlewares=[auth.middleware()])

    async def ok_index(_request: web.Request) -> web.Response:
        return web.Response(text="console-index-ok")

    async def ok_asset(_request: web.Request) -> web.Response:
        return web.Response(text="console-asset-ok")

    async def ok_status(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    app.router.add_get("/", ok_index)
    app.router.add_get("/assets/app.js", ok_asset)
    app.router.add_get("/api/status", ok_status)
    return app


class WebAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        cred_dir = Path(self.tmpdir.name)
        salt = bytes.fromhex("00112233445566778899aabbccddeeff")
        digest = password_digest(TEST_PASSWORD, salt)
        session_key = bytes.fromhex("ffeeddccbbaa99887766554433221100" * 2)
        (cred_dir / "dafeiyu-web-auth").write_text(
            json.dumps(
                {
                    "salt": salt.hex(),
                    "digest": digest.hex(),
                    "session_key": session_key.hex(),
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(cred_dir)}):
            self.auth = ConsoleAuth()
        self.client = await self.enterAsyncContext(TestClient(TestServer(_build_test_app(self.auth))))

    async def asyncTearDown(self) -> None:
        self.tmpdir.cleanup()

    @staticmethod
    def _pub_headers(ip: str = "203.0.113.10", *, json_mode: bool = False) -> dict[str, str]:
        headers = {
            "X-Dafeiyu-Public": "1",
            "X-Dafeiyu-Client-IP": ip,
        }
        if json_mode:
            headers["Accept"] = "application/json"
        return headers

    async def test_login_page_and_whitelist_assets(self) -> None:
        resp = await self.client.get("/_login", headers=self._pub_headers())
        self.assertEqual(resp.status, 200)
        body = await resp.text()
        # 恢复旧版海滩动态登录页（/_cover/ 视频 + 时段场景）
        self.assertIn('action="/_login"', body)
        self.assertIn('src="/_cover/login_', body)
        self.assertIn("bg-video", body)
        self.assertNotIn("__COVER_TAG__", body)
        self.assertNotIn("__SCENE_LABEL__", body)
        self.assertNotIn("__FEEDBACK__", body)
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", body, re.IGNORECASE))

        expected_assets = {
            "login.css": "text/css",
            "login.js": "application/javascript",
            "login_bg_courtyard.webp": "image/webp",
            "mascot_front.png": "image/png",
            "mascot_back.png": "image/png",
            "mascot_side.png": "image/png",
            "sprite_run.webp": "image/webp",
            "sprite_idle.webp": "image/webp",
            "sprite_float.webp": "image/webp",
            "portal_whoosh.mp3": "audio/mpeg",
            "changelog.json": "application/json",
        }
        etags: dict[str, str] = {}
        for name, mime_prefix in expected_assets.items():
            r_get = await self.client.get(f"/_login/assets/{name}", headers=self._pub_headers())
            self.assertEqual(r_get.status, 200, msg=name)
            self.assertTrue(r_get.headers.get("Content-Type", "").startswith(mime_prefix), msg=name)
            etag = r_get.headers.get("ETag", "")
            self.assertTrue(etag.startswith('W/"'), msg=f"ETag missing on {name}: {etag}")
            etags[name] = etag
            raw = await r_get.read()
            self.assertGreater(len(raw), 0, msg=name)

            r_head = await self.client.head(f"/_login/assets/{name}", headers=self._pub_headers())
            self.assertEqual(r_head.status, 200, msg=f"HEAD {name}")
            self.assertTrue(r_head.headers.get("Content-Type", "").startswith(mime_prefix), msg=f"HEAD {name}")
            self.assertEqual(r_head.headers.get("ETag"), etag, msg=f"HEAD ETag mismatch on {name}")

        r_ver = await self.client.get(f"/_login/assets/sprite_run.webp?v={__version__}", headers=self._pub_headers())
        self.assertEqual(r_ver.status, 200)
        self.assertTrue(r_ver.headers.get("Content-Type", "").startswith("image/webp"))

        bg_etag = etags["login_bg_courtyard.webp"]
        r_304 = await self.client.get(
            f"/_login/assets/login_bg_courtyard.webp?v={__version__}",
            headers={**self._pub_headers(), "If-None-Match": bg_etag},
        )
        self.assertEqual(r_304.status, 304)
        self.assertEqual(r_304.headers.get("ETag"), bg_etag)
        self.assertEqual(await r_304.read(), b"")

        r_200 = await self.client.get(
            f"/_login/assets/login_bg_courtyard.webp?v={__version__}",
            headers={**self._pub_headers(), "If-None-Match": 'W/"mismatch-etag"'},
        )
        self.assertEqual(r_200.status, 200)
        self.assertGreater(len(await r_200.read()), 0)

        mp3_etag = etags["portal_whoosh.mp3"]
        r_mp3_304 = await self.client.get(
            f"/_login/assets/portal_whoosh.mp3?v={__version__}",
            headers={**self._pub_headers(), "If-None-Match": mp3_etag},
        )
        self.assertEqual(r_mp3_304.status, 304)
        self.assertEqual(r_mp3_304.headers.get("ETag"), mp3_etag)
        self.assertEqual(await r_mp3_304.read(), b"")

    async def test_unauthenticated_access_and_path_traversal_blocked(self) -> None:
        for bad_path in (
            "/_login/assets/app.js",
            "/_login/assets/styles.css",
            "/_login/assets/%2e%2e/config.py",
            "/_login/assets/%2e%2e%2fweb_auth.py",
        ):
            r = await self.client.get(URL(bad_path, encoded=True), headers=self._pub_headers())
            self.assertEqual(r.status, 404, msg=bad_path)

        # yarl.URL 会按 RFC 3986 归一化 dot-segment；使用原始 TCP 请求验证服务端未归一化路径同样拒绝并返回 404
        reader, writer = await asyncio.open_connection(self.client.server.host, self.client.server.port)
        try:
            raw_req = (
                "GET /_login/assets/../web_auth.py HTTP/1.1\r\n"
                f"Host: {self.client.server.host}:{self.client.server.port}\r\n"
                "X-Dafeiyu-Public: 1\r\n"
                "X-Dafeiyu-Client-IP: 203.0.113.10\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(raw_req)
            await writer.drain()
            status_line = (await reader.readline()).decode("ascii", errors="replace")
            self.assertIn(" 404 ", status_line, msg=status_line)
        finally:
            writer.close()
            await writer.wait_closed()

        r_post = await self.client.post("/_login/assets/login.js", headers=self._pub_headers())
        self.assertEqual(r_post.status, 405)

        r_del = await self.client.delete("/_login/assets/login.css", headers=self._pub_headers())
        self.assertEqual(r_del.status, 405)

        r_root = await self.client.get("/", headers=self._pub_headers(), allow_redirects=False)
        self.assertEqual(r_root.status, 303)
        self.assertEqual(r_root.headers.get("Location"), "/_login")

        for protected_path in ("/assets/app.js", "/api/status"):
            r_prot = await self.client.get(protected_path, headers=self._pub_headers())
            self.assertEqual(r_prot.status, 401, msg=protected_path)

    async def test_json_login_validation_rate_limit_and_cookie(self) -> None:
        # 1) 空密码 -> 400 JSON
        r_empty = await self.client.post(
            "/_login",
            headers=self._pub_headers("198.51.100.1", json_mode=True),
            data={"password": ""},
        )
        self.assertEqual(r_empty.status, 400)
        d_empty = await r_empty.json()
        self.assertFalse(d_empty["ok"])
        self.assertTrue(d_empty["error"])

        # 2) 同 IP 连续 5 次错误 -> 401，第 6 次 -> 429 + Retry-After
        for attempt in range(5):
            r_bad = await self.client.post(
                "/_login",
                headers=self._pub_headers("198.51.100.2", json_mode=True),
                data={"password": "wrong-password"},
            )
            self.assertEqual(r_bad.status, 401, msg=f"attempt {attempt}")
            d_bad = await r_bad.json()
            self.assertFalse(d_bad["ok"])

        r_limit = await self.client.post(
            "/_login",
            headers=self._pub_headers("198.51.100.2", json_mode=True),
            data={"password": TEST_PASSWORD},
        )
        self.assertEqual(r_limit.status, 429)
        self.assertEqual(r_limit.headers.get("Retry-After"), "300")
        d_limit = await r_limit.json()
        self.assertFalse(d_limit["ok"])

        # 3) 换一个正常 IP 使用正确密码 -> 200 JSON 并下发严格 Cookie
        r_ok = await self.client.post(
            "/_login",
            headers=self._pub_headers("198.51.100.3", json_mode=True),
            data={"password": TEST_PASSWORD},
        )
        self.assertEqual(r_ok.status, 200)
        d_ok = await r_ok.json()
        self.assertEqual(d_ok, {"ok": True, "redirect": "/", "route": "water"})

        set_cookie_hdr = r_ok.headers.get("Set-Cookie", "")
        self.assertIn(f"{COOKIE}=", set_cookie_hdr)
        self.assertIn("HttpOnly", set_cookie_hdr)
        self.assertIn("Secure", set_cookie_hdr)
        self.assertIn("SameSite=Strict", set_cookie_hdr)
        self.assertIn("Path=/", set_cookie_hdr)

        cookie_val = r_ok.cookies[COOKIE].value
        r_index = await self.client.get(
            "/",
            headers=self._pub_headers("198.51.100.3"),
            cookies={COOKIE: cookie_val},
        )
        self.assertEqual(r_index.status, 200)
        self.assertEqual(await r_index.text(), "console-index-ok")

        r_relogin = await self.client.get(
            "/_login",
            headers=self._pub_headers("198.51.100.3", json_mode=True),
            cookies={COOKIE: cookie_val},
        )
        self.assertEqual(r_relogin.status, 200)
        self.assertEqual(await r_relogin.json(), {"ok": True, "redirect": "/"})

    async def test_native_form_fallback_mode(self) -> None:
        r_bad = await self.client.post(
            "/_login",
            headers=self._pub_headers("198.51.100.4", json_mode=False),
            data={"password": "bad"},
        )
        self.assertEqual(r_bad.status, 401)
        html_bad = await r_bad.text()
        self.assertIn("密码错误。", html_bad)

        r_ok = await self.client.post(
            "/_login",
            headers=self._pub_headers("198.51.100.4", json_mode=False),
            data={"password": TEST_PASSWORD},
            allow_redirects=False,
        )
        self.assertEqual(r_ok.status, 303)
        self.assertEqual(r_ok.headers.get("Location"), "/")
        self.assertIn(COOKIE, r_ok.cookies)

    async def test_login_route_whitelist(self) -> None:
        cases = [
            ("198.51.100.10", "milk", "milk", "/"),
            ("198.51.100.11", "https://evil.example", "water", "/"),
            ("198.51.100.12", "../x", "water", "/"),
        ]
        for ip_addr, sent_route, expected_route, expected_redirect in cases:
            self.client.session.cookie_jar.clear()
            resp = await self.client.post(
                "/_login",
                headers=self._pub_headers(ip_addr, json_mode=True),
                data={"password": TEST_PASSWORD, "route": sent_route},
            )
            self.assertEqual(resp.status, 200, msg=sent_route)
            payload = await resp.json()
            self.assertEqual(
                payload,
                {"ok": True, "redirect": expected_redirect, "route": expected_route},
                msg=sent_route,
            )


if __name__ == "__main__":
    unittest.main()
