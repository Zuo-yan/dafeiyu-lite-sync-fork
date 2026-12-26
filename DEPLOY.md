# dafeiyu-lite 复刻与部署手册

本手册面向运维工程师或自动化 Agent，指导如何在全新 Ubuntu / Debian Linux 服务器上从零部署一套与生产环境一致的 `dafeiyu-lite` 实例。

---

## 1. 前置条件

1. **服务器环境**：
   - Ubuntu 24.04+ 或 Debian 12+（生产实测环境为 Ubuntu 26.04 LTS）
   - 物理内存 `>= 1 GB`（建议预留 swap，低内存机器已通过 `deploy/systemd/50-memory.conf` 配置 `MemoryHigh=680M` / `MemoryMax=820M`）
   - `python3 >= 3.11` 与 `python3-venv`（若缺失请先安装：`sudo apt-get update && sudo apt-get install -y python3-venv`）
2. **QQ 官方机器人凭据**：
   - 前往 [QQ 开放平台](https://q.qq.com/) 创建官方机器人，取得 `AppID` 与 `AppSecret`。
   - 开通「群聊 @ 机器人消息」与「单聊（C2C）消息」事件与主动/被动发送、富媒体上传权限。
   - **必须将目标服务器的公网出口 IP 添加到 QQ 开放平台 IP 白名单**，否则连接网关或调用 API 会被拒绝。
3. **官方模型 CLI 后端（二选一，默认 `agy_acp`）**：
   - **Google AI Plan · Antigravity CLI (`agy`)**（默认）：使用即将运行服务的 Linux 用户登录个人订阅，确保以下命令在该用户下可正常返回：
     ```bash
     agy --version
     agy usage --json
     ```
   - **OpenAI GPT Plan · Codex CLI (`codex`)**：安装并登录官方 `codex`，确认 `codex app-server --help` 可用。
   - 程序会自动从 `PATH`、`~/.local/bin/`、`/usr/local/bin/` 发现二进制文件；若放在自定义位置，可在 `/etc/dafeiyu-lite.env` 中设置 `AGY_BIN` / `CODEX_BIN`。

---

## 2. 一键安装与初始化

以下以 `ubuntu` 用户安装到 `/opt/dafeiyu-lite` 为例（若不传 `--user`，默认取 `$SUDO_USER`）：

```bash
git clone https://github.com/Zuo-yan/dafeiyu-lite.git
cd dafeiyu-lite
sudo bash deploy/install.sh --user ubuntu --dir /opt/dafeiyu-lite
```

`deploy/install.sh` 具备幂等性，可重复执行用于升级代码：
- 自动同步代码、`data/persona_v2.md`、`data/stickers/` 与 `data/stickers_manifest.json` 到安装目录（**绝不删除或覆盖**已有的 `runtime/` 与 `/etc/dafeiyu-lite.env`）。
- 自动创建 `.venv` 并安装 `requirements.txt`（`qq-botpy==1.2.1`、`aiohttp==3.14.5`）。
- 安装 `systemd` 服务 `/etc/systemd/system/dafeiyu-lite.service` 与内存护栏 drop-in `/etc/systemd/system/dafeiyu-lite.service.d/50-memory.conf`。

首次安装后，编辑环境配置文件并填入 QQ 凭据：

```bash
sudo nano /etc/dafeiyu-lite.env
```

必填项：
```dotenv
QQ_APP_ID=你的AppID
QQ_APP_SECRET=你的AppSecret
QQ_OWNER_PRIVATE_OPENID=主人的私聊user_openid
QQ_OWNER_GROUP_OPENID=主人的群内member_openid
QQ_GROUP_OPENID=允许响应的群group_openid
QQ_GROUP_NAME=你的群聊显示名称
```

保存后启动/重启服务：

```bash
sudo systemctl restart dafeiyu-lite.service
```

---

## 3. 首次如何获取 OpenID

只用私聊时，填好机器人凭据和主人的私聊标识即可，群聊标识留空。主动推送默认关闭，不能通过本地配置获得平台权限。

`dafeiyu_lite/bot.py` 的实际行为说明：
- 当 `strict_tos_mode=true`（默认开启）时：
  - 私聊消息仅当发送者 `message.author.user_openid == QQ_OWNER_PRIVATE_OPENID` 时才放行，否则打印 `QQ private ignored: ...` 并忽略。
  - 群 `@` 仅响应 `QQ_GROUP_OPENID` 指定的群。此项留空时忽略全部群消息。在 `strict_tos_mode=true` 下仅当发送者 `message.author.member_openid == QQ_OWNER_GROUP_OPENID` 时放行，否则打印 `QQ group @ ignored by ToS guardrail: ...`。
- **出于隐私安全保护，`bot.py` 默认不会将任何 OpenID 明文写入运行日志**（相关识别逻辑以 `dafeiyu_lite/bot.py` 与 `dafeiyu_lite/runtime_hub.py` 为准）。

首次获取自身与群 OpenID 的安全做法：
1. 若暂不知晓 OpenID，可在停止 `dafeiyu-lite.service` 后，使用虚拟环境里的 `qq-botpy` 跑一个一次性临时脚本，分别向机器人私聊发一条消息、在目标群 `@` 机器人发一条消息，仅在本地终端回显 `author.user_openid` / `author.member_openid` / `group_openid`，拿到后立刻退出并删除临时脚本（**切勿写入仓库或永久日志**）。
2. 将获取到的 3 个值填入 `/etc/dafeiyu-lite.env` 后，重启服务：`sudo systemctl restart dafeiyu-lite.service`。

> 提示：同一时刻官方 QQ 机器人 `AppID` 只能有一个线上长连接实例；切勿多台服务器同时在线抢连。

---

## 4. 启动验收清单

1. **检查服务进程状态**：
   ```bash
   sudo systemctl status dafeiyu-lite.service --no-pager
   ```
2. **检查启动日志**（确认 WebUI、QQ 网关与后端就绪；注意冷启动阶段 `agy usage` 可能需要 15~45 秒后台补刷，属正常现象）：
   ```bash
   sudo journalctl -u dafeiyu-lite.service -n 100 --no-pager
   ```
   正常应能看到类似输出：
   - `dafeiyu-lite WebUI ready: http://127.0.0.1:18080/`
   - `dafeiyu-lite QQ READY (backend=agy_acp, model=..., strict_tos_mode=True)`
3. **验证本地状态 API**：
   ```bash
   curl -s http://127.0.0.1:18080/api/status
   ```
   确认返回 JSON 中包含最新 `"version"`、`"qq_ready": true`，且表情包库已通过 `data/stickers_manifest.json` 自动初始化完成。
4. **通过 SSH 隧道访问控制台**（在个人电脑执行）：
   ```bash
   ssh -N -L 127.0.0.1:18080:127.0.0.1:18080 <你的服务器SSH别名或地址>
   ```
   随后在本地浏览器打开 `http://127.0.0.1:18080/`。
5. **联调测试规范**：
   - 功能验证请统一使用控制台左侧「网页试聊沙箱」或运行离线单元测试（`./.venv/bin/python -m unittest discover -s tests -v`）。
   - **严禁向真实 QQ 群或私聊发送测试消息**。

---

## 5. 可选：配置公网 HTTPS 控制台（Caddy + scrypt 密码鉴权）

默认状态下 WebUI 仅监听 `127.0.0.1:18080`（通过 SSH 隧道访问免密）。如需绑定域名暴露公网控制台，必须启用系统级鉴权与严格 CSP 反向代理：

1. **生成控制台密码凭据文件**（默认写入 `/etc/dafeiyu-web-auth.json`，权限 `0600`）：
   ```bash
   sudo /opt/dafeiyu-lite/.venv/bin/python /opt/dafeiyu-lite/scripts/make_web_auth.py /etc/dafeiyu-web-auth.json
   ```
2. **以公网代理模式重新运行安装脚本**（指定 Unix Socket 路径）：
   ```bash
   sudo bash deploy/install.sh --public-console /opt/caddy/config/dafeiyu-webui/webui.sock
   ```
   这会自动安装 `40-console-auth.conf`（systemd `LoadCredential`）、`dafeiyu-caddy.socket` 与 `dafeiyu-caddy.service`。
3. **配置 Caddy 站点**：
   - 参考 `deploy/caddy/Caddyfile.example`，将 `dafeiyu.example.com` 改为你的域名，并将 `unix//path/to/webui.sock` 改为 Caddy 进程（或容器内挂载后）可见的路径。
   - **安全红线**：保留示例中的 `Content-Security-Policy`（`default-src 'self'; ... img-src 'self' data:`）、跨源写拦截、`X-Dafeiyu-Public: 1` 请求头以及 `/api/sandbox/*` 403 屏蔽规则；前端严禁引入外链 CDN、`blob:` 预览或内联事件属性。

---

## 6. 内存护栏与常见排障

- **小机内存保护（cgroup 换页防假死）**：
  - `deploy/systemd/50-memory.conf` 将 `MemoryHigh` 设为 `680M`、`MemoryMax` 设为 `820M`。
  - 若出现模型响应超时或路由连续失败，先检查服务日志与内核日志：
    ```bash
    sudo journalctl -u dafeiyu-lite.service -n 120 --no-pager
    sudo journalctl -k --no-pager | grep -iE "memory|oom|swap"
    ```
- **配额冷启动与并发避让**：
  - `agy usage --json` 冷启动在低配机上偶尔超过 30 秒超时；系统已内置启动后 15s / 45s 后台错峰补刷与 900s 缓存，推理加锁期间绝不并发拉起 `agy usage`。
  - 当检测到控制面（`initialize` / `session/new` / `session/set_model`）超时，后端会自动销毁并重建子进程；推理超时则会发送 `session/cancel` 并立即交棒容灾路由链路。
- **双地时空自知**：
  - 生产服务器系统时区通常为 `Etc/UTC`，`dafeiyu_lite/spacetime.py` 显式基于 `zoneinfo.ZoneInfo` 计算，可在控制台「合规与护栏」页实时调整机器人所在地与群友时区。
