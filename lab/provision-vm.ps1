<#
.SYNOPSIS
    Provision one TALOS lab VM. Run INSIDE the VM as Administrator.
.DESCRIPTION
    Renames the computer, sets static networking on the lab subnet, enables
    WinRM for workgroup use (NTLM/Basic - TALOS_BUILD.md section 4.4), opens
    firewall ports 5985 (WinRM) and 8080 (FleetService) to the lab subnet
    only, creates the FleetService event-log source and install dir, and
    registers the FleetService Windows service.

    Idempotent: safe to re-run. Reboot after the first run so the rename
    takes effect.
.EXAMPLE
    .\provision-vm.ps1 -Name TALOS-CANARY -IP 192.168.66.10
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(Mandatory = $true)][string]$IP,
    [string]$Gateway = '192.168.66.1',
    [string]$Dns = '192.168.66.1',
    [int]$PrefixLength = 24,
    [string]$Subnet = '192.168.66.0/24',
    [string]$ServiceName = 'FleetService',
    [string]$InstallDir = 'C:\FleetService'
)

$ErrorActionPreference = 'Stop'

# 1. Computer name (a reboot is required for the rename to stick; this
#    script deliberately does not reboot for you).
if ($env:COMPUTERNAME -ne $Name) {
    Rename-Computer -NewName $Name -Force
    Write-Host "Renamed to '$Name' - reboot required."
}
else {
    Write-Host "Computer already named '$Name' - skipping rename."
}

# 2. Static IP / gateway / DNS on the first connected Ethernet adapter.
$adapter = Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | Select-Object -First 1
if (-not $adapter) { throw 'No connected network adapter found.' }
if (-not (Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress $IP -ErrorAction SilentlyContinue)) {
    # Drop any DHCP/APIPA v4 config first so the static address is authoritative.
    Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
    Get-NetRoute -InterfaceIndex $adapter.ifIndex -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
    New-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress $IP `
        -PrefixLength $PrefixLength -DefaultGateway $Gateway | Out-Null
    Write-Host "Static IP $IP/$PrefixLength set (gateway $Gateway)."
}
else {
    Write-Host "IP $IP already assigned - skipping."
}
Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses $Dns
Write-Host "DNS set to $Dns."

# 3. WinRM for workgroup (TALOS_BUILD.md section 4.4): PSRemoting on,
#    NTLM (Negotiate) and Basic auth allowed. No CredSSP - host->VM only,
#    no second hop.
Enable-PSRemoting -Force -SkipNetworkProfileCheck
Set-Item WSMan:\localhost\Service\Auth\Basic -Value $true
Set-Item WSMan:\localhost\Service\Auth\Negotiate -Value $true
Write-Host 'WinRM enabled (NTLM + Basic).'

# 4. Firewall: WinRM 5985 + FleetService 8080, lab subnet only.
$rules = @(
    @{ Name = 'TALOS-WinRM-5985'; Port = 5985 },
    @{ Name = 'TALOS-FleetService-8080'; Port = 8080 }
)
foreach ($rule in $rules) {
    if (-not (Get-NetFirewallRule -Name $rule.Name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -Name $rule.Name -DisplayName $rule.Name -Direction Inbound `
            -Protocol TCP -LocalPort $rule.Port -RemoteAddress $Subnet -Action Allow | Out-Null
        Write-Host "Firewall rule '$($rule.Name)' created."
    }
    else {
        Write-Host "Firewall rule '$($rule.Name)' already exists - skipping."
    }
}

# 5. Event-log source FleetService writes its heartbeat/version lines to.
if (-not [System.Diagnostics.EventLog]::SourceExists($ServiceName)) {
    New-EventLog -LogName Application -Source $ServiceName
    Write-Host "Event-log source '$ServiceName' created."
}
else {
    Write-Host "Event-log source '$ServiceName' already exists - skipping."
}

# 6. Install dir (stage-builds.ps1 fills dist\ later).
if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Path $InstallDir | Out-Null
    Write-Host "Created $InstallDir."
}
else {
    Write-Host "$InstallDir already exists - skipping."
}

# 7. Register the service. The exe lands later via stage-builds.ps1; the
#    service definition can exist before the binary does.
if (-not (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue)) {
    sc.exe create $ServiceName binPath= "$InstallDir\$ServiceName.exe" start= auto | Out-Null
    Write-Host "Service '$ServiceName' registered."
}
else {
    Write-Host "Service '$ServiceName' already registered - skipping."
}

Write-Host "provision-vm complete for '$Name' ($IP). Reboot if the rename was new."
