param(
    [string]$PrometheusVersion = "3.1.0",
    [string]$AlertmanagerVersion = "0.28.0"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$BinDir = Join-Path $RepoRoot "monitoring\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

function Install-ArchiveTool {
    param(
        [string]$Name,
        [string]$Url,
        [string]$TargetDirName,
        [string]$ExeCheck
    )
    $Dest = Join-Path $BinDir $TargetDirName
    if (Test-Path (Join-Path $Dest $ExeCheck)) {
        Write-Host "[ok] $Name already installed at $Dest" -ForegroundColor Green
        return
    }
    $IsTarGz = $Url.EndsWith(".tar.gz") -or $Url.EndsWith(".tgz")
    $Ext = if ($IsTarGz) { ".tar.gz" } else { ".zip" }
    $TmpArchive = Join-Path $env:TEMP "$TargetDirName$Ext"
    $TmpExtract = Join-Path $env:TEMP "$TargetDirName-extract"
    if (Test-Path $TmpExtract) { Remove-Item -Recurse -Force $TmpExtract }
    New-Item -ItemType Directory -Force -Path $TmpExtract | Out-Null

    Write-Host "[downloading] $Name from $Url ..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $Url -OutFile $TmpArchive -UseBasicParsing

    if ($IsTarGz) {
        & tar.exe -xzf $TmpArchive -C $TmpExtract
        if ($LASTEXITCODE -ne 0) { throw "tar extraction failed for $Name" }
    } else {
        Expand-Archive -Path $TmpArchive -DestinationPath $TmpExtract -Force
    }

    $Inner = Get-ChildItem -Path $TmpExtract -Directory | Select-Object -First 1
    if ($null -eq $Inner) { throw "Failed to locate extracted folder for $Name" }
    if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
    Move-Item -Path $Inner.FullName -Destination $Dest
    Remove-Item -Force $TmpArchive -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $TmpExtract -ErrorAction SilentlyContinue
    if (-not (Test-Path (Join-Path $Dest $ExeCheck))) {
        throw "Expected executable missing after install: $(Join-Path $Dest $ExeCheck)"
    }
    Write-Host "[installed] $Name -> $Dest" -ForegroundColor Green
}

Install-ArchiveTool `
    -Name "Prometheus v$PrometheusVersion" `
    -Url "https://github.com/prometheus/prometheus/releases/download/v$PrometheusVersion/prometheus-$PrometheusVersion.windows-amd64.zip" `
    -TargetDirName "prometheus" `
    -ExeCheck "prometheus.exe"

Install-ArchiveTool `
    -Name "Alertmanager v$AlertmanagerVersion" `
    -Url "https://github.com/prometheus/alertmanager/releases/download/v$AlertmanagerVersion/alertmanager-$AlertmanagerVersion.windows-amd64.zip" `
    -TargetDirName "alertmanager" `
    -ExeCheck "alertmanager.exe"

# Resolve latest stable Grafana OSS Windows amd64 archive dynamically
$GrafanaDest = Join-Path $BinDir "grafana"
if ((Test-Path (Join-Path $GrafanaDest "bin\grafana.exe")) -or (Test-Path (Join-Path $GrafanaDest "bin\grafana-server.exe"))) {
    Write-Host "[ok] Grafana already installed at $GrafanaDest" -ForegroundColor Green
} else {
    Write-Host "[resolving] Fetching latest stable Grafana Windows package URL..." -ForegroundColor Cyan
    $Versions = (Invoke-RestMethod "https://grafana.com/api/grafana/versions").items
    $Stable = $Versions | Where-Object { $_.channels.stable -eq $true } | Select-Object -First 1
    $Pkgs = (Invoke-RestMethod "https://grafana.com/api/grafana/versions/$($Stable.version)/packages").items
    $WinPkg = $Pkgs | Where-Object { $_.os -eq "win" -and $_.arch -eq "amd64" } | Select-Object -First 1
    if ($null -eq $WinPkg) { throw "Could not find Windows amd64 Grafana package URL" }

    Install-ArchiveTool `
        -Name "Grafana $($Stable.version)" `
        -Url $WinPkg.url `
        -TargetDirName "grafana" `
        -ExeCheck "bin\grafana.exe"
}

Write-Host "`nAll native Windows monitoring binaries ready in monitoring\bin\" -ForegroundColor Green
