<#
.SYNOPSIS
    Configures C:\Users\<User>\.wslconfig to boot WSL2 (and Docker Desktop) with the custom SCTP kernel
    and its matching kernelModules VHDX.
.DESCRIPTION
    Backs up any existing .wslconfig, updates or adds [wsl2] kernel=... and kernelModules=...,
    restarts WSL2, and verifies both matching /lib/modules/$(uname -r) and SCTP support inside WSL2.
#>
[CmdletBinding()]
param(
    [string]$KernelPath = (Join-Path $env:USERPROFILE ".wsl-kernels\bzImage-sctp"),
    [string]$ModulesPath = (Join-Path $env:USERPROFILE ".wsl-kernels\modules-sctp.vhdx"),
    [string]$Memory = "12GB",
    [int]$Processors = 0
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $KernelPath)) {
    Write-Error "Custom kernel not found at '$KernelPath'. Run scripts/build-wsl2-sctp-kernel.sh inside WSL2 Ubuntu first."
}
if (-not (Test-Path $ModulesPath)) {
    Write-Error "Matching modules VHDX not found at '$ModulesPath'. Re-run scripts/build-wsl2-sctp-kernel.sh inside WSL2 Ubuntu to generate modules-sctp.vhdx."
}

$wslConfigPath = Join-Path $env:USERPROFILE ".wslconfig"
$escapedKernel = $KernelPath.Replace("\", "\\")
$escapedModules = $ModulesPath.Replace("\", "\\")

if (Test-Path $wslConfigPath) {
    $backupPath = "$wslConfigPath.bak.$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    Copy-Item -Path $wslConfigPath -Destination $backupPath -Force
    Write-Host "Backed up existing .wslconfig to: $backupPath" -ForegroundColor Yellow
    $lines = Get-Content -Path $wslConfigPath
} else {
    $lines = @()
}

# Build updated [wsl2] section while preserving any other sections/keys
$hasWsl2Section = $false
$updatedKernel = $false
$updatedModules = $false
$inWsl2 = $false
$outLines = New-Object System.Collections.Generic.List[string]

foreach ($line in $lines) {
    if ($line -match '^\s*\[(.+)\]\s*$') {
        if ($inWsl2) {
            if (-not $updatedKernel) { $outLines.Add("kernel=$escapedKernel"); $updatedKernel = $true }
            if (-not $updatedModules) { $outLines.Add("kernelModules=$escapedModules"); $updatedModules = $true }
        }
        $inWsl2 = ($Matches[1].Trim().ToLower() -eq "wsl2")
        if ($inWsl2) { $hasWsl2Section = $true }
        $outLines.Add($line)
        continue
    }

    if ($inWsl2 -and $line -match '^\s*kernel\s*=') {
        $outLines.Add("kernel=$escapedKernel")
        $updatedKernel = $true
        continue
    }

    if ($inWsl2 -and $line -match '^\s*kernelModules\s*=') {
        $outLines.Add("kernelModules=$escapedModules")
        $updatedModules = $true
        continue
    }

    $outLines.Add($line)
}

if (-not $hasWsl2Section) {
    if ($outLines.Count -gt 0) { $outLines.Add("") }
    $outLines.Add("[wsl2]")
    $outLines.Add("kernel=$escapedKernel")
    $outLines.Add("kernelModules=$escapedModules")
    $outLines.Add("memory=$Memory")
    if ($Processors -gt 0) {
        $outLines.Add("processors=$Processors")
    }
} else {
    if (-not $updatedKernel) { $outLines.Add("kernel=$escapedKernel") }
    if (-not $updatedModules) { $outLines.Add("kernelModules=$escapedModules") }
}

# Write UTF-8 without BOM (WSL prefers clean ASCII/UTF-8)
[System.IO.File]::WriteAllLines($wslConfigPath, $outLines, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "Updated $wslConfigPath with:" -ForegroundColor Green
Get-Content $wslConfigPath

Write-Host "`nRestarting WSL2 (restart Docker Desktop afterward if it was running)..." -ForegroundColor Cyan
wsl --shutdown
Start-Sleep -Seconds 2

Write-Host "`nVerifying kernel, matching modules directory, and SCTP support inside WSL2..." -ForegroundColor Cyan
$krel = (wsl uname -r).Trim()
Write-Host "Running kernel: $krel"
wsl test -d "/lib/modules/$krel"
if ($LASTEXITCODE -eq 0) {
    Write-Host "Matching modules OK: /lib/modules/$krel" -ForegroundColor Green
} else {
    Write-Warning "/lib/modules/$krel not found (Docker Desktop may fail to mount its filesystems)."
}
wsl checksctp
