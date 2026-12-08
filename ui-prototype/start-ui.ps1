param([Alias('NoBrowser')][switch]$ServerOnly, [switch]$Install, [switch]$Remote,
    [switch]$ConnectionSettings, [string]$ServerAddress, [switch]$RunProjectTasks,
    [string]$SshTarget = $env:WAL_SSH_TARGET, [string]$Python = $env:WAL_PYTHON)
$ErrorActionPreference = 'Stop'

$walSettingsFile = Join-Path (Split-Path $PSScriptRoot -Parent) 'config\workbench-server.txt'
$walSavedAddress = if (Test-Path -LiteralPath $walSettingsFile) {
    (Get-Content -LiteralPath $walSettingsFile -Raw).Trim()
} else { '' }

if ($ConnectionSettings) {
    # Keep connection settings reachable while the remote service is unavailable.
    $ServerAddress = Read-Host "服务器地址（当前：$walSavedAddress，回车保留）"
}
if ($ServerAddress -and $ServerAddress -notmatch '^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$') {
    throw '请输入主机名或 IPv4 地址。'
}
if ($ServerAddress -and $ServerAddress -ne $walSavedAddress) {
    if (Get-NetTCPConnection -LocalPort 18766 -State Listen -ErrorAction SilentlyContinue) {
        throw '请先关闭正在运行的旧 SSH 隧道，再修改服务器地址。'
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $walSettingsFile -Parent) | Out-Null
    Set-Content -LiteralPath $walSettingsFile -Value $ServerAddress -Encoding ascii
    $walSavedAddress = $ServerAddress
}
if ($ConnectionSettings) {
    Write-Output "服务器地址：$walSavedAddress"
    return
}

$walUrl = 'http://127.0.0.1:18765'
$walRootPath = Split-Path $PSScriptRoot -Parent
$walPython = if ($Python) { $Python } else {
    $venv = if ($env:WAL_VENV) { $env:WAL_VENV } else { Join-Path $walRootPath '.venv' }
    if (-not [IO.Path]::IsPathRooted($venv)) { $venv = Join-Path $walRootPath $venv }
    Join-Path $venv 'Scripts\python.exe'
}
if (-not $ServerOnly) {
    # Use Edge app mode so the window does not depend on the system URL handler.
    $walEdge = Get-Command msedge.exe -ErrorAction SilentlyContinue
    $walEdgePath = if ($walEdge) { $walEdge.Source } else {
        foreach ($walRoot in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LOCALAPPDATA)) {
            if ($walRoot) {
                $walCandidate = Join-Path $walRoot 'Microsoft\Edge\Application\msedge.exe'
                if (Test-Path -LiteralPath $walCandidate -PathType Leaf) {
                    $walCandidate
                    break
                }
            }
        }
    }
    if (-not $walEdgePath) { throw '找不到 Microsoft Edge，无法打开叙间独立窗口。' }
}

if ($Remote -and -not (Get-NetTCPConnection -LocalPort 18766 -State Listen -ErrorAction SilentlyContinue)) {
    # Start the SSH tunnel used by the standalone frontend.
    if (-not $SshTarget) { $SshTarget = $walSavedAddress }
    if ($SshTarget -notmatch '^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*$') {
        throw '请用 -SshTarget 指定 SSH 主机别名或 user@host。'
    }
    $walSshArguments = @('-N', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ServerAliveInterval=30', '-L', '127.0.0.1:18766:127.0.0.1:18766')
    if ($walSavedAddress) { $walSshArguments += @('-o', "HostName=$walSavedAddress") }
    $walSshArguments += $SshTarget
    Start-Process ssh.exe -WindowStyle Hidden -ArgumentList $walSshArguments
}

$walListener = Get-NetTCPConnection -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
if (-not $walListener) {
    if (-not (Test-Path -LiteralPath $walPython -PathType Leaf)) { throw "找不到 Python：$walPython" }
    $walEntrypoint = if ($Remote) { 'frontend.py --api-port 18766' } else { 'server.py' }
    Start-Process -FilePath $walPython -WindowStyle Hidden -WorkingDirectory $PSScriptRoot -ArgumentList $walEntrypoint -RedirectStandardOutput (Join-Path $PSScriptRoot 'server.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'server.stderr.log')
}

$walReady = $false
for ($walAttempt = 0; $walAttempt -lt 15; $walAttempt++) {
    try {
        $walSession = Invoke-RestMethod "$walUrl/api/session" -TimeoutSec 2
        $walReady = $walSession.apiVersion -eq 1 -and [bool]$walSession.token
    } catch {
        $walReady = $false
    }
    if ($walReady) { break }
    if ($walListener -and -not $Remote) { throw '18765 端口已被其他服务占用。' }
    Start-Sleep -Milliseconds 500
}
if (-not $walReady) { throw '叙间页面服务启动失败，请查看 server.stderr.log。' }

if (-not $ServerOnly) {
    $walPage = if ($RunProjectTasks) { "$walUrl/?runProjectTasks=1" } else { "$walUrl/" }
    $walWindowArguments = if ($Install) { @('--new-window', $walPage) } else { @("--app=$walPage") }
    Start-Process -FilePath $walEdgePath -ArgumentList $walWindowArguments
}
Write-Output "叙间服务已就绪：$walUrl/"
