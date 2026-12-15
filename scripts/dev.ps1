param(
    [ValidateSet("start", "stop", "status")]
    [string]$Action = "start"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $projectRoot "backend"
$frontendDir = Join-Path $projectRoot "frontend"
$venvPy = Join-Path $backendDir ".venv\Scripts\python.exe"
$infraScript = Join-Path $PSScriptRoot "infra-local.ps1"

function Test-Port([int]$Port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect("127.0.0.1", $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(250, $false)) {
            $c.EndConnect($iar)
            return $true
        }
        return $false
    } catch { return $false } finally { $c.Close() }
}

switch ($Action) {
    "start" {
        & $infraScript -Action start
        if (-not (Test-Port 8002)) {
            Start-Process -FilePath $venvPy `
                -ArgumentList "run_server.py" `
                -WorkingDirectory $backendDir `
                -RedirectStandardOutput (Join-Path $projectRoot "backend.out.log") `
                -RedirectStandardError (Join-Path $projectRoot "backend.err.log") `
                -WindowStyle Hidden
            Write-Output "[OK] Starting DevPilot backend on http://127.0.0.1:8002"
        } else {
            Write-Output "[OK] DevPilot backend already running on 127.0.0.1:8002"
        }
        if (-not (Test-Port 3002)) {
            Start-Process -FilePath "pnpm.cmd" `
                -ArgumentList "dev", "-p", "3002", "-H", "127.0.0.1" `
                -WorkingDirectory $frontendDir `
                -RedirectStandardOutput (Join-Path $projectRoot "frontend.out.log") `
                -RedirectStandardError (Join-Path $projectRoot "frontend.err.log") `
                -WindowStyle Hidden
            Write-Output "[OK] Starting DevPilot Next.js frontend on http://127.0.0.1:3002"
        } else {
            Write-Output "[OK] DevPilot frontend already running on 127.0.0.1:3002"
        }
    }
    "status" {
        & $infraScript -Action status
        Write-Output ("Backend (8002): " + $(if (Test-Port 8002) { "RUNNING" } else { "STOPPED" }))
        Write-Output ("Frontend (3002): " + $(if (Test-Port 3002) { "RUNNING" } else { "STOPPED" }))
    }
    "stop" {
        foreach ($p in @(8002, 3002)) {
            $conns = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
            foreach ($conn in $conns) {
                Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
            }
        }
        Write-Output "[OK] Stopped DevPilot backend/frontend."
    }
}
