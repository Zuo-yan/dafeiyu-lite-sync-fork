#!/usr/bin/env bash
set -euo pipefail

# dafeiyu-lite 一键/幂等部署脚本（Ubuntu / Debian + systemd）
# 用法示例：
#   sudo bash deploy/install.sh
#   sudo DAFEIYU_USER=ubuntu INSTALL_DIR=/opt/dafeiyu-lite bash deploy/install.sh
#   sudo bash deploy/install.sh --public-console /opt/caddy/config/dafeiyu-webui/webui.sock

DAFEIYU_USER="${DAFEIYU_USER:-${SUDO_USER:-$(id -un)}}"
INSTALL_DIR="${INSTALL_DIR:-/opt/dafeiyu-lite}"
ENV_FILE="/etc/dafeiyu-lite.env"
AUTH_FILE="/etc/dafeiyu-web-auth.json"
PUBLIC_SOCKET=""

usage() {
    cat <<'EOF'
用法: sudo bash deploy/install.sh [选项]

选项:
  --user <username>            运行服务的 Linux 用户名（默认: $SUDO_USER 或当前用户）
  --dir <path>                 安装目标目录（默认: /opt/dafeiyu-lite）
  --public-console <sock_path> 可选：启用公网 Caddy Unix Socket 代理与密码鉴权
  -h, --help                   显示帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --user)
            DAFEIYU_USER="${2:?缺少 --user 参数}"
            shift 2
            ;;
        --dir)
            INSTALL_DIR="${2:?缺少 --dir 参数}"
            shift 2
            ;;
        --public-console)
            PUBLIC_SOCKET="${2:?缺少 --public-console 的 socket 路径参数}"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "错误：未知参数 $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    echo "错误：请使用 sudo 或 root 权限运行此部署脚本。" >&2
    exit 1
fi

if ! id "$DAFEIYU_USER" >/dev/null 2>&1; then
    echo "错误：系统用户 '$DAFEIYU_USER' 不存在，请先创建或通过 --user 指定有效用户。" >&2
    exit 1
fi

USER_HOME="$(getent passwd "$DAFEIYU_USER" | cut -d: -f6)"
if [[ -z "$USER_HOME" ]]; then
    echo "错误：无法解析用户 '$DAFEIYU_USER' 的主目录。" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "错误：未找到 python3，请先安装 Python >= 3.11。" >&2
    exit 1
fi

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "错误：Python 版本过低（当前 $(python3 -V 2>&1)），需要 Python >= 3.11。" >&2
    exit 1
fi

if ! python3 -m venv --help >/dev/null 2>&1; then
    echo "错误：缺少 python3-venv 模块，请先执行：sudo apt-get update && sudo apt-get install -y python3-venv" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "[1/6] 同步代码与资产到 ${INSTALL_DIR}（保留现有 runtime/ 与 data/stickers/）..."
mkdir -p "$INSTALL_DIR"
if command -v rsync >/dev/null 2>&1; then
    rsync -a \
        --exclude='.git/' \
        --exclude='runtime/' \
        --exclude='.venv/' \
        --exclude='.env' \
        --exclude='__pycache__/' \
        --exclude='*.pyc' \
        --exclude='botpy.log*' \
        "$REPO_ROOT/" "$INSTALL_DIR/"
else
    tar -C "$REPO_ROOT" \
        --exclude='.git' \
        --exclude='runtime' \
        --exclude='.venv' \
        --exclude='.env' \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='botpy.log*' \
        -cf - . | tar -C "$INSTALL_DIR" -xf -
fi
chown -R "$DAFEIYU_USER:$DAFEIYU_USER" "$INSTALL_DIR"

echo "[2/6] 初始化 Python 虚拟环境与依赖..."
if [[ ! -x "$INSTALL_DIR/.venv/bin/python" ]]; then
    sudo -u "$DAFEIYU_USER" python3 -m venv "$INSTALL_DIR/.venv"
fi
sudo -u "$DAFEIYU_USER" "$INSTALL_DIR/.venv/bin/pip" install --upgrade pip >/dev/null
sudo -u "$DAFEIYU_USER" "$INSTALL_DIR/.venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"

echo "[3/6] 检查环境变量文件 ${ENV_FILE}..."
if [[ ! -f "$ENV_FILE" ]]; then
    cp "$INSTALL_DIR/.env.example" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    chown root:root "$ENV_FILE"
    echo "已从 .env.example 创建 ${ENV_FILE}（权限 600），请稍后填入 QQ 凭据。"
else
    echo "保留已有 ${ENV_FILE}（未覆盖）。"
fi

echo "[4/6] 安装 systemd 服务与内存护栏配置..."
mkdir -p /etc/systemd/system/dafeiyu-lite.service.d
python3 - "$INSTALL_DIR/deploy/systemd/dafeiyu-lite.service.template" "/etc/systemd/system/dafeiyu-lite.service" "$DAFEIYU_USER" "$INSTALL_DIR" "$USER_HOME" <<'PY'
import pathlib, sys
src, dst, user, install_dir, home = sys.argv[1:6]
text = pathlib.Path(src).read_text(encoding="utf-8")
text = text.replace("__USER__", user).replace("__INSTALL_DIR__", install_dir).replace("__HOME__", home)
pathlib.Path(dst).write_text(text, encoding="utf-8")
PY
cp "$INSTALL_DIR/deploy/systemd/50-memory.conf" /etc/systemd/system/dafeiyu-lite.service.d/50-memory.conf

if [[ -n "$PUBLIC_SOCKET" ]]; then
    echo "[5/6] 配置公网控制台鉴权与 Caddy Unix Socket 代理..."
    if [[ ! -f "$AUTH_FILE" ]]; then
        echo "错误：启用 --public-console 前须先生成 ${AUTH_FILE}：" >&2
        echo "  sudo $INSTALL_DIR/.venv/bin/python $INSTALL_DIR/scripts/make_web_auth.py $AUTH_FILE" >&2
        exit 1
    fi
    cp "$INSTALL_DIR/deploy/systemd/40-console-auth.conf" /etc/systemd/system/dafeiyu-lite.service.d/40-console-auth.conf
    python3 - "$INSTALL_DIR/deploy/systemd/dafeiyu-caddy.socket.template" "/etc/systemd/system/dafeiyu-caddy.socket" "$PUBLIC_SOCKET" <<'PY'
import pathlib, sys
src, dst, sock = sys.argv[1:4]
text = pathlib.Path(src).read_text(encoding="utf-8").replace("__SOCKET_PATH__", sock)
pathlib.Path(dst).write_text(text, encoding="utf-8")
PY
    cp "$INSTALL_DIR/deploy/systemd/dafeiyu-caddy.service" /etc/systemd/system/dafeiyu-caddy.service
else
    echo "[5/6] 未指定 --public-console，跳过公网代理配置（默认仅监听 127.0.0.1:18080）。"
fi

echo "[6/6] 重载 systemd 并启用服务..."
systemctl daemon-reload
systemctl enable dafeiyu-lite.service
if [[ -n "$PUBLIC_SOCKET" ]]; then
    systemctl enable --now dafeiyu-caddy.socket
fi

HAS_CREDS="$(python3 - "$ENV_FILE" <<'PY'
import pathlib, sys
vals = {}
for raw in pathlib.Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore").splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    vals[k.strip()] = v.strip().strip('"').strip("'")
print("1" if vals.get("QQ_APP_ID") and vals.get("QQ_APP_SECRET") else "0")
PY
)"

if [[ "$HAS_CREDS" == "1" ]]; then
    systemctl restart dafeiyu-lite.service
    echo "部署完成并已启动 dafeiyu-lite.service。"
    echo "验收命令："
    echo "  sudo systemctl status dafeiyu-lite.service --no-pager"
    echo "  curl -s http://127.0.0.1:18080/api/status"
else
    echo "部署完成（服务暂未启动，因 ${ENV_FILE} 中的 QQ_APP_ID / QQ_APP_SECRET 为空）。"
    echo "下一步："
    echo "  1. 使用 ${DAFEIYU_USER} 用户登录所需 CLI（如 agy login / codex login）。"
    echo "  2. 编辑 ${ENV_FILE} 填写 QQ_APP_ID、QQ_APP_SECRET 与 OpenID。"
    echo "  3. 执行：sudo systemctl restart dafeiyu-lite.service"
fi
