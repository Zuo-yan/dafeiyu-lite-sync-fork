param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$pageUrl = 'http://127.0.0.1:18080/'

function Test-DafeiyuWebUI {
    $response = $null
    try {
        $request = [System.Net.HttpWebRequest]::Create("$pageUrl`api/status")
        $request.Proxy = $null
        $request.Timeout = 2000
        $response = $request.GetResponse()
        return ([int]$response.StatusCode -eq 200)
    } catch {
        return $false
    } finally {
        if ($response) { $response.Close() }
    }
}

$listener = Get-NetTCPConnection -State Listen -LocalPort 18080 -ErrorAction SilentlyContinue
if (-not $listener) {
    $tunnelLog = Join-Path $env:TEMP ('dafeiyu-lite-ssh-' + [guid]::NewGuid().ToString('N') + '.log')
    $tunnel = Start-Process -FilePath (Get-Command ssh.exe).Source -WindowStyle Hidden -PassThru -RedirectStandardError $tunnelLog -ArgumentList @(
        '-N', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ConnectTimeout=10',
        '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3',
        '-L', '127.0.0.1:18080:127.0.0.1:18080', 'instance-zuoyan'
    )
}

$timer = [System.Diagnostics.Stopwatch]::StartNew()
$ready = Test-DafeiyuWebUI
while (-not $ready -and $timer.Elapsed.TotalSeconds -lt 20) {
    if ($tunnel -and $tunnel.HasExited) {
        $details = Get-Content -LiteralPath $tunnelLog -Raw -ErrorAction SilentlyContinue
        throw "SSH tunnel failed: $details"
    }
    Start-Sleep -Milliseconds 500
    $ready = Test-DafeiyuWebUI
}
if (-not $ready) {
    throw 'Remote dafeiyu-lite WebUI did not respond on http://127.0.0.1:18080/.'
}
Write-Host "dafeiyu-lite WebUI is ready: $pageUrl"
if (-not $NoBrowser) { Start-Process $pageUrl }
