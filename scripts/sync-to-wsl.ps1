<#
.SYNOPSIS
    Copies this workspace into WSL2's native Linux ext4 filesystem for fast C/C++ builds.
.DESCRIPTION
    Compiling OCUDU and Duranta on Windows NTFS (/mnt/c/...) inside Docker/WSL2 is 5-10x slower
    than compiling on WSL2's native ext4 filesystem (~/ocudu-duranta-5g-workspace).
    Run this script from Windows PowerShell to initialize or sync configs/scripts into WSL2.
#>
[CmdletBinding()]
param(
    [string]$Distro = "",
    [string]$FolderName = "ocudu-duranta-5g-workspace"
)

$ErrorActionPreference = "Stop"

# PowerShell 5.1-safe conversion of C:\path\to\repo -> /mnt/c/path/to/repo
$repoRoot = Split-Path -Parent $PSScriptRoot
$driveLetter = $repoRoot.Substring(0, 1).ToLower()
$restPath = ($repoRoot.Substring(2) -replace '\\', '/')
$wslSrcPath = "/mnt/$driveLetter$restPath"

$wslArgs = @()
if ($Distro) {
    $wslArgs += @("-d", $Distro)
}

# Resolve target absolute Linux path inside WSL2
$wslHome = (& wsl @wslArgs sh -c 'printf %s "$HOME"').Trim()
if ($LASTEXITCODE -ne 0 -or -not $wslHome) {
    Write-Error "Failed to query WSL home directory. Check 'wsl -l -v'."
}
$targetPath = "$wslHome/$FolderName"

# Resolve distro name for the VS Code --remote hint
$distroHint = $Distro
if (-not $distroHint) {
    $distroHint = (& wsl @wslArgs sh -c 'printf %s "$WSL_DISTRO_NAME"').Trim()
}
if (-not $distroHint) { $distroHint = "Ubuntu-24.04" }

Write-Host "Syncing $wslSrcPath -> WSL2 ($distroHint): $targetPath ..." -ForegroundColor Cyan

& wsl @wslArgs mkdir -p "$targetPath"
if ($LASTEXITCODE -ne 0) { Write-Error "mkdir -p $targetPath failed." }

& wsl @wslArgs rsync -av --exclude ".git" --exclude "src/" --exclude "logs/" --exclude "pcaps/" "$wslSrcPath/" "$targetPath/"
if ($LASTEXITCODE -ne 0) { Write-Error "rsync failed (ensure rsync is installed in WSL: sudo apt install -y rsync)." }

& wsl @wslArgs sh -c "find '$targetPath' -type f \( -name '*.sh' -o -name 'Makefile' -o -name '*.yml' -o -name '*.yaml' -o -name '*.conf' \) -exec sed -i 's/\r$//' {} +"
& wsl @wslArgs sh -c "chmod +x '$targetPath'/scripts/*.sh '$targetPath'/docker/*/entrypoint.sh '$targetPath'/docker/*/build-and-run.sh 2>/dev/null || true"

Write-Host "`nSynced workspace successfully to: $targetPath" -ForegroundColor Green
Write-Host "Open in VS Code Remote-WSL with:" -ForegroundColor Yellow
Write-Host "  code --remote wsl+$distroHint $targetPath" -ForegroundColor White
