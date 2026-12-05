param(
    [switch]$WithTraffic,
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PidsDir = Join-Path $RepoRoot ".pids"
$LogsDir = Join-Path $RepoRoot "logs"
New-Item -ItemType Directory -Force -Path $PidsDir | Out-Null
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

# Clean up any leftover/orphan processes on service ports first
& (Join-Path $PSScriptRoot "stop_all.ps1")

# Load .env into current environment if present
$EnvPath = Join-Path $RepoRoot ".env"
if (Test-Path $EnvPath) {
    Get-Content $EnvPath | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $parts = $line.Split("=", 2)
            $key = $parts[0].Trim()
            $val = $parts[1].Trim().Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($key, $val, "Process")
        }
    }
}

$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Virtual environment missing at $PythonExe. Run uv venv and install backend/requirements.txt first."
}

# Sync Prometheus bearer_token file from METRICS_BEARER_TOKEN env
$BearerToken = $env:METRICS_BEARER_TOKEN
if (-not $BearerToken) { $BearerToken = "change_me_metrics_bearer_token" }
Set-Content -Path (Join-Path $RepoRoot "monitoring\prometheus\bearer_token") -Value $BearerToken -NoNewline

# Run migrations and idempotent seed
Write-Host "[db] Running Alembic migrations and seed..." -ForegroundColor Cyan
Push-Location (Join-Path $RepoRoot "backend")
& $PythonExe -m alembic upgrade head
if ($LASTEXITCODE -ne 0) {
    Pop-Location
    throw "Alembic migrations failed (exit code $LASTEXITCODE). Check DATABASE_URL in .env."
}
& $PythonExe -m app.db.seed
if ($LASTEXITCODE -ne 0) {
    Pop-Location
    throw "Database seed failed (exit code $LASTEXITCODE)."
}
Pop-Location

$PidRecords = @()

# 1. Start Backend via native restart supervisor
Write-Host "[start] Backend API (http://localhost:8000)..." -ForegroundColor Cyan
$BackendProc = Start-Process -FilePath $PythonExe `
    -ArgumentList "backend\entrypoint.py" `
    -WorkingDirectory $RepoRoot `
    -RedirectStandardOutput (Join-Path $LogsDir "backend.out.log") `
    -RedirectStandardError (Join-Path $LogsDir "backend.err.log") `
    -PassThru -WindowStyle Hidden
$PidRecords += "backend=$($BackendProc.Id)"

# 2. Start Prometheus if installed (relative paths avoid space-splitting issues)
$PromExe = Join-Path $RepoRoot "monitoring\bin\prometheus\prometheus.exe"
if (Test-Path $PromExe) {
    Write-Host "[start] Prometheus (http://localhost:9090)..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "monitoring\data\prometheus") | Out-Null
    $PromProc = Start-Process -FilePath $PromExe `
        -ArgumentList "--config.file=monitoring\prometheus\prometheus.yml", "--storage.tsdb.path=monitoring\data\prometheus", "--web.listen-address=0.0.0.0:9090", "--web.enable-lifecycle" `
        -WorkingDirectory $RepoRoot `
        -RedirectStandardOutput (Join-Path $LogsDir "prometheus.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "prometheus.err.log") `
        -PassThru -WindowStyle Hidden
    $PidRecords += "prometheus=$($PromProc.Id)"
} else {
    Write-Host "[warn] Prometheus not installed. Run .\scripts\install_monitoring.ps1 to enable Prometheus/Grafana." -ForegroundColor Yellow
}

# 3. Start Alertmanager if installed
$AmExe = Join-Path $RepoRoot "monitoring\bin\alertmanager\alertmanager.exe"
if (Test-Path $AmExe) {
    Write-Host "[start] Alertmanager (http://localhost:9093)..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "monitoring\data\alertmanager") | Out-Null
    $AmProc = Start-Process -FilePath $AmExe `
        -ArgumentList "--config.file=monitoring\alertmanager\alertmanager.yml", "--storage.path=monitoring\data\alertmanager", "--web.listen-address=0.0.0.0:9093" `
        -WorkingDirectory $RepoRoot `
        -RedirectStandardOutput (Join-Path $LogsDir "alertmanager.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "alertmanager.err.log") `
        -PassThru -WindowStyle Hidden
    $PidRecords += "alertmanager=$($AmProc.Id)"
}

# 4. Start Grafana if installed (supports grafana.exe server and legacy grafana-server.exe)
$GrafExeNew = Join-Path $RepoRoot "monitoring\bin\grafana\bin\grafana.exe"
$GrafExeLegacy = Join-Path $RepoRoot "monitoring\bin\grafana\bin\grafana-server.exe"
$GrafExe = if (Test-Path $GrafExeNew) { $GrafExeNew } elseif (Test-Path $GrafExeLegacy) { $GrafExeLegacy } else { $null }
if ($null -ne $GrafExe) {
    Write-Host "[start] Grafana (http://localhost:3000)..." -ForegroundColor Cyan
    $GrafData = Join-Path $RepoRoot "monitoring\data\grafana"
    $GrafProv = Join-Path $RepoRoot "monitoring\grafana\provisioning"
    New-Item -ItemType Directory -Force -Path $GrafData | Out-Null
    $env:GF_PATHS_DATA = $GrafData
    $env:GF_PATHS_PROVISIONING = $GrafProv
    $env:GF_AUTH_ANONYMOUS_ENABLED = "true"
    $env:GF_AUTH_ANONYMOUS_ORG_ROLE = "Admin"
    $GrafArgs = if ($GrafExe -eq $GrafExeNew) {
        @("server", "--homepath=monitoring\bin\grafana", "--config=monitoring\bin\grafana\conf\defaults.ini")
    } else {
        @("--homepath=monitoring\bin\grafana", "--config=monitoring\bin\grafana\conf\defaults.ini")
    }
    $GrafProc = Start-Process -FilePath $GrafExe `
        -ArgumentList $GrafArgs `
        -WorkingDirectory $RepoRoot `
        -RedirectStandardOutput (Join-Path $LogsDir "grafana.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "grafana.err.log") `
        -PassThru -WindowStyle Hidden
    $PidRecords += "grafana=$($GrafProc.Id)"
} else {
    Write-Host "[warn] Grafana not installed. Run .\scripts\install_monitoring.ps1 to enable Grafana." -ForegroundColor Yellow
}

# 5. Start Frontend (Vite)
if (-not $SkipFrontend -and (Test-Path (Join-Path $RepoRoot "frontend\package.json"))) {
    Write-Host "[start] Frontend Vite UI (http://localhost:5173)..." -ForegroundColor Cyan
    $FrontProc = Start-Process -FilePath "npm.cmd" `
        -ArgumentList "run", "dev", "--", "--host", "0.0.0.0", "--port", "5173", "--strictPort" `
        -WorkingDirectory (Join-Path $RepoRoot "frontend") `
        -RedirectStandardOutput (Join-Path $LogsDir "frontend.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "frontend.err.log") `
        -PassThru -WindowStyle Hidden
    $PidRecords += "frontend=$($FrontProc.Id)"
}

# 6. Optional Traffic Generator
if ($WithTraffic -and (Test-Path (Join-Path $RepoRoot "traffic_gen\traffic_generator.py"))) {
    Write-Host "[start] Traffic Generator..." -ForegroundColor Cyan
    $TrafficProc = Start-Process -FilePath $PythonExe `
        -ArgumentList "traffic_gen\traffic_generator.py" `
        -WorkingDirectory $RepoRoot `
        -RedirectStandardOutput (Join-Path $LogsDir "traffic.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "traffic.err.log") `
        -PassThru -WindowStyle Hidden
    $PidRecords += "traffic=$($TrafficProc.Id)"
}

Set-Content -Path (Join-Path $PidsDir "services.pids") -Value ($PidRecords -join "`n")

# Brief readiness check for backend API
$Ready = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 300
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -TimeoutSec 2 -UseBasicParsing
        if ($resp.StatusCode -eq 200 -or $resp.StatusCode -eq 503) {
            $Ready = $true
            break
        }
    } catch {}
}

if ($Ready) {
    Write-Host "`nAll services started and Backend API is responding!" -ForegroundColor Green
} else {
    Write-Host "`n[warn] Services started, check logs\backend.err.log if Backend API is still booting." -ForegroundColor Yellow
}
Write-Host "  Frontend UI : http://localhost:5173"
Write-Host "  Backend API : http://localhost:8000/docs"
Write-Host "  Prometheus  : http://localhost:9090"
Write-Host "  Grafana     : http://localhost:3000"
Write-Host "  Alertmanager: http://localhost:9093"
Write-Host "Run .\scripts\stop_all.ps1 to stop everything cleanly."
