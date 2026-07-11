<#
.SYNOPSIS
    One-command demo launcher for recording. Resets the fleet, opens the war-room
    dashboard in the browser, and runs a scenario with the live UI.
.DESCRIPTION
    Each take is one line (or a desktop shortcut). It:
      1. loads the lab creds from .env,
      2. resets the fleet to the v2.1.3 baseline (elevated; -NoReset to skip),
      3. opens http://127.0.0.1:8765 once the run's server is up,
      4. runs the scenario with --ui (and --auto-approve unless -Approve).
    Scenarios: s1 (clean rollout), s2 (Critic blocks an urgent plan citing the
    HA pair), s2n (SAME directive against a no-HA topology -> Critic approves:
    the evidence-contrast that proves it reasons), s3 (regression ->
    auto-rollback), s3c (regression -> auto-rollback -> diagnose -> auto-heal
    to v2.1.6 = the full "pop").
.EXAMPLE
    .\demo.ps1 s3c            # the headline auto-heal demo, hands-off
    .\demo.ps1 s1 -Approve    # clean rollout; YOU click Approve on camera
    .\demo.ps1 s2             # the Critic-blocks moment (HA pair tagged)
    .\demo.ps1 s2n            # same directive, no HA tag -> Critic approves (contrast)
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][ValidateSet('s1', 's2', 's2n', 's3', 's3c')][string]$Scenario = 's3c',
    [switch]$NoReset,
    [switch]$Approve   # leave the human approval gate IN (you click Approve in the dashboard)
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo

$directive = @{
    s1  = 'demo/directives/s1.yaml'
    s2  = 'demo/directives/s2_urgent.yaml'
    s2n = 'demo/directives/s2_urgent.yaml'   # SAME directive as s2; only the topology differs
    s3  = 'demo/directives/s3.yaml'
    s3c = 'demo/directives/s3c.yaml'
}[$Scenario]

# s2n runs the identical urgent directive against a fleet WITHOUT the HA-pair tag,
# so the Critic has no high-availability topology key to cite and approves - the
# evidence-contrast to s2 (which blocks). Everything else uses the default topology.
$topology = @{ s2n = 'lab/topology-noha.yaml' }[$Scenario]
if (-not $topology) { $topology = 'lab/topology.yaml' }

# lab creds from .env (pypsrp/WinRM; the run itself needs no admin)
Get-Content (Join-Path $repo '.env') | Where-Object { $_ -match '^TALOS_FLEET_(USER|PASS)=' } |
    ForEach-Object { $k, $v = $_ -split '=', 2; Set-Item "env:$k" $v }

# free a stale dashboard port if one is lingering
$owner = (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue).OwningProcess
if ($owner) { Stop-Process -Id $owner -Force -ErrorAction SilentlyContinue }

if (-not $NoReset) {
    Write-Host "Resetting fleet to v2.1.3 baseline (elevated)..." -ForegroundColor Cyan
    Start-Process powershell -Verb RunAs -Wait -ArgumentList `
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'reset-fleet.ps1')
}

# open the dashboard shortly after the run's server binds
Start-Job { Start-Sleep -Seconds 4; Start-Process 'http://127.0.0.1:8765' } | Out-Null

Write-Host "Launching $Scenario (topology: $topology) - dashboard: http://127.0.0.1:8765" -ForegroundColor Green
$runArgs = @('run', $directive, '--ui', '--topology', $topology)
if (-not $Approve) { $runArgs += '--auto-approve' }
uv run talos @runArgs
