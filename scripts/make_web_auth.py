"""生成公网 HTTPS 控制台鉴权凭据文件（供 systemd LoadCredential 加载）。"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from dafeiyu_lite.web_auth import password_digest  # noqa: E402


def write_auth_file(out_path: Path, password: str) -> None:
    """使用随机盐与 scrypt 摘要生成凭据并以 0600 权限原子写入目标路径。"""
    salt = os.urandom(16)
    session_key = os.urandom(32)
    digest = password_digest(password, salt)
    payload = {
        "salt": salt.hex(),
        "digest": digest.hex(),
        "session_key": session_key.hex(),
    }
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(out_path), flags, 0o600)
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description="交互式生成 dafeiyu-lite 公网控制台认证 JSON。")
    parser.add_argument(
        "output",
        nargs="?",
        default="/etc/dafeiyu-web-auth.json",
        type=Path,
        help="输出凭据文件路径（默认：/etc/dafeiyu-web-auth.json）",
    )
    args = parser.parse_args()

    pw1 = getpass.getpass("请输入控制台访问密码: ")
    if not pw1 or len(pw1) > 256:
        raise SystemExit("错误：密码长度必须在 1~256 个字符之间。")
    pw2 = getpass.getpass("请再次确认密码: ")
    if pw1 != pw2:
        raise SystemExit("错误：两次输入的密码不一致。")

    write_auth_file(args.output, pw1)
    print(f"已写入控制台认证凭据（权限 0600）：{args.output}")


if __name__ == "__main__":
    main()
