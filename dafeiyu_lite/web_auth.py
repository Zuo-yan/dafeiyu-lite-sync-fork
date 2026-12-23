"""Password and session handling for the HTTPS console."""

import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import os
import time
from collections import deque
from pathlib import Path

from aiohttp import web

from . import legacy_login as _legacy

from . import __version__


LOGIN = "/_login"
LOGIN_ASSETS_PREFIX = "/_login/assets/"
ASSETS_DIR = Path(__file__).resolve().parent / "web_assets"
LOGIN_ASSET_FILES: dict[str, tuple[str, str, str]] = {
    "login.css": ("login.css", "text/css; charset=utf-8", "no-cache"),
    "login.js": ("login.js", "application/javascript; charset=utf-8", "no-cache"),
    "login_bg_courtyard.webp": ("login_bg_courtyard.webp", "image/webp", "public, max-age=86400"),
    "mascot_front.png": ("mascot_front.png", "image/png", "public, max-age=86400"),
    "mascot_back.png": ("mascot_back.png", "image/png", "public, max-age=86400"),
    "mascot_side.png": ("mascot_side.png", "image/png", "public, max-age=86400"),
    "sprite_run.webp": ("sprite_run.webp", "image/webp", "public, max-age=86400"),
    "sprite_idle.webp": ("sprite_idle.webp", "image/webp", "public, max-age=86400"),
    "sprite_float.webp": ("sprite_float.webp", "image/webp", "public, max-age=86400"),
    "portal_whoosh.mp3": ("portal_whoosh.mp3", "audio/mpeg", "public, max-age=86400"),
    "changelog.json": ("changelog.json", "application/json; charset=utf-8", "no-cache"),
}
LOGIN_ROUTES: dict[str, str] = {
    "water": "/",
    "milk": "/",  # 牛奶路线：目的地待定，确定后只需修改这一行
}
DEFAULT_LOGIN_ROUTE = "water"
COOKIE = "__Host-dafeiyu-session"
SESSION_SECONDS = 12 * 60 * 60
WINDOW_SECONDS = 300

LOGIN_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#eef6fb">
<title>登录 · 大肥鱼的深海工坊</title>
<link rel="preload" as="image" href="/_login/assets/login_bg_courtyard.webp?v=__ASSET_VERSION__">
<link rel="stylesheet" href="/_login/assets/login.css?v=__ASSET_VERSION__">
<script defer src="/_login/assets/login.js?v=__ASSET_VERSION__"></script>
<noscript><style>.auth-modal{opacity:1!important;visibility:visible!important;pointer-events:auto!important;}</style></noscript>
</head>
<body>
<main class="login-shell" id="login-shell" data-state="PLAYING" data-water="0" data-carrying="false" data-asset-version="__ASSET_VERSION__">
  <canvas id="login-stage" aria-label="大肥鱼深海庭院小游戏"></canvas>

  <header class="hud-bar">
    <div class="hud-left">
      <div class="brand-pill">
        <svg class="brand-icon" viewBox="0 0 48 48" fill="none" aria-hidden="true">
          <path d="M5 25c5-9 16-14 25-10 3 1 6 4 9 3 1-4 3-7 7-8 0 5-1 9-5 12 2 3 2 6 1 9-4-1-6-4-7-6-4 7-14 12-22 9-4-1-7-4-8-9Z" fill="#9af1e8"/>
          <path d="M7 27c6 3 13 1 17-3-2 5-7 8-13 8m12-5c2 1 6 4 5 9-3-1-6-3-8-6" fill="#318bb1"/>
          <path d="m15 5 1.4 3.6L20 10l-3.6 1.4L15 15l-1.4-3.6L10 10l3.6-1.4Z" fill="#efce91"/>
          <circle cx="13" cy="24" r="1.35" fill="#123445"/>
        </svg>
        <div class="brand-text">
          <span class="brand-title">大肥鱼的深海工坊</span>
          <span class="brand-sub" lang="en">Abyssal Atelier</span>
        </div>
      </div>

      <div class="water-pill" aria-live="polite">
        <span class="water-drops" aria-hidden="true">
          <span class="water-drop" id="drop-1"></span>
          <span class="water-drop" id="drop-2"></span>
        </span>
        <span class="water-label">古井水位</span>
        <strong class="water-count" id="water-progress">0/2</strong>
      </div>
    </div>

    <div class="hud-right">
      <button type="button" class="changelog-btn" id="changelog-open-btn" aria-haspopup="dialog" aria-controls="changelog-modal">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>
        </svg>
        <span>更新记录</span>
        <em class="changelog-ver-pill">v__ASSET_VERSION__</em>
      </button>
      <button type="button" class="quick-login-btn" id="quick-login-btn">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <rect x="4" y="11" width="16" height="10" rx="2.5"/>
          <path d="M8 11V7.5a4 4 0 0 1 8 0V11"/>
        </svg>
        <span>直接输入密码</span>
      </button>
    </div>
  </header>

  <div class="bottom-bar">
    <p class="control-hint" id="control-hint">WASD / 方向键移动，Space / E 舀水倒水，或点击池塘与古井</p>
    <button type="button" class="action-btn" id="action-btn" hidden>舀一桶水</button>
  </div>

  <section class="auth-modal" id="auth-modal" role="dialog" aria-modal="true" aria-labelledby="auth-title">
    <div class="auth-card" id="auth-card">
      <button type="button" class="modal-close-btn" id="modal-close-btn" aria-label="返回深海庭院">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M6 6l12 12M18 6L6 18"/>
        </svg>
      </button>
      <div class="auth-header">
        <div class="keyhole-badge" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
            <rect x="4" y="10" width="16" height="12" rx="3"/>
            <path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v3"/>
          </svg>
        </div>
        <div>
          <h1 id="auth-title">深海暗道验证</h1>
          <p class="auth-sub">井水已满，输入访问暗号后潜入大肥鱼工作台。</p>
        </div>
      </div>

      <form id="login-form" method="post" action="/_login">
        __FEEDBACK__
        <label for="password">访问密码</label>
        <input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" placeholder="输入控制台密码" required>
        <button type="submit" id="login-submit">
          <span class="submit-text">开启暗道并进入控制台</span>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M4 12h15m-6-6 6 6-6 6"/>
          </svg>
        </button>
      </form>
    </div>
  </section>

  <section class="changelog-modal" id="changelog-modal" role="dialog" aria-modal="true" aria-labelledby="changelog-modal-title" hidden>
    <div class="changelog-dialog-card" id="changelog-dialog-card">
      <button type="button" class="modal-close-btn" id="changelog-close-btn" aria-label="关闭更新记录">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M6 6l12 12M18 6L6 18"/>
        </svg>
      </button>
      <div class="changelog-modal-head">
        <h2 id="changelog-modal-title">大肥鱼海屿更新手账</h2>
        <p class="auth-sub">查看控制台与庭院登录页的历次版本更新内容</p>
      </div>
      <div class="login-changelog-list" id="login-changelog-list">
        <p class="changelog-loading">正在翻阅更新手账…</p>
      </div>
    </div>
  </section>

  <button type="button" class="cutscene-skip" id="cutscene-skip" hidden>
    <span>按 Space 或点击画面跳过过场</span>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
      <path d="m5 6 7 6-7 6V6Zm8 0 7 6-7 6V6Z"/>
    </svg>
  </button>
</main>
</body>
</html>"""


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


class ConsoleAuth:
    def __init__(self) -> None:
        credential_dir = os.environ.get("CREDENTIALS_DIRECTORY")
        self.credential = None
        if credential_dir:
            path = Path(credential_dir) / "dafeiyu-web-auth"
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                self.credential = tuple(bytes.fromhex(data[key]) for key in ("salt", "digest", "session_key"))
        self.attempts: deque[tuple[float, str]] = deque()
        self.verify_lock = asyncio.Lock()

    def valid_session(self, token: str) -> bool:
        if not self.credential or len(token) > 100:
            return False
        expiry, _, signature = token.partition(".")
        if not expiry.isascii() or not expiry.isdigit() or int(expiry) <= time.time():
            return False
        expected = hmac.digest(self.credential[2], expiry.encode(), "sha256").hex()
        return hmac.compare_digest(signature.encode(), expected.encode())

    @staticmethod
    def _wants_json(request: web.Request) -> bool:
        return "application/json" in request.headers.get("Accept", "").lower()

    @staticmethod
    def _issue_session_cookie(response: web.StreamResponse, session_key: bytes) -> None:
        expiry = str(int(time.time()) + SESSION_SECONDS)
        signature = hmac.digest(session_key, expiry.encode(), "sha256").hex()
        response.set_cookie(
            COOKIE, f"{expiry}.{signature}", max_age=SESSION_SECONDS,
            secure=True, httponly=True, samesite="Strict", path="/",
        )

    @staticmethod
    def login_page(feedback: str = "", *, status: int = 200, scene_override: str = "") -> web.Response:
        return _legacy.ConsoleAuth.login_page(feedback, status=status, scene_override=scene_override)

    def _login_error(self, request: web.Request, message: str, *, status: int) -> web.Response:
        if self._wants_json(request):
            headers = {"Retry-After": str(WINDOW_SECONDS)} if status == 429 else None
            return web.json_response({"ok": False, "error": message}, status=status, headers=headers)
        return self.login_page(message, status=status)

    @staticmethod
    def _etag_matches(if_none_match: str, etag: str) -> bool:
        if not if_none_match:
            return False
        weak_target = etag.removeprefix("W/").strip()
        for raw_token in if_none_match.split(","):
            token = raw_token.strip()
            if not token:
                continue
            if token == "*" or token == etag or token.removeprefix("W/").strip() == weak_target:
                return True
        return False

    async def login_asset(self, request: web.Request) -> web.StreamResponse:
        if request.method not in {"GET", "HEAD"}:
            raise web.HTTPMethodNotAllowed(request.method, ("GET", "HEAD"))
        raw_path = request.raw_path.split("?", 1)[0]
        if (
            not request.path.startswith(LOGIN_ASSETS_PREFIX)
            or not raw_path.startswith(LOGIN_ASSETS_PREFIX)
            or request.path != raw_path
        ):
            raise web.HTTPNotFound()
        asset_name = request.path.removeprefix(LOGIN_ASSETS_PREFIX)
        spec = LOGIN_ASSET_FILES.get(asset_name)
        if spec is None:
            raise web.HTTPNotFound()
        file_name, content_type, cache_control = spec
        assets_root = ASSETS_DIR.resolve()
        asset_path = (assets_root / file_name).resolve()
        if asset_path.parent != assets_root or not asset_path.is_file():
            raise web.HTTPNotFound()
        st = asset_path.stat()
        etag = f'W/"{st.st_size:x}-{st.st_mtime_ns:x}"'
        if self._etag_matches(request.headers.get("If-None-Match", ""), etag):
            return web.Response(
                status=304,
                headers={
                    "Cache-Control": cache_control,
                    "ETag": etag,
                },
            )
        data = asset_path.read_bytes()
        return web.Response(
            body=data,
            headers={
                "Content-Type": content_type,
                "Cache-Control": cache_control,
                "ETag": etag,
            },
        )

    async def login(self, request: web.Request) -> web.StreamResponse:
        if self.valid_session(request.cookies.get(COOKIE, "")):
            if self._wants_json(request):
                return web.json_response({"ok": True, "redirect": "/"})
            return web.HTTPSeeOther("/")
        if request.method == "GET":
            scene = request.query.get("scene", "").strip().lower()
            return self.login_page(scene_override=scene)
        if request.method != "POST":
            raise web.HTTPMethodNotAllowed(request.method, ("GET", "POST"))
        if request.content_type != "application/x-www-form-urlencoded":
            raise web.HTTPUnsupportedMediaType()
        if request.content_length is None or request.content_length > 2048:
            raise web.HTTPRequestEntityTooLarge(max_size=2048, actual_size=request.content_length or 0)
        form = await request.post()
        password = form.get("password", "")
        if not isinstance(password, str) or not 0 < len(password) <= 256:
            return self._login_error(request, "请输入访问密码。", status=400)
        try:
            address = str(ipaddress.ip_address(request.headers.get("X-Dafeiyu-Client-IP", "")))
        except ValueError:
            raise web.HTTPForbidden() from None
        async with self.verify_lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0][0] <= now - WINDOW_SECONDS:
                self.attempts.popleft()
            if len(self.attempts) >= 30 or sum(ip == address for _, ip in self.attempts) >= 5:
                return self._login_error(request, "尝试次数过多，请五分钟后再试。", status=429)
            salt, expected, session_key = self.credential
            actual = await asyncio.to_thread(password_digest, password, salt)
            if not hmac.compare_digest(actual, expected):
                self.attempts.append((now, address))
                return self._login_error(request, "密码错误。", status=401)
            self.attempts = deque(item for item in self.attempts if item[1] != address)

        raw_route = form.get("route", DEFAULT_LOGIN_ROUTE)
        route = raw_route if isinstance(raw_route, str) and raw_route in LOGIN_ROUTES else DEFAULT_LOGIN_ROUTE
        target_redirect = LOGIN_ROUTES[route]

        if self._wants_json(request):
            result: web.StreamResponse = web.json_response(
                {"ok": True, "redirect": target_redirect, "route": route}
            )
        else:
            result = web.HTTPSeeOther(target_redirect)
        self._issue_session_cookie(result, session_key)
        return result

    def middleware(self):
        @web.middleware
        async def authenticate(request, handler):
            if request.headers.get("X-Dafeiyu-Public") != "1":
                return await handler(request)
            if not self.credential:
                raise web.HTTPServiceUnavailable(text="控制台认证尚未配置。")
            if request.path.startswith(_legacy.COVER_PREFIX):
                return _legacy.ConsoleAuth.serve_cover(request)
            if request.path == LOGIN:
                return await self.login(request)
            if request.path.startswith(LOGIN_ASSETS_PREFIX) or request.raw_path.startswith(LOGIN_ASSETS_PREFIX):
                return await self.login_asset(request)
            if not self.valid_session(request.cookies.get(COOKIE, "")):
                if request.path == "/" and request.method == "GET":
                    raise web.HTTPSeeOther(LOGIN)
                raise web.HTTPUnauthorized(text="请登录控制台。")
            return await handler(request)
        return authenticate
