$ErrorActionPreference = "SilentlyContinue"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $RepoRoot ".pids\services.pids"

if (Test-Path $PidFile) {
    Get-Content $PidFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and $line.Contains("=")) {
            $parts = $line.Split("=", 2)
            $name = $parts[0]
            $pidVal = [int]$parts[1]
            $proc = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
            if ($null -ne $proc) {
                # /T kills child processes (uvicorn, node/vite) as well
                & taskkill /T /F /PID $pidVal | Out-Null
                Write-Host "[stopped] $name (PID tree $pidVal)" -ForegroundColor Cyan
            }
        }
    }
    Remove-Item -Force $PidFile -ErrorAction SilentlyContinue
}

# Clean up any leftover listeners on service ports
$Ports = @(8000, 5173, 5174, 5175, 9090, 9093, 3000)
$Conns = Get-NetTCPConnection -LocalPort $Ports -State Listen -ErrorAction SilentlyContinue
if ($Conns) {
    $OwningPids = $Conns | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($p in $OwningPids) {
        if ($p -gt 0) {
            & taskkill /T /F /PID $p | Out-Null
            Write-Host "[cleaned] Freed port listener PID $p" -ForegroundColor DarkCyan
        }
    }
}

Write-Host "All dont-trust background services stopped." -ForegroundColor Green
