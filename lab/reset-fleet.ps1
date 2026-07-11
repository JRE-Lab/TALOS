<#
.SYNOPSIS
    Restore every lab VM to the 'pre-demo' checkpoint and wait for WinRM.
    Run on the Hyper-V host as Administrator.
.DESCRIPTION
    The demo superpower - identical takes. Restores the 'pre-demo' checkpoint
    (fleet green at v2.1.3) on each VM named in lab/topology.yaml, starts the
    VM, then blocks until WinRM answers on its lab IP so the next run starts
    from a known-good state.

    Idempotent by construction: restoring the same checkpoint twice lands in
    the same state.
#>
[CmdletBinding()]
param(
    [string]$CheckpointName = 'pre-demo',
    [int]$TimeoutS = 300
)

$ErrorActionPreference = 'Stop'

# Minimal topology read: pull the name/ip pairs out of lab/topology.yaml.
$topologyPath = Join-Path $PSScriptRoot 'topology.yaml'
$raw = Get-Content $topologyPath -Raw
$fleet = [regex]::Matches($raw, '-\s+name:\s*(\S+)\s+ip:\s*(\S+)') | ForEach-Object {
    [pscustomobject]@{ Name = $_.Groups[1].Value; IP = $_.Groups[2].Value }
}
if (-not $fleet) { throw "No hosts parsed from $topologyPath" }

# Restore + start all three first (restores run quickly; boot in parallel).
foreach ($vm in $fleet) {
    Write-Host "Restoring '$CheckpointName' on $($vm.Name)..."
    Restore-VMCheckpoint -VMName $vm.Name -Name $CheckpointName -Confirm:$false
    # No-op (warning only) if the checkpoint was taken while running.
    Start-VM -Name $vm.Name -ErrorAction SilentlyContinue
}

# Then wait for WinRM on each - the fleet is "back" when it answers.
foreach ($vm in $fleet) {
    Write-Host "Waiting for WinRM on $($vm.Name) ($($vm.IP))..."
    $deadline = (Get-Date).AddSeconds($TimeoutS)
    $up = $false
    while ((Get-Date) -lt $deadline) {
        if (Test-WSMan -ComputerName $vm.IP -ErrorAction SilentlyContinue) {
            $up = $true
            break
        }
        Start-Sleep -Seconds 3
    }
    if (-not $up) { throw "$($vm.Name): WinRM did not answer within ${TimeoutS}s" }
    Write-Host "  $($vm.Name) is answering WinRM."
}

Write-Host "reset-fleet complete - fleet restored to '$CheckpointName'."
