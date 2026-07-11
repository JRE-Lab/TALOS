# TALOS Lab — 3-VM Hyper-V fleet

Fleet, IPs, and rings live in `topology.yaml` (the single source of truth the
agent, the dashboard, and these scripts all read).

| VM | Ring | IP | Specs |
|---|---|---|---|
| `TALOS-CANARY` | canary | 192.168.66.10 | 2 vCPU / 2GB |
| `TALOS-R1A` | ring1 (HA pair w/ R1B) | 192.168.66.11 | 2 vCPU / 2GB |
| `TALOS-R1B` | ring1 (HA pair w/ R1A) | 192.168.66.12 | 2 vCPU / 2GB |

## 1. Base VM (once)

1. Download the Windows Server 2022 **eval ISO** (free, 180-day). Win11 Pro
   eval also works; Server is lighter headless.
2. Create one base VM in Hyper-V Manager (Gen 2, 2 vCPU / 2GB, dynamic VHDX),
   install Windows from the ISO, apply updates, set the local admin password
   to the lab-only credential you will export as `TALOS_FLEET_USER` /
   `TALOS_FLEET_PASS`.
3. Sysprep and shut down:
   `C:\Windows\System32\Sysprep\sysprep.exe /generalize /oobe /shutdown`
4. Mark the base VHDX read-only, then create three **differencing VHDXs**
   from it (one per VM):
   `New-VHD -Path TALOS-CANARY.vhdx -ParentPath base.vhdx -Differencing`
   (repeat for `TALOS-R1A.vhdx`, `TALOS-R1B.vhdx`).

## 2. Host networking (once, admin)

```powershell
.\nat-setup.ps1
```

Internal switch `TALOS`, host vNIC `192.168.66.1/24`, NAT `TALOSNat` for
`192.168.66.0/24`, WinRM `TrustedHosts = 192.168.66.*`.

## 3. Per-VM provisioning (inside each VM, admin)

Create the three VMs from the differencing disks, attach each to the `TALOS`
switch, complete OOBE, then inside each VM:

```powershell
.\provision-vm.ps1 -Name TALOS-CANARY -IP 192.168.66.10
.\provision-vm.ps1 -Name TALOS-R1A    -IP 192.168.66.11
.\provision-vm.ps1 -Name TALOS-R1B    -IP 192.168.66.12
```

Reboot each VM after the first run (computer rename).

## 4. Stage builds (host)

```powershell
$env:TALOS_FLEET_USER = '<lab admin user>'
$env:TALOS_FLEET_PASS = '<lab admin pass>'
.\stage-builds.ps1
```

Copies `fleetservice\dist\v2.1.3 .. v2.1.6` to `C:\FleetService\dist\` on
every VM, deploys v2.1.3 as the live exe, and starts the service. Verify:
`http://192.168.66.10:8080/health` from the host returns 200.

## 5. Checkpoints — the demo superpower

With the fleet green at v2.1.3, create the `pre-demo` checkpoint on all three:

```powershell
'TALOS-CANARY', 'TALOS-R1A', 'TALOS-R1B' | ForEach-Object {
    Checkpoint-VM -Name $_ -SnapshotName pre-demo
}
```

Restore between video takes for identical, repeatable runs:

```powershell
.\reset-fleet.ps1     # or: uv run talos reset
```

## 6. WinRM pitfalls — pay the tax up front (TALOS_BUILD.md §4.4, verbatim)

- Workgroup (no domain): on the **host**, `Set-Item WSMan:\localhost\Client\TrustedHosts -Value "192.168.66.*"`; on VMs, `Enable-PSRemoting -Force`, allow Basic/NTLM, firewall rule for 5985 on the private subnet. Bake into unattend or `lab/provision-vm.ps1`.
- No second hop needed (host → VM only; deploys run local on the VM) → **no CredSSP**. Keep it that way.
- The FSToolkit loopback/proxy-shim regression class: explicit param declaration + `@PSBoundParameters` forwarding in any scriptblock you `Invoke-Command`. Don't rediscover it.
- Credentials: `TALOS_FLEET_USER` / `TALOS_FLEET_PASS` env vars (lab-only creds), loaded via `.env`, never committed, never logged. Audit records log the *action*, never the secret.
