<#
.SYNOPSIS
    One-time host networking setup for the TALOS lab. Run on the Hyper-V host
    as Administrator.
.DESCRIPTION
    Creates the internal Hyper-V switch the lab VMs attach to, assigns the
    host-side gateway vNIC (192.168.66.1/24), creates the NAT so VMs get
    egress, and trusts the lab subnet for WinRM client connections
    (workgroup, no domain - TALOS_BUILD.md section 4.4).

    Idempotent: safe to re-run; pieces that already exist are left alone.
#>
[CmdletBinding()]
param(
    [string]$SwitchName = 'TALOS',
    [string]$NatName = 'TALOSNat',
    [string]$HostIP = '192.168.66.1',
    [int]$PrefixLength = 24,
    [string]$Subnet = '192.168.66.0/24',
    [string]$TrustedHosts = '192.168.66.*'
)

$ErrorActionPreference = 'Stop'

# 1. Internal vSwitch - host and VMs share it; the NAT below provides egress.
if (-not (Get-VMSwitch -Name $SwitchName -ErrorAction SilentlyContinue)) {
    New-VMSwitch -Name $SwitchName -SwitchType Internal | Out-Null
    Write-Host "Created internal switch '$SwitchName'."
}
else {
    Write-Host "Switch '$SwitchName' already exists - skipping."
}

# 2. Host vNIC gets the gateway address the VMs point at.
#    Creating an internal switch triggers ASYNCHRONOUS creation of the host
#    vNIC; it is not always enumerable the instant New-VMSwitch returns. Poll
#    for it (rather than hard-failing under ErrorActionPreference=Stop on a
#    transient enumeration miss) before using its ifIndex below.
$adapter = $null
$adapterDeadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $adapterDeadline) {
    $adapter = Get-NetAdapter -Name "vEthernet ($SwitchName)" -ErrorAction SilentlyContinue
    if ($adapter) { break }
    Start-Sleep -Seconds 1
}
if (-not $adapter) { throw "Host vNIC 'vEthernet ($SwitchName)' did not appear within 30s of switch creation." }
if (-not (Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress $HostIP -ErrorAction SilentlyContinue)) {
    New-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress $HostIP -PrefixLength $PrefixLength | Out-Null
    Write-Host "Assigned $HostIP/$PrefixLength to 'vEthernet ($SwitchName)'."
}
else {
    Write-Host "Host vNIC already has $HostIP - skipping."
}

# 3. NAT for the lab subnet (VM internet egress; host->VM traffic works without it).
if (-not (Get-NetNat -Name $NatName -ErrorAction SilentlyContinue)) {
    New-NetNat -Name $NatName -InternalIPInterfaceAddressPrefix $Subnet | Out-Null
    Write-Host "Created NAT '$NatName' for $Subnet."
}
else {
    Write-Host "NAT '$NatName' already exists - skipping."
}

# 4. Workgroup WinRM client config so native remoting (Enter-PSSession /
#    stage-builds.ps1) trusts the lab subnet (no domain => negotiate to
#    untrusted hosts - TALOS_BUILD.md section 4.4). The WSMan: drive needs the
#    WinRM service RUNNING, which is Stopped by default on a Windows 11 client;
#    start it first or Set-Item throws "Cannot find path ...TrustedHosts".
#    NOTE: pypsrp (the TALOS demo transport) has its own client and does NOT use
#    this - it's here for native remoting + debugging convenience.
if ((Get-Service WinRM).Status -ne 'Running') {
    Set-Service WinRM -StartupType Automatic
    Start-Service WinRM
    Write-Host 'Started WinRM client service (was Stopped).'
}
Set-Item WSMan:\localhost\Client\TrustedHosts -Value $TrustedHosts -Force
Write-Host "WinRM TrustedHosts set to '$TrustedHosts'."

Write-Host 'nat-setup complete.'
