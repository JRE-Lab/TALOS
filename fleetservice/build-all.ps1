# build-all.ps1 - publish all FleetService demo builds (TALOS_BUILD section 4.2, M1 plan Task 13).
#
# Produces, idempotently (safe to re-run; output dirs are overwritten):
#   dist/v2.1.3/FleetService.exe   RegressionAfterS=0   (current good)
#   dist/v2.1.4/FleetService.exe   RegressionAfterS=0   (Scenario 1 target)
#   dist/v2.1.5/FleetService.exe   RegressionAfterS=45  (seeded regression)
#   dist/v2.1.6/FleetService.exe   RegressionAfterS=0   (the one-line fix)
#
# Usage:  powershell -NoProfile -File fleetservice\build-all.ps1

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
$project = Join-Path $root 'FleetService\FleetService.csproj'
$dist = Join-Path $root 'dist'

if (-not (Test-Path $project)) { throw "project not found: $project" }
New-Item -ItemType Directory -Force -Path $dist | Out-Null

$builds = @(
    [pscustomobject]@{ Version = '2.1.3'; RegressionAfterS = 0 },
    [pscustomobject]@{ Version = '2.1.4'; RegressionAfterS = 0 },
    [pscustomobject]@{ Version = '2.1.5'; RegressionAfterS = 45 },
    [pscustomobject]@{ Version = '2.1.6'; RegressionAfterS = 0 }
)

$results = foreach ($b in $builds) {
    $out = Join-Path $dist "v$($b.Version)"
    Write-Host ""
    Write-Host "=== Publishing FleetService v$($b.Version) (RegressionAfterS=$($b.RegressionAfterS)) ===" -ForegroundColor Cyan

    # Out-Host: display publish output without it leaking into $results.
    dotnet publish $project `
        -c Release -f net8.0 -r win-x64 --self-contained `
        -p:PublishSingleFile=true `
        -p:Version=$($b.Version) `
        -p:RegressionAfterS=$($b.RegressionAfterS) `
        -o $out `
        --nologo | Out-Host

    if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed for v$($b.Version) (exit $LASTEXITCODE)" }

    $exe = Join-Path $out 'FleetService.exe'
    if (-not (Test-Path $exe)) { throw "expected output missing: $exe" }

    # The single-file exe is the whole deliverable. Drop publish stragglers the
    # Web SDK emits (IIS in-process shim, static-web-assets manifest) - we host
    # on Kestrel under sc.exe, never IIS, and serve no static assets.
    Get-ChildItem $out -File | Where-Object Name -ne 'FleetService.exe' |
        Remove-Item -Force -Confirm:$false

    [pscustomobject]@{
        Version          = $b.Version
        RegressionAfterS = $b.RegressionAfterS
        Exe              = $exe
        SizeMB           = [math]::Round((Get-Item $exe).Length / 1MB, 1)
    }
}

Write-Host ""
Write-Host "=== All builds published ===" -ForegroundColor Green
foreach ($r in $results) {
    Write-Host ("v{0}  regression={1,-3} {2,7} MB  -> {3}" -f $r.Version, $r.RegressionAfterS, $r.SizeMB, $r.Exe)
}
