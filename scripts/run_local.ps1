param(
    [ValidateSet('', 'agy_acp', 'codex_app_server')]
    [string]$Backend = ''
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

# 1. 解析 Python 解释器（优先使用环境变量 DAFEIYU_PYTHON，其次使用项目 .venv）
$pythonExe = if ($env:DAFEIYU_PYTHON) {
    $env:DAFEIYU_PYTHON
} else {
    Join-Path $projectRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw "未找到 Python 解释器: $pythonExe（请先创建 .venv 或设置环境变量 DAFEIYU_PYTHON）"
}

# 2. 从项目根目录 .env 加载运行环境变量（跳过空行与 # 注释）
$envFile = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $envFile) {
    Get-Content -LiteralPath $envFile -Encoding UTF8 | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith('#')) { return }
        $idx = $line.IndexOf('=')
        if ($idx -le 0) { return }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
            if ($val.Length -ge 2) { $val = $val.Substring(1, $val.Length - 2) }
        }
        if ($key) {
            [System.Environment]::SetEnvironmentVariable($key, $val, 'Process')
        }
    }
}

if ($Backend) {
    $env:DAFEIYU_BACKEND = $Backend
}

if (-not $env:QQ_APP_ID -or -not $env:QQ_APP_SECRET) {
    throw "缺少 QQ_APP_ID 或 QQ_APP_SECRET，请在项目根目录 .env 中配置（可参考 .env.example）。"
}

# 3. 启动主服务并在退出时立即清理进程环境变量中的 AppSecret
try {
    & $pythonExe -u -m dafeiyu_lite.bot
    exit $LASTEXITCODE
} finally {
    Remove-Item Env:QQ_APP_SECRET -ErrorAction SilentlyContinue
}
