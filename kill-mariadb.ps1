# =============================================================================
# kill-mariadb.ps1 — Stop/kill a stuck MariaDB process (Windows Server)
# Run this as Administrator whenever mysqld/mariadbd needs to be forced down,
# e.g. it won't stop via its service or is blocking port 3306.
# =============================================================================
# Usage:
#   .\kill-mariadb.ps1
# =============================================================================
$ErrorActionPreference = "SilentlyContinue"

Write-Host ""
Write-Host "=== Killing MariaDB ===" -ForegroundColor Cyan

# 1 — Try stopping the Windows service first, if one exists
$service = Get-Service | Where-Object { $_.Name -match "mariadb|mysql" } | Select-Object -First 1
if ($service) {
    Write-Host "[1/2] Stopping service '$($service.Name)'..." -ForegroundColor Yellow
    Stop-Service -Name $service.Name -Force
} else {
    Write-Host "[1/2] No MariaDB/MySQL service found." -ForegroundColor Yellow
}

# 2 — Force-kill any remaining mysqld/mariadbd processes
$procs = Get-Process | Where-Object { $_.ProcessName -match "mysqld|mariadbd" }
if ($procs) {
    Write-Host "[2/2] Force-killing process(es): $($procs.Id -join ', ')" -ForegroundColor Yellow
    $procs | Stop-Process -Force
    Write-Host "      Done." -ForegroundColor Green
} else {
    Write-Host "[2/2] No mysqld/mariadbd process found." -ForegroundColor Green
}

Write-Host "=== MariaDB stopped ===" -ForegroundColor Cyan
Write-Host ""
