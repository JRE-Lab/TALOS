<#
.SYNOPSIS
    Copy all FleetService dist builds to every lab VM and deploy v2.1.3 live.
    Run on the Hyper-V host after provision-vm.ps1 has run in each VM.
.DESCRIPTION
    For each host in lab/topology.yaml: open a WinRM session (lab-only creds
    from TALOS_FLEET_USER / TALOS_FLEET_PASS), mirror fleetservice\dist\v*
    into C:\FleetService\dist\, then copy the baseline build over the live
    exe and start the service. Deploys at demo time are just this last step
    with a different version - one code path (src/talos/tools/deploy.py).

    Idempotent: re-copying and re-deploying the baseline is harmless.
#>
[CmdletBinding()]
param(
    [string]$BaselineVersion = '2.1.3',
    [string]$ServiceName = 'FleetService',
    [string]$InstallDir = 'C:\FleetService'
)

$ErrorActionPreference = 'Stop'

# Lab-only creds come from the environment - never hardcoded, never logged
# (TALOS_BUILD.md section 4.4).
if (-not $env:TALOS_FLEET_USER -or -not $env:TALOS_FLEET_PASS) {
    throw 'Set TALOS_FLEET_USER and TALOS_FLEET_PASS (lab-only credentials) before running.'
}
$secure = ConvertTo-SecureString $env:TALOS_FLEET_PASS -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential($env:TALOS_FLEET_USER, $secure)

# Minimal topology read: pull the name/ip pairs out of lab/topology.yaml.
$topologyPath = Join-Path $PSScriptRoot 'topology.yaml'
$raw = Get-Content $topologyPath -Raw
$fleet = [regex]::Matches($raw, '-\s+name:\s*(\S+)\s+ip:\s*(\S+)') | ForEach-Object {
    [pscustomobject]@{ Name = $_.Groups[1].Value; IP = $_.Groups[2].Value }
}
if (-not $fleet) { throw "No hosts parsed from $topologyPath" }

$distRoot = Join-Path (Split-Path $PSScriptRoot -Parent) 'fleetservice\dist'
if (-not (Test-Path $distRoot)) {
    throw "dist not found: $distRoot (run fleetservice\build-all.ps1 first)"
}

foreach ($vm in $fleet) {
    Write-Host "=== $($vm.Name) ($($vm.IP)) ==="
    $session = New-PSSession -ComputerName $vm.IP -Credential $cred
    try {
        # Ensure C:\FleetService\dist exists, then mirror the staged builds
        # into it (Copy-Item -ToSession into an existing dir, so copy the
        # *contents* of dist, not the dist folder itself - idempotent).
        Invoke-Command -Session $session -ScriptBlock {
            param($InstallDir)
            New-Item -ItemType Directory -Path (Join-Path $InstallDir 'dist') -Force | Out-Null
        } -ArgumentList $InstallDir
        Copy-Item -Path (Join-Path $distRoot '*') -Destination (Join-Path $InstallDir 'dist') `
            -ToSession $session -Recurse -Force
        Write-Host '  staged builds copied.'

        # Deploy the baseline as the live exe and start the service.
        # Explicit param() + -ArgumentList: no implicit variable capture in
        # remoted scriptblocks (the FSToolkit regression class, BUILD 4.4).
        Invoke-Command -Session $session -ScriptBlock {
            param($ServiceName, $Version, $InstallDir)
            $staged = Join-Path $InstallDir "dist\v$Version\$ServiceName.exe"
            if (-not (Test-Path $staged)) { throw "staged build not found: $staged" }
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
            Copy-Item $staged (Join-Path $InstallDir "$ServiceName.exe") -Force
            Start-Service -Name $ServiceName
        } -ArgumentList $ServiceName, $BaselineVersion, $InstallDir
        Write-Host "  v$BaselineVersion live, service started."
    }
    finally {
        Remove-PSSession $session
    }
}

Write-Host 'stage-builds complete.'
