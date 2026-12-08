param([string]$SshTarget = $env:WAL_SSH_TARGET)
$ErrorActionPreference = 'Stop'
$walSettingsFile = Join-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) 'config\workbench-server.txt'
$walAddress = if (Test-Path -LiteralPath $walSettingsFile) { (Get-Content -Raw -LiteralPath $walSettingsFile).Trim() } else { '' }
if (-not $SshTarget) { $SshTarget = $walAddress }
if ($SshTarget -notmatch '^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*$') {
    throw '请用 -SshTarget 指定 SSH 主机别名或 user@host。'
}
$hostOverride = if ($walAddress) { @('-o', "HostName=$walAddress") } else { @() }

if (Get-NetTCPConnection -LocalPort 18767 -State Listen -ErrorAction SilentlyContinue) {
    throw '本机 18767 端口已被占用，请先关闭已有验证窗口。'
}

# Expose the remote browser inspector only to this computer.
$walTunnel = Start-Process ssh.exe -WindowStyle Hidden -PassThru -ArgumentList ($hostOverride + @(
    '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
    '-L', '127.0.0.1:18767:127.0.0.1:18767', $SshTarget,
    'bash ~/apps/WAL/ui-prototype/publishing/verify_fanqie.sh'
))
try {
    $walTarget = $null
    for ($walAttempt = 0; $walAttempt -lt 20; $walAttempt++) {
        if ($walTunnel.HasExited) { break }
        try {
            $walTarget = Invoke-RestMethod http://127.0.0.1:18767/json/list -TimeoutSec 1 |
                Where-Object { $_.type -eq 'page' -and $_.url -like 'https://fanqienovel.com/*' } |
                Select-Object -First 1
        } catch {
            Start-Sleep -Milliseconds 400
        }
        if ($walTarget) { break }
    }
    if (-not $walTarget) { throw '远程验证窗口未就绪，请确认没有正在运行的番茄登录请求。' }
    $walEdge = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
    if (Test-Path -LiteralPath $walEdge) {
        Start-Process -FilePath $walEdge -ArgumentList 'edge://inspect/#devices'
    }
    Write-Host '在 Edge 打开 edge://inspect/#devices，点击 Configure，添加 localhost:18767。'
    Write-Host '在番茄页面下点击 inspect；若未显示远程画面，点击 DevTools 左上角 Toggle screencast。'
    Write-Host '在远程画面中登录并完成验证。看到作家工作台后回到这里按回车，再去叙间检查会话。'
    $null = Read-Host
} finally {
    if ($walTarget -and -not $walTunnel.HasExited) {
        # Close Chromium cleanly before disconnecting the tunnel.
        try {
            $walBrowser = Invoke-RestMethod http://127.0.0.1:18767/json/version -TimeoutSec 2
            $walSocket = [System.Net.WebSockets.ClientWebSocket]::new()
            $walTimeout = [System.Threading.CancellationTokenSource]::new(3000)
            try {
                $walSocket.ConnectAsync([uri]$walBrowser.webSocketDebuggerUrl, $walTimeout.Token).GetAwaiter().GetResult() | Out-Null
                $walClose = [System.Text.Encoding]::UTF8.GetBytes('{"id":1,"method":"Browser.close"}')
                $walSocket.SendAsync([ArraySegment[byte]]::new($walClose), [System.Net.WebSockets.WebSocketMessageType]::Text, $true, $walTimeout.Token).GetAwaiter().GetResult() | Out-Null
                $null = $walTunnel.WaitForExit(3000)
            } finally {
                $walSocket.Dispose()
                $walTimeout.Dispose()
            }
        } catch {
            Write-Warning '远程浏览器未能确认关闭；如果叙间提示配置被占用，请等验证窗口退出。'
        }
    }
    if (-not $walTunnel.HasExited) { Stop-Process -Id $walTunnel.Id }
}
