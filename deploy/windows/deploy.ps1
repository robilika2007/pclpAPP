param(
    [switch]$Https,
    [switch]$RetryFailed
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$release = 'ghcr.io/robilika2007/pclpapp:production'
$rollback = 'pclpapp:rollback'
$env:APP_IMAGE = $release
$compose = @('compose', '-f', 'compose.production.yaml')
if ($Https) { $compose += @('-f', 'compose.https.yaml') }
$rejected = Join-Path $PSScriptRoot '.rejected-image'

# Prevent overlapping manual and scheduled runs.
$mutex = [System.Threading.Mutex]::new($false, 'SplitLedgerProductionDeploy')
$locked = $false
$transcribing = $false

function Invoke-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed (exit $LASTEXITCODE): $args" }
}

try {
    $locked = $mutex.WaitOne(0)
    if (-not $locked) { return }
    New-Item -ItemType Directory -Force -Path logs, backups | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    Start-Transcript -Path "logs/deploy-$stamp.log" | Out-Null
    $transcribing = $true
    Get-ChildItem logs -File | Where-Object LastWriteTime -lt (Get-Date).AddDays(-14) | Remove-Item -Force

    Invoke-Docker @compose pull --policy always app
    $newId = (Invoke-Docker image inspect $release --format '{{.Id}}').Trim()
    if ((Test-Path $rejected) -and -not $RetryFailed -and ((Get-Content $rejected -Raw).Trim() -eq $newId)) {
        Write-Host 'This release failed earlier. Waiting for a different build (or use -RetryFailed).'
        return
    }

    $container = [string](Invoke-Docker @compose ps --all -q app)
    $oldId = ''
    if ($container) {
        $oldId = (Invoke-Docker inspect $container --format '{{.Image}}').Trim()
        $status = (Invoke-Docker inspect $container --format '{{.State.Status}}').Trim()
        if ($oldId -ne $newId) {
            if ($status -ne 'running') { throw 'Existing app is not running. Inspect its database and logs before updating.' }
            # Keep the exact old image and a consistent online SQLite backup.
            Invoke-Docker tag $oldId $rollback
            $backupCode = "import sqlite3; src=sqlite3.connect('/data/expenses_v1.db'); dst=sqlite3.connect('/tmp/predeploy.db'); src.backup(dst); assert dst.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; dst.close(); src.close()"
            Invoke-Docker @compose exec -T app python -c $backupCode
            Invoke-Docker cp "${container}:/tmp/predeploy.db" "backups/expenses-$stamp.db"
            Invoke-Docker @compose exec -T app python -c "from pathlib import Path; Path('/tmp/predeploy.db').unlink(missing_ok=True)"
        }
    }

    if ($Https) { Invoke-Docker @compose pull --policy missing proxy }
    try {
        Invoke-Docker @compose up -d --pull never --wait --wait-timeout 90
        if (Test-Path $rejected) { Remove-Item $rejected }
        Write-Host "Ready: $newId"
    } catch {
        $failure = $_
        Set-Content -Path $rejected -Value $newId
        & docker @compose logs --tail 80 app
        if ($oldId -and $oldId -ne $newId) {
            Write-Warning 'New release failed. Trying to restore the previous application image; database is not overwritten.'
            $env:APP_IMAGE = $rollback
            Invoke-Docker @compose up -d --pull never --wait --wait-timeout 90
        } elseif (-not $oldId) {
            & docker @compose rm -fs app
        }
        throw $failure
    }
} finally {
    if ($transcribing) { Stop-Transcript | Out-Null }
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    Remove-Item Env:APP_IMAGE -ErrorAction SilentlyContinue
}
