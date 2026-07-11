#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Build the TALOS fleet VMs fully hands-off by applying the Windows image
    directly to each VHDX (DISM) with the answer file baked in. Run as
    Administrator AFTER nat-setup.ps1. No install media, no boot prompt.
.DESCRIPTION
    For each host in lab/topology.yaml this script:
      1. renders lab/autounattend.template.xml (computer name + lab password
         from ../.env) into lab/work/,
      2. creates a dynamic VHDX, partitions it GPT/UEFI (ESP + MSR + Windows),
      3. applies Windows Server 2022 Standard Core (image index 1) from the
         eval ISO's install.wim with Expand-WindowsImage,
      4. writes UEFI boot files with bcdboot and drops the answer file at
         \Windows\Panther\unattend.xml so first boot runs specialize + OOBE
         automatically (hostname, Administrator password, auto-logon, the
         FirstLogonCommands readiness marker),
      5. creates a Gen2 VM bound to that VHDX (no DVD) and starts it.

    Because the OS is applied offline and OOBE is unattended, the VM boots
    straight to a logged-on state with ZERO console interaction. When
    C:\talos-base-ready.txt exists in each guest, run lab\setup-fleet.ps1.

    Re-run safe: refuses to clobber an existing VM; rebuilds a stale VHDX.
.EXAMPLE
    .\build-fleet-vms.ps1 -Names TALOS-CANARY    # validate on the canary first
    .\build-fleet-vms.ps1                        # all topology hosts
#>
[CmdletBinding()]
param(
    [string]$IsoPath     = "$env:USERPROFILE\Downloads\SERVER_EVAL_x64FRE_en-us.iso",
    [string]$VmRoot      = 'C:\HyperV\TALOS',
    [string]$SwitchName  = 'TALOS',
    [string[]]$Names,
    [int]$ImageIndex     = 1,           # 1 = Server 2022 Standard Eval (Core)
    [int64]$DiskBytes    = 60GB,
    [int64]$StartupBytes = 2GB,
    [int64]$MinBytes     = 1GB,
    [int64]$MaxBytes     = 4GB
)
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path $PSScriptRoot -Parent
$workDir  = Join-Path $PSScriptRoot 'work'
New-Item -ItemType Directory -Force $workDir | Out-Null
New-Item -ItemType Directory -Force (Join-Path $VmRoot 'disks') | Out-Null

if (-not (Test-Path $IsoPath)) { throw "Install ISO not found: $IsoPath" }
if (-not (Get-VMSwitch -Name $SwitchName -ErrorAction SilentlyContinue)) {
    throw "Switch '$SwitchName' not found - run lab\nat-setup.ps1 first."
}

# lab Administrator password from .env (never hardcoded)
$envPath = Join-Path $repoRoot '.env'
if (-not (Test-Path $envPath)) { throw ".env not found at $envPath" }
$pass = (Get-Content $envPath | Where-Object { $_ -match '^\s*TALOS_FLEET_PASS\s*=' } |
         Select-Object -First 1) -replace '^\s*TALOS_FLEET_PASS\s*=\s*', ''
if ([string]::IsNullOrWhiteSpace($pass)) { throw 'TALOS_FLEET_PASS is empty in .env' }

# topology host names
$topoRaw  = Get-Content (Join-Path $PSScriptRoot 'topology.yaml') -Raw
$allNames = [regex]::Matches($topoRaw, '-\s+name:\s*(\S+)') | ForEach-Object { $_.Groups[1].Value }
if (-not $allNames) { throw 'No host names parsed from topology.yaml' }
$targets = if ($Names) { $allNames | Where-Object { $_ -in $Names } } else { $allNames }
if (-not $targets) { throw "None of -Names matched topology hosts: $($allNames -join ', ')" }

function Get-FreeDriveLetter([string[]]$exclude) {
    $used = @((Get-PSDrive -PSProvider FileSystem).Name) + @($exclude)
    foreach ($i in 90..68) {                 # Z..D, prefer high letters
        $L = [string][char]$i
        if ($used -notcontains $L) { return $L }
    }
    throw 'no free drive letter available'
}

# Mount the install ISO once; reuse install.wim for every VM.
$isoVol = (Mount-DiskImage -ImagePath $IsoPath -PassThru | Get-Volume).DriveLetter
$wim = "${isoVol}:\sources\install.wim"
if (-not (Test-Path $wim)) { Dismount-DiskImage -ImagePath $IsoPath | Out-Null; throw "install.wim not found at $wim" }
$template = Get-Content (Join-Path $PSScriptRoot 'autounattend.template.xml') -Raw

try {
    foreach ($name in $targets) {
        Write-Host "=== $name ===" -ForegroundColor Cyan
        if (Get-VM -Name $name -ErrorAction SilentlyContinue) {
            Write-Host "  VM '$name' already exists - skipping (delete it to rebuild)."; continue
        }

        # 1. render answer file
        $xml = $template.Replace('{{COMPUTERNAME}}', $name).Replace('{{ADMIN_PASSWORD}}', $pass)
        $xmlPath = Join-Path $workDir "autounattend.$name.xml"
        Set-Content -Path $xmlPath -Value $xml -Encoding UTF8
        if ((Get-Item $xmlPath).Length -lt 500) { throw "rendered answer file looks empty: $xmlPath" }

        # 2. fresh VHDX
        $vhd = Join-Path $VmRoot "disks\$name.vhdx"
        if (Test-Path $vhd) { Remove-Item $vhd -Force }
        New-VHD -Path $vhd -SizeBytes $DiskBytes -Dynamic | Out-Null

        $espLetter = $null; $winLetter = $null
        try {
            $diskNum = (Mount-VHD -Path $vhd -Passthru | Get-Disk).Number
            Initialize-Disk -Number $diskNum -PartitionStyle GPT -Confirm:$false | Out-Null

            # EFI System Partition (FAT32)
            $espPart = New-Partition -DiskNumber $diskNum -Size 260MB -GptType '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}'
            Format-Volume -Partition $espPart -FileSystem FAT32 -NewFileSystemLabel 'System' -Confirm:$false | Out-Null
            $espLetter = Get-FreeDriveLetter
            $espPart | Set-Partition -NewDriveLetter ([char]$espLetter)

            # Microsoft Reserved (no format, no letter)
            New-Partition -DiskNumber $diskNum -Size 16MB -GptType '{e3c9e316-0b5c-4db8-817d-f92df00215ae}' | Out-Null

            # Windows (NTFS, rest of disk)
            $winPart = New-Partition -DiskNumber $diskNum -UseMaximumSize -GptType '{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}'
            Format-Volume -Partition $winPart -FileSystem NTFS -NewFileSystemLabel 'Windows' -Confirm:$false | Out-Null
            $winLetter = Get-FreeDriveLetter -exclude @($espLetter)
            $winPart | Set-Partition -NewDriveLetter ([char]$winLetter)

            # 3. apply the OS image (a few minutes)
            Write-Host "  applying image index $ImageIndex to ${winLetter}: ..."
            Expand-WindowsImage -ImagePath $wim -Index $ImageIndex -ApplyPath "${winLetter}:\" | Out-Null

            # 4. UEFI boot files + baked answer file. Use the GUEST image's own
            #    bcdboot.exe, not the host's: a newer host bcdboot (Win11) against
            #    an older Server 2022 image fails with exit 193 "Failure when
            #    attempting to copy boot files." The image's bcdboot matches.
            & "${winLetter}:\Windows\System32\bcdboot.exe" "${winLetter}:\Windows" /s "${espLetter}:" /f UEFI | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "bcdboot failed (exit $LASTEXITCODE) for $name" }
            $panther = "${winLetter}:\Windows\Panther"
            New-Item -ItemType Directory -Force $panther | Out-Null
            Copy-Item $xmlPath (Join-Path $panther 'unattend.xml') -Force
            Write-Host "  image applied, boot files written, answer file staged."
        }
        finally {
            Dismount-VHD -Path $vhd -ErrorAction SilentlyContinue
        }

        # 5. Gen2 VM bound to the ready-to-boot VHDX (no DVD)
        New-VM -Name $name -Generation 2 -MemoryStartupBytes $StartupBytes -VHDPath $vhd `
            -SwitchName $SwitchName -Path $VmRoot | Out-Null
        Set-VM -Name $name -ProcessorCount 2 -AutomaticCheckpointsEnabled $false
        Set-VMMemory -VMName $name -DynamicMemoryEnabled $true `
            -StartupBytes $StartupBytes -MinimumBytes $MinBytes -MaximumBytes $MaxBytes
        $hdd = Get-VMHardDiskDrive -VMName $name
        Set-VMFirmware -VMName $name -FirstBootDevice $hdd
        # Server 2022 is signed for the default secure-boot template.

        Start-VM -Name $name
        Write-Host "  started - boots straight into unattended OOBE (no keypress)." -ForegroundColor Green
    }
}
finally {
    Dismount-DiskImage -ImagePath $IsoPath | Out-Null
}

Write-Host ''
Write-Host "Done. VMs install OOBE hands-off (~3-6 min each)." -ForegroundColor Green
Write-Host "When C:\talos-base-ready.txt exists in each, run: lab\setup-fleet.ps1"
