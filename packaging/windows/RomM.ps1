<#
.SYNOPSIS
    Manages the RomM WSL2 distro: install, start, stop, open, status, logs,
    upgrade, uninstall, and enable-lan/disable-lan for access from other devices.

.EXAMPLE
    .\RomM-5.5.2.ps1 install -Library 'D:\Games\ROMs'
    .\RomM-5.5.2.ps1 start
    .\RomM-5.6.0.ps1 upgrade
    .\RomM-5.5.2.ps1 enable-lan
#>
param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet('install', 'start', 'stop', 'restart', 'open', 'status', 'logs', 'upgrade', 'uninstall', 'enable-lan', 'disable-lan')]
    [string]$Command,

    [string]$Rootfs,
    [string]$Library,
    [int]$Port = 8080,
    [switch]$KeepData
)

$ErrorActionPreference = 'Stop'
# Stamped by build-rootfs.sh; each script pairs with the rootfs of the same version.
$RommVersion = 'dev'
# Windows PowerShell 5.1 leaves $PSScriptRoot empty in param() defaults.
if (-not $Rootfs) { $Rootfs = Join-Path $PSScriptRoot "romm-wsl-$RommVersion.tar.gz" }
$Distro = 'RomM'
$DataDir = Join-Path $env:LOCALAPPDATA 'RomM'
$SettingsFile = Join-Path $DataDir 'romm.env'
$LanFile = Join-Path $DataDir 'lan.json'
$WslConfig = Join-Path $env:USERPROFILE '.wslconfig'
# The VM creator id WSL registers its Hyper-V firewall settings under.
$WslVmCreatorId = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
$LanRuleName = 'RomM-LAN'

# Windows PowerShell 5.1 turns a native command's stderr into a terminating
# error under 'Stop', so wsl.exe runs with 'Continue' and callers check $LASTEXITCODE.
function Invoke-Wsl([string[]]$WslArgs) {
    $ErrorActionPreference = 'Continue'
    & wsl.exe @WslArgs
}

function Test-Distro {
    # wsl.exe writes UTF-16 to a redirected stdout.
    $prev = [Console]::OutputEncoding
    [Console]::OutputEncoding = [Text.Encoding]::Unicode
    try { $names = Invoke-Wsl @('--list', '--quiet') 2>$null } finally { [Console]::OutputEncoding = $prev }
    return [bool]($names | Where-Object { $_.Trim() -eq $Distro })
}

function Test-Running {
    if (-not (Test-Distro)) { return $false }
    Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', '/usr/local/bin/romm-wsl', '--running') 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
}

function Get-Port {
    if (Test-Path $SettingsFile) {
        $line = Get-Content $SettingsFile | Where-Object { $_ -match '^ROMM_PORT=(\d+)' } | Select-Object -First 1
        if ($line) { return [int]$Matches[1] }
    }
    return 8080
}

function Wait-Http([int]$port, [int]$seconds = 180) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://localhost:$port/api/heartbeat" | Out-Null
            return $true
        } catch { Start-Sleep -Seconds 2 }
    }
    return $false
}

function Install-RomM {
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        throw 'WSL is not available. Run "wsl --install --no-distribution" as administrator, reboot, then retry.'
    }
    Invoke-Wsl @('--status') *> $null
    if ($LASTEXITCODE -ne 0) {
        throw 'WSL is not set up. Run "wsl --install --no-distribution" as administrator, reboot, then retry.'
    }
    if (Test-Distro) { throw "A WSL distro named $Distro already exists. Use '.\RomM.ps1 upgrade' instead." }
    if (-not (Test-Path $Rootfs)) { throw "Rootfs not found: $Rootfs" }
    if ($Library -and -not (Test-Path $Library -PathType Container)) { throw "Library folder not found: $Library" }

    New-Item -ItemType Directory -Force -Path (Join-Path $DataDir 'wsl') | Out-Null
    Write-Host "Importing $Distro distro (this takes a minute)..."
    Invoke-Wsl @('--import', $Distro, (Join-Path $DataDir 'wsl'), $Rootfs, '--version', '2')
    if ($LASTEXITCODE -ne 0) { throw 'wsl --import failed' }
    Restore-State

    if (-not (Test-Path $SettingsFile)) {
        @(
            '# RomM settings. Restart RomM after editing (.\RomM.ps1 restart).'
            '# Any variable from https://docs.romm.app/latest/Getting-Started/Environment-Variables/ works here.'
            "ROMM_LIBRARY_PATH='$Library'"
            "ROMM_PORT=$Port"
            'SCAN_WORKERS=4'
            'WEB_SERVER_CONCURRENCY=2'
            'HASHEOUS_API_ENABLED=true'
            '# SCREENSCRAPER_USER='
            '# SCREENSCRAPER_PASSWORD='
            '# RETROACHIEVEMENTS_API_KEY='
            '# STEAMGRIDDB_API_KEY='
        ) | Set-Content -Encoding ascii $SettingsFile
    }
    Write-Host "Installed. Settings: $SettingsFile"
}

function Start-RomM {
    if (-not (Test-Distro)) { throw "$Distro is not installed. Run '.\RomM.ps1 install' first." }
    if (Test-Running) { Write-Host 'RomM is already running.'; return }
    $lan = Get-LanState
    if ($lan -and $lan.Port -ne (Get-Port)) {
        Write-Warning "LAN access was enabled for port $($lan.Port), but RomM now uses port $(Get-Port). Run '.\RomM.ps1 enable-lan' again."
    }
    # wsl.exe must stay attached for the lifetime of RomM, or WSL idles the distro out.
    Start-Process -WindowStyle Hidden -FilePath wsl.exe `
        -ArgumentList @('-d', $Distro, '-u', 'root', '--', '/usr/local/bin/romm-wsl', "`"$SettingsFile`"")
    $port = Get-Port
    Write-Host "Starting RomM on http://localhost:$port ..."
    if (Wait-Http $port) { Write-Host 'RomM is up.' }
    else { Write-Warning "RomM did not answer yet. Check '.\RomM.ps1 logs'." }
}

function Stop-RomM {
    if (-not (Test-Running)) { Write-Host 'RomM is not running.'; return }
    Write-Host 'Stopping RomM...'
    Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', '/usr/local/bin/romm-wsl', '--stop')
    Invoke-Wsl @('--terminate', $Distro) | Out-Null
    Write-Host 'Stopped.'
}

# Everything RomM writes lives inside the distro, so it is carried across a re-import.
$StatePaths = @('romm', 'var/lib/mysql', 'redis-data', 'etc/romm/secrets.env')
$Backup = Join-Path $DataDir 'state-backup.tar'

function Get-WslPath([string]$path) {
    return (Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', 'wslpath', '-u', $path)).Trim()
}

function Backup-State {
    Write-Host "Backing up RomM data to $Backup ..."
    Invoke-Wsl (@('-d', $Distro, '-u', 'root', '--', 'tar', '-C', '/', '--exclude=romm/library', '-cf', (Get-WslPath $Backup)) + $StatePaths)
    if ($LASTEXITCODE -ne 0) { throw "Backup failed, $Distro was left as is." }
    Invoke-Wsl @('--terminate', $Distro) | Out-Null
}

function Restore-State {
    if (-not (Test-Path $Backup)) { return }
    Write-Host 'Restoring RomM data...'
    Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', 'tar', '-C', '/', '-xpf', (Get-WslPath $Backup))
    if ($LASTEXITCODE -ne 0) { throw "Restore failed. Your data is still in $Backup." }
    Invoke-Wsl @('--terminate', $Distro) | Out-Null
    Remove-Item $Backup
}

function Uninstall-RomM {
    if (Test-Distro) {
        Stop-RomM
        if ($KeepData) { Backup-State }
        Invoke-Wsl @('--unregister', $Distro) | Out-Null
    }
    if (-not $KeepData) { Remove-Item -Recurse -Force $DataDir -ErrorAction SilentlyContinue }
}

function Update-RomM {
    if (-not (Test-Path $Rootfs)) { throw "Rootfs not found: $Rootfs" }
    $wasRunning = Test-Running
    $script:KeepData = $true
    Uninstall-RomM
    Install-RomM
    Write-Host 'Upgraded.'
    if ($wasRunning) { Start-RomM }
}

# LAN access uses WSL's mirrored networking, which shares the Windows network
# interfaces with every WSL distro, plus a Hyper-V firewall rule for RomM's port.
function Get-LanState {
    if (Test-Path $LanFile) { return Get-Content -Raw $LanFile | ConvertFrom-Json }
    return $null
}

function Get-WslConfigLines {
    if (Test-Path $WslConfig) { return @(Get-Content $WslConfig) }
    return @()
}

# Returns the [wsl2] networkingMode value, or $null when it isn't set.
function Get-NetworkingMode {
    $inSection = $false
    foreach ($line in Get-WslConfigLines) {
        if ($line -match '^\s*\[(.+)\]\s*$') { $inSection = $Matches[1].Trim() -eq 'wsl2'; continue }
        if ($inSection -and $line -match '^\s*networkingMode\s*=\s*(.*?)\s*$') { return $Matches[1] }
    }
    return $null
}

# Sets [wsl2] networkingMode, or removes it when $mode is $null, keeping the rest of the file.
function Set-NetworkingMode([string]$mode) {
    $out = New-Object System.Collections.Generic.List[string]
    $inSection = $false
    $sawSection = $false
    $written = $false
    foreach ($line in Get-WslConfigLines) {
        if ($line -match '^\s*\[(.+)\]\s*$') {
            if ($inSection -and $mode -and -not $written) { $out.Add("networkingMode=$mode"); $written = $true }
            $inSection = $Matches[1].Trim() -eq 'wsl2'
            if ($inSection) { $sawSection = $true }
            $out.Add($line)
            continue
        }
        if ($inSection -and $line -match '^\s*networkingMode\s*=') {
            if ($mode -and -not $written) { $out.Add("networkingMode=$mode"); $written = $true }
            continue
        }
        $out.Add($line)
    }
    if ($mode -and -not $written) {
        if (-not $sawSection) { $out.Add('[wsl2]') }
        $out.Add("networkingMode=$mode")
    }
    [IO.File]::WriteAllLines($WslConfig, $out, (New-Object Text.UTF8Encoding $false))
}

# Firewall rules need admin rights, so they run in an elevated PowerShell behind a UAC prompt.
function Invoke-Elevated([string]$command) {
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("`$ErrorActionPreference = 'Stop'; $command"))
    $proc = Start-Process -FilePath powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
        -ArgumentList @('-NoProfile', '-EncodedCommand', $encoded)
    return $proc.ExitCode -eq 0
}

# Networking changes only apply once every WSL distro has stopped.
function Restart-Wsl([bool]$wasRunning) {
    Write-Host 'Restarting WSL to apply the networking change (this stops all WSL distros)...'
    Invoke-Wsl @('--shutdown') | Out-Null
    if ($wasRunning) { Start-RomM }
}

function Get-LanUrls([int]$port) {
    Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.PrefixOrigin -in 'Dhcp', 'Manual' -and $_.InterfaceAlias -notlike 'vEthernet*' } |
        ForEach-Object { "http://$($_.IPAddress):$port" }
}

function Enable-Lan {
    if ([Environment]::OSVersion.Version.Build -lt 22621) {
        throw 'LAN access needs Windows 11 22H2 or later (WSL mirrored networking).'
    }
    $port = if ($script:PortGiven) { $Port } else { Get-Port }
    $state = Get-LanState
    if ($state -and $state.Port -eq $port -and (Get-NetworkingMode) -eq 'mirrored') {
        Write-Host "LAN access is already enabled on port $port."
        return
    }
    $previous = if ($state) { $state.PreviousMode } else { Get-NetworkingMode }

    Write-Host "Allowing inbound connections to port $port (Windows asks for admin rights)..."
    $rule = "Remove-NetFirewallHyperVRule -Name '$LanRuleName' -ErrorAction SilentlyContinue; " +
        "New-NetFirewallHyperVRule -Name '$LanRuleName' -DisplayName 'RomM (LAN)' -Direction Inbound " +
        "-VMCreatorId '$WslVmCreatorId' -Protocol TCP -LocalPorts $port -Action Allow | Out-Null"
    if (-not (Invoke-Elevated $rule)) { throw 'Could not add the firewall rule, LAN access was not enabled.' }

    $wasRunning = Test-Running
    if ($wasRunning) { Stop-RomM }
    if ((Get-NetworkingMode) -ne 'mirrored') { Set-NetworkingMode 'mirrored' }
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    [pscustomobject]@{ PreviousMode = $previous; Port = $port } | ConvertTo-Json | Set-Content -Encoding ascii $LanFile
    Restart-Wsl $wasRunning

    Write-Host 'LAN access enabled. Other devices can reach RomM at:'
    Get-LanUrls $port | ForEach-Object { Write-Host "  $_" }
}

function Disable-Lan {
    $state = Get-LanState
    if (-not $state) { Write-Host 'LAN access is not enabled.'; return }

    Write-Host 'Removing the firewall rule (Windows asks for admin rights)...'
    if (-not (Invoke-Elevated "Remove-NetFirewallHyperVRule -Name '$LanRuleName' -ErrorAction SilentlyContinue")) {
        Write-Warning "Could not remove the '$LanRuleName' Hyper-V firewall rule. Remove it from an admin PowerShell with Remove-NetFirewallHyperVRule -Name $LanRuleName."
    }

    $wasRunning = Test-Running
    if ($wasRunning) { Stop-RomM }
    Set-NetworkingMode $state.PreviousMode
    Remove-Item $LanFile
    Restart-Wsl $wasRunning
    Write-Host 'LAN access disabled.'
}

$script:PortGiven = $PSBoundParameters.ContainsKey('Port')

switch ($Command) {
    'install' { Install-RomM }
    'start' { Start-RomM }
    'stop' { Stop-RomM }
    'restart' { Stop-RomM; Start-RomM }
    'open' {
        if (-not (Test-Running)) { Start-RomM }
        Start-Process "http://localhost:$(Get-Port)"
    }
    'status' {
        if (-not (Test-Distro)) { Write-Host 'Not installed'; return }
        $installed = (Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', 'cat', '/etc/romm/version') 2>$null) -join ''
        Write-Host "RomM $installed (script $RommVersion)"
        if (Test-Running) { Write-Host "Running on http://localhost:$(Get-Port)" } else { Write-Host 'Stopped' }
        if (Get-LanState) {
            Write-Host 'LAN access is enabled:'
            Get-LanUrls (Get-Port) | ForEach-Object { Write-Host "  $_" }
        }
    }
    'upgrade' { Update-RomM }
    'logs' { Invoke-Wsl @('-d', $Distro, '-u', 'root', '--', 'tail', '-n', '200', '-f', '/var/log/romm/romm.log') }
    'enable-lan' { Enable-Lan }
    'disable-lan' { Disable-Lan }
    'uninstall' {
        if (Get-LanState) { Stop-RomM; Disable-Lan }
        Uninstall-RomM
        if ($KeepData) { Write-Host "Uninstalled. Your RomM data is kept in $DataDir and is restored on the next install." }
        else { Write-Host 'Uninstalled. Your library folder was not touched.' }
    }
}
