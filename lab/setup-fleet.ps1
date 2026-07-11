#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Provision the freshly-installed TALOS fleet from the host over PowerShell
    Direct (no network dependency), stage FleetService, and checkpoint.
    Run as Administrator after build-fleet-vms.ps1, once each VM has finished
    its unattended install (C:\talos-base-ready.txt present).
.DESCRIPTION
    Per host in lab/topology.yaml:
      1. wait for PowerShell Direct + the readiness marker,
      2. run lab/provision-vm.ps1 inside the guest via PS Direct (hostname,
         static IP, WinRM, firewall, event-log source, install dir, service),
      3. reboot and wait,
      4. copy fleetservice/dist into the guest and deploy v2.1.3 live,
      5. verify /health 200 from the host, then create the 'pre-demo' checkpoint.
    PS Direct authenticates with the lab Administrator creds from ../.env; those
    are also exported so a subsequent `uv run talos verify-lab` (WinRM path) works.
#>
[CmdletBinding()]
param(
    [string[]]$Names,                          # subset; default = all topology hosts
    [string]$BaselineVersion = '2.1.3',
    [string]$ServiceName = 'FleetService',
    [string]$InstallDir = 'C:\FleetService',
    [int]$ReadyTimeoutSec = 1800
)
$ErrorActionPreference = 'Stop'
Start-Transcript -Path (Join-Path $env:TEMP 'talos-setup-fleet.log') -Force | Out-Null
trap { Write-Host "ERROR: $($_ | Out-String)"; Stop-Transcript | Out-Null; break }

$repoRoot = Split-Path $PSScriptRoot -Parent
$distRoot = Join-Path $repoRoot 'fleetservice\dist'
if (-not (Test-Path $distRoot)) { throw "dist not found: $distRoot (run fleetservice\build-all.ps1)" }

# --- creds from .env (and export for the later WinRM verify) ---
$envPath = Join-Path $repoRoot '.env'
function Get-EnvValue([string]$key) {
    ((Get-Content $envPath | Where-Object { $_ -match "^\s*$key\s*=" } | Select-Object -First 1) `
        -replace "^\s*$key\s*=\s*", '').Trim()
}
$user = Get-EnvValue 'TALOS_FLEET_USER'
$pass = Get-EnvValue 'TALOS_FLEET_PASS'
if (-not $user -or -not $pass) { throw 'TALOS_FLEET_USER / TALOS_FLEET_PASS missing in .env' }
$env:TALOS_FLEET_USER = $user
$env:TALOS_FLEET_PASS = $pass
$cred = New-Object System.Management.Automation.PSCredential(
    $user, (ConvertTo-SecureString $pass -AsPlainText -Force))

# --- topology name/ip pairs ---
$topoRaw = Get-Content (Join-Path $PSScriptRoot 'topology.yaml') -Raw
$fleet = [regex]::Matches($topoRaw, '-\s+name:\s*(\S+)\s+ip:\s*(\S+)') | ForEach-Object {
    [pscustomobject]@{ Name = $_.Groups[1].Value; IP = $_.Groups[2].Value }
}
if ($Names) { $fleet = $fleet | Where-Object { $_.Name -in $Names } }
if (-not $fleet) { throw 'No matching hosts in topology.yaml' }

function Wait-PSDirect([string]$vm, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $ok = Invoke-Command -VMName $vm -Credential $cred -ErrorAction Stop -ScriptBlock {
                Test-Path 'C:\talos-base-ready.txt'
            }
            if ($ok) { return $true }
        } catch { Start-Sleep -Seconds 10; continue }
        Start-Sleep -Seconds 10
    }
    return $false
}

function Wait-PSDirectAlive([string]$vm, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-Command -VMName $vm -Credential $cred -ErrorAction Stop -ScriptBlock { $true } | Out-Null
            return $true
        } catch { Start-Sleep -Seconds 8 }
    }
    return $false
}

# Wait until PS Direct FAILS, i.e. the guest has actually gone down for reboot.
# Needs N consecutive failures so a single transient blip mid-shutdown doesn't
# count; this guards against the reconnect race where a probe hits the OLD,
# still-running instance right after -Force and returns true prematurely.
function Wait-PSDirectDown([string]$vm, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    $consecutiveFails = 0
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-Command -VMName $vm -Credential $cred -ErrorAction Stop -ScriptBlock { $true } | Out-Null
            $consecutiveFails = 0
        } catch {
            $consecutiveFails++
            if ($consecutiveFails -ge 2) { return $true }
        }
        Start-Sleep -Seconds 3
    }
    return $false
}

$provisionScript = Join-Path $PSScriptRoot 'provision-vm.ps1'

foreach ($vm in $fleet) {
    Write-Host "=== $($vm.Name) ($($vm.IP)) ===" -ForegroundColor Cyan

    Write-Host '  waiting for unattended install to finish (PS Direct + ready marker)...'
    if (-not (Wait-PSDirect $vm.Name $ReadyTimeoutSec)) {
        throw "$($vm.Name): not ready within $ReadyTimeoutSec s (install stuck? check the VM console)"
    }

    Write-Host '  provisioning over PS Direct (hostname, IP, WinRM, firewall, service)...'
    Invoke-Command -VMName $vm.Name -Credential $cred -FilePath $provisionScript `
        -ArgumentList $vm.Name, $vm.IP

    # No reboot needed: the answer file's specialize pass already set the hostname
    # during OOBE (provision-vm skips the rename), and static IP / WinRM / firewall /
    # service registration all take effect without one. (The earlier reboot +
    # down-then-up wait was a holdover from the install-media flow where provision
    # renamed the box; on a fast Server Core reboot Wait-PSDirectDown never saw two
    # consecutive PS Direct failures and timed out before staging.)

    Write-Host '  staging FleetService builds + deploying baseline...'
    $session = New-PSSession -VMName $vm.Name -Credential $cred
    try {
        Invoke-Command -Session $session -ArgumentList $InstallDir -ScriptBlock {
            param($InstallDir)
            New-Item -ItemType Directory -Force (Join-Path $InstallDir 'dist') | Out-Null
        }
        Copy-Item -Path (Join-Path $distRoot '*') -Destination (Join-Path $InstallDir 'dist') `
            -ToSession $session -Recurse -Force
        Invoke-Command -Session $session -ArgumentList $ServiceName, $BaselineVersion, $InstallDir -ScriptBlock {
            param($ServiceName, $Version, $InstallDir)
            $staged = Join-Path $InstallDir "dist\v$Version\$ServiceName.exe"
            if (-not (Test-Path $staged)) { throw "staged build not found: $staged" }
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
            Copy-Item $staged (Join-Path $InstallDir "$ServiceName.exe") -Force
            Start-Service -Name $ServiceName
        }
    } finally {
        Remove-PSSession $session
    }

    Write-Host '  verifying /health from host...'
    $healthy = $false
    foreach ($attempt in 1..12) {
        try {
            $r = Invoke-WebRequest -Uri "http://$($vm.IP):8080/health" -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { $healthy = $true; break }
        } catch { Start-Sleep -Seconds 5 }
    }
    if ($healthy) {
        Write-Host "  $($vm.Name) healthy at v$BaselineVersion." -ForegroundColor Green
    } else {
        Write-Warning "  $($vm.Name): /health not 200 yet - check WinRM/firewall before checkpointing."
    }

    Write-Host '  creating pre-demo checkpoint (replacing any existing one)...'
    if (Get-VMSnapshot -VMName $vm.Name -Name 'pre-demo' -ErrorAction SilentlyContinue) {
        Remove-VMSnapshot -VMName $vm.Name -Name 'pre-demo' -Confirm:$false
    }
    Checkpoint-VM -Name $vm.Name -SnapshotName 'pre-demo'
    Write-Host "  checkpoint 'pre-demo' created." -ForegroundColor Green
}

Write-Host ''
Write-Host 'setup-fleet complete. Next: from the repo (non-elevated is fine):' -ForegroundColor Green
Write-Host '  uv run talos verify-lab        # proves the WinRM/pypsrp demo path'
Write-Host '  uv run talos run demo/directives/s1.yaml'
Stop-Transcript | Out-Null
