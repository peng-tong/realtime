param(
    [ValidateSet("start", "stop", "status", "restart")]
    [string]$Action = "start"
)

$Port = 15432
$RemoteHost = "my-server"
$Target = "127.0.0.1:5433"
# 固定放在项目目录：沙箱与普通终端的 $env:TEMP 可能不同，会导致状态检测失效。
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RunDir = Join-Path (Split-Path -Parent $ScriptDir) ".run"
New-Item -ItemType Directory -Path $RunDir -Force | Out-Null
$PidFile = Join-Path $RunDir "hospital-tunnel.pid"
$LogFile = Join-Path $RunDir "hospital-tunnel.log"

function Test-Tunnel {
    $client = $null
    try {
        $client = [System.Net.Sockets.TcpClient]::new()
        $task = $client.ConnectAsync("127.0.0.1", $Port)
        if (-not $task.Wait(2000)) { return $false }
        return $client.Connected
    } catch {
        return $false
    } finally {
        if ($client) { $client.Dispose() }
    }
}

function Get-TunnelProcess {
    if (-not (Test-Path -LiteralPath $PidFile)) { return $null }
    $savedId = [int](Get-Content -LiteralPath $PidFile | Select-Object -First 1)
    return Get-Process -Id $savedId -ErrorAction SilentlyContinue
}

function Stop-TunnelProcesses {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object {
            Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
        }
    $process = Get-TunnelProcess
    if ($process) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
}

switch ($Action) {
    "status" {
        $process = Get-TunnelProcess
        # 端口探测是唯一可靠信号：进程可能由另一个会话或沙箱外启动，
        # 当前会话未必有权限枚举它。
        if (Test-Tunnel) {
            $pidInfo = if ($process) { " pid=$($process.Id)" } else { "" }
            Write-Output "hospital_tunnel=running port=$Port$pidInfo"
        } else {
            Write-Output "hospital_tunnel=stopped port=$Port"
        }
    }
    "start" {
        $existing = Get-TunnelProcess
        if ((Test-Tunnel) -and $existing -and -not $existing.HasExited) {
            Write-Output "hospital_tunnel=already_running port=$Port pid=$($existing.Id)"
            return
        }

        # 清理占用端口的残留进程，避免 ssh 无法绑定后静默退出。
        Stop-TunnelProcesses
        Start-Sleep -Milliseconds 500

        # 保活参数让断链在约 45 秒内被发现；转发失败时直接报错而不是静默成功。
        $arguments = @(
            "-N",
            "-L", "$Port`:$Target",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "TCPKeepAlive=yes",
            "-o", "ConnectTimeout=10",
            $RemoteHost
        )
        $process = Start-Process -FilePath "ssh" `
            -ArgumentList $arguments `
            -WindowStyle Hidden -PassThru `
            -RedirectStandardError $LogFile
        Set-Content -LiteralPath $PidFile -Value $process.Id
        Start-Sleep -Seconds 2

        if (Test-Tunnel) {
            Write-Output "hospital_tunnel=started pid=$($process.Id) port=$Port"
        } else {
            $detail = Get-Content -LiteralPath $LogFile -ErrorAction SilentlyContinue |
                Select-Object -Last 5
            Write-Output "hospital_tunnel=failed pid=$($process.Id) detail=$detail"
            exit 1
        }
    }
    "restart" {
        & $PSCommandPath -Action stop
        & $PSCommandPath -Action start
    }
    "stop" {
        Stop-TunnelProcesses
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        Write-Output "hospital_tunnel=stopped port=$Port"
    }
}

