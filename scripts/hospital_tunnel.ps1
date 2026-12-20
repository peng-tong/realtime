param(
    [ValidateSet("start", "stop", "status")]
    [string]$Action = "start"
)

$Port = 15432
$RemoteHost = "my-server"
$Target = "127.0.0.1:5433"
$PidFile = Join-Path $env:TEMP "realtime-hospital-tunnel.pid"

function Test-Tunnel {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $client.Connect("127.0.0.1", $Port)
        $client.Close()
        return $true
    } catch {
        return $false
    }
}

switch ($Action) {
    "status" {
        if (Test-Tunnel) {
            Write-Output "hospital_tunnel=running port=$Port"
        } else {
            Write-Output "hospital_tunnel=stopped port=$Port"
        }
    }
    "start" {
        if (Test-Tunnel) {
            Write-Output "hospital_tunnel=already_running port=$Port"
            return
        }
        $process = Start-Process -FilePath "ssh" `
            -ArgumentList "-N", "-L", "$Port`:$Target", $RemoteHost `
            -WindowStyle Hidden -PassThru
        Set-Content -LiteralPath $PidFile -Value $process.Id
        Start-Sleep -Milliseconds 800
        if (Test-Tunnel) {
            Write-Output "hospital_tunnel=started pid=$($process.Id) port=$Port"
        } else {
            Write-Output "hospital_tunnel=failed pid=$($process.Id)"
            exit 1
        }
    }
    "stop" {
        if (Test-Path -LiteralPath $PidFile) {
            $processId = [int](Get-Content -LiteralPath $PidFile | Select-Object -First 1)
            Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        }
        Write-Output "hospital_tunnel=stopped port=$Port"
    }
}

