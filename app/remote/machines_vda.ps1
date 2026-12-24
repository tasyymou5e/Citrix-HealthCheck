# Runs on a VDA. Every reading is one line, and a reading that fails says why.
# $P.multi: also read load, disks and RDS licensing. $P.drives: drive letters. $P.cache_drive: one letter or ''.
# $P.wem_minutes: how far back to look for a WEM registration.
$multi = $P.multi -eq $true
$drives = @($P.drives | Where-Object { $_ })
$cacheDrive = [string]$P.cache_drive
$wemMinutes = $P.wem_minutes -as [int]
if (@($drives + $cacheDrive) | Where-Object { $_ -and [string]$_ -notmatch '^[A-Za-z]$' }) { Stop-Script 'A drive must be one letter' }
if ($null -eq $wemMinutes -or $wemMinutes -lt 1) { Stop-Script 'wem_minutes must be a number above 0' }

# Runs a query once. Use-Found gives its result, or its error to every reading that needs it.
function Find-Once { param([scriptblock]$Script) try { @{ data = @(& $Script) } } catch { @{ error = $_.Exception.Message } } }
function Use-Found { param($Found) if ($Found.error) { throw $Found.error } $Found.data }
function Get-Disk { param([string]$Letter) @(Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='${Letter}:' AND DriveType=3")[0] }
function Get-Setting {
    param([string]$Path, [string]$Name)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $property = (Get-ItemProperty -LiteralPath $Path).PSObject.Properties[$Name]
    if ($property) { return $property.Value }
    return $null
}
function Test-NoEvents { param($Failure) $Failure.FullyQualifiedErrorId -like 'NoMatchingEventsFound*' }

$os = Find-Once {
    $system = Get-CimInstance Win32_OperatingSystem
    if ($null -eq $system) { throw 'Windows returned no operating system details' }
    $system
}
Read-Value 'wmi' { $null = Use-Found $os; $true }
Read-Value 'uptime_days' { [int][math]::Floor(((Get-Date) - (Use-Found $os).LastBootUpTime).TotalDays) }
Read-Value 'os_caption' { (Use-Found $os).Caption }
Read-Value 'os_build' { (Use-Found $os).Version }
Read-Value 'memory_gb' {
    # The size of the memory modules. Windows itself reports a little less, because firmware keeps some.
    $bytes = (Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum
    if (-not $bytes) { $bytes = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory }
    if (-not $bytes) { throw 'Windows returned no memory size' }
    [math]::Round($bytes / 1GB, 2)
}
Read-Value 'cpu' {
    $sockets = @(Get-CimInstance Win32_Processor)
    @{
        sockets = $sockets.Count
        logical = [int]($sockets | Measure-Object NumberOfLogicalProcessors -Sum).Sum
        cores   = @($sockets | ForEach-Object { [int]$_.NumberOfCores })
    }
}

# Provisioning. Only the named settings leave the machine: the file can hold private values.
Read-Value 'personality' {
    $file = Get-ChildItem -LiteralPath "$env:SystemDrive\" -Filter '*Personality.ini' -Force |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($null -eq $file) { return @{ file = $null } }
    $settings = @{}
    foreach ($line in Get-Content -LiteralPath $file.FullName) {
        if ($line -match '^\s*\$?(WriteCacheType|ListOfDDCs|DiskName|DiskMode)\s*=\s*(.*?)\s*$') { $settings[$Matches[1]] = $Matches[2] }
    }
    @{
        file       = $file.Name
        cache_type = $settings['WriteCacheType']
        is_mcs     = $settings.ContainsKey('ListOfDDCs') -and -not $settings.ContainsKey('WriteCacheType')
        disk_name  = $settings['DiskName']
        disk_mode  = $settings['DiskMode']
    }
}
if ($cacheDrive) {
    Read-Value 'wc_drive' {
        $disk = Get-Disk $cacheDrive
        $found = @{ drive = $cacheDrive.ToUpper(); present = $null -ne $disk; label = $null; free_percent = $null }
        if ($disk) {
            $found.label = [string]$disk.VolumeName
            if ($disk.Size) { $found.free_percent = [int][math]::Round($disk.FreeSpace / $disk.Size * 100) }
        }
        $found
    }
    Read-Value 'wc_files' {
        $sizes = @{ 'vdiskdif.vhdx' = $null; 'mcsdif.vhdx' = $null }
        Get-ChildItem -LiteralPath "${cacheDrive}:\" -Filter '*.vhdx' -Force |
            Where-Object { $sizes.ContainsKey($_.Name) } | ForEach-Object { $sizes[$_.Name] = $_.Length }
        $sizes
    }
}

# NVIDIA
Read-Value 'nvidia' {
    try { $cards = @(Get-CimInstance -Namespace 'root\CIMV2\NV' -ClassName Gpu) }
    catch [Microsoft.Management.Infrastructure.CimException] {
        if ([string]$_.Exception.NativeErrorCode -eq 'InvalidNamespace') { return @{ present = $false } }
        throw
    }
    $system = @(Get-CimInstance -Namespace 'root\CIMV2\NV' -ClassName System)[0]
    @{
        present        = $true
        driver         = [string]$system.verDisplayDriver
        license_server = [string]$system.licensingServer
        license_port   = [string]$system.licensingPort
        gpus           = @($cards | ForEach-Object {
                @{
                    name     = [string]$_.productName
                    type     = $_.productType
                    features = @($_.licensableFeatures | Where-Object { $_ })
                    products = @($_.licensedProductName | Where-Object { $_ })
                    statuses = @($_.licensableStatus | Where-Object { $null -ne $_ })
                }
            })
    }
}
Read-Value 'nvidia_log' {
    $path = Join-Path $env:PUBLIC 'Documents\NvidiaLogging\Log.NVDisplay.Container.exe.log'
    if (-not (Test-Path -LiteralPath $path)) { return @{ found = $false; lines = @() } }
    $lines = @(Get-Content -LiteralPath $path -Tail 5000 | Where-Object { $_ -match 'licen[sc]e|Platform detection|server communication' })
    @{ found = $true; lines = @($lines | Select-Object -Last 50 | ForEach-Object { [string]$_ }) }
}

# Services and their settings
$names = 'Spooler', 'cpsvc', 'frxsvc', 'frxccds', 'ctxProfile', 'WemAgentSvc', 'WemLogonSvc', 'CSFalconService'
$services = Find-Once { Get-CimInstance Win32_Service -Filter (($names | ForEach-Object { "Name='$_'" }) -join ' OR ') }
Read-Value 'services' {
    $states = @{}
    foreach ($name in $names) { $states[$name] = $null }
    foreach ($service in Use-Found $services) { $states[$service.Name] = @{ state = [string]$service.State; start = [string]$service.StartMode } }
    $states
}
Read-Value 'fslogix' {
    $profiles = 'HKLM:\SOFTWARE\FSLogix\Profiles'
    @{
        enabled        = Get-Setting $profiles 'Enabled'
        office_enabled = Get-Setting 'HKLM:\SOFTWARE\FSLogix\ODFC' 'Enabled'
        locations      = @(@(Get-Setting $profiles 'VHDLocations') + @(Get-Setting $profiles 'CCDLocations') | Where-Object { $_ } | ForEach-Object { [string]$_ })
    }
}
Read-Value 'upm' {
    foreach ($key in 'UserProfileManager', 'UserProfileManagerHDX') {
        $value = Get-Setting "HKLM:\SOFTWARE\Policies\Citrix\$key" 'ServiceActive'
        if ($null -ne $value) { return @{ active = [int]$value; source = 'policy' } }
    }
    $service = Use-Found $services | Where-Object { $_.Name -eq 'ctxProfile' }
    if ($service -and $service.PathName -match '^\s*"?([^"]+?\.exe)') {
        $folder = Split-Path -Parent $Matches[1]
        foreach ($file in Get-ChildItem -LiteralPath $folder -Filter 'UPMPolicyDefaults_all*.ini') {
            foreach ($line in Get-Content -LiteralPath $file.FullName) {
                if ($line -match '^\s*ServiceActive\s*=\s*(\d+)') { return @{ active = [int]$Matches[1]; source = 'the .ini file' } }
            }
        }
    }
    @{ active = $null; source = '' }
}
Read-Value 'wem_registration' {
    $prefix = 'Agent successfully registered with configuration set'
    if (-not (Use-Found $services | Where-Object { $_.Name -eq 'WemAgentSvc' })) { return @{ registered = $false; configuration_set = '' } }
    try { $events = @(Get-WinEvent -FilterHashtable @{ LogName = 'WEM Agent Service'; StartTime = (Get-Date).AddMinutes(-$wemMinutes) }) }
    catch { if (Test-NoEvents $_) { $events = @() } else { throw } }
    $last = $events | Where-Object { $_.Message -like "$prefix*" } | Select-Object -First 1
    $set = ''
    if ($last) {
        $line = ($last.Message -split '\r?\n')[0]
        if ($line.Contains(':')) { $set = $line.Split([char[]]':', 2)[1].Trim() }
    }
    @{ registered = $null -ne $last; configuration_set = $set }
}

# CrowdStrike
Read-Value 'cs_driver' {
    $driver = @(Get-CimInstance Win32_SystemDriver -Filter "Name='CSAgent'")[0]
    if ($driver) { [string]$driver.State } else { 'Not installed' }
}
Read-Value 'cs_key' {
    $path = 'HKLM:\SYSTEM\CrowdStrike\{9b03c1d9-3138-44ed-9fae-d9f4c034b88d}\{16e0423f-7058-48c9-a204-725362b67639}\Default'
    $ids = @{}
    foreach ($name in 'AG', 'CU') { $ids[$name] = (@(Get-Setting $path $name) | Where-Object { $null -ne $_ } | ForEach-Object { ([byte]$_).ToString('X2') }) -join '' }
    $tags = Get-Setting $path 'GroupingTags'
    if ($null -ne $tags -and $tags -isnot [string]) { $tags = -join ($tags | Where-Object { $_ } | ForEach-Object { [char]$_ }) }
    @{ aid = $ids['AG']; cid = $ids['CU']; tags = @([string]$tags -split ',' | Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() }) }
}
Read-Value 'cs_version' {
    foreach ($root in 'HKLM:\SOFTWARE', 'HKLM:\SOFTWARE\WOW6432Node') {
        $path = "$root\Microsoft\Windows\CurrentVersion\Uninstall"
        if (-not (Test-Path -LiteralPath $path)) { continue }
        foreach ($entry in Get-ChildItem -LiteralPath $path) {
            if ($entry.GetValue('DisplayName') -eq 'CrowdStrike Windows Sensor') { return [string]$entry.GetValue('DisplayVersion') }
        }
    }
    throw 'The CrowdStrike sensor is not in the list of installed programs'
}

if (-not $multi) {
    Read-Value 'display' {
        $space = 'root\citrix\hdx'
        $thinwire = @(Get-CimInstance -Namespace $space -ClassName citrix_virtualchannel_thinwire)
        $graphics = @(Get-CimInstance -Namespace $space -ClassName citrix_virtualchannel_graphics)
        $d3d = @(Get-CimInstance -Namespace $space -ClassName citrix_virtualchannel_d3d)
        @{
            encoder = @($thinwire | ForEach-Object { [string]$_.Component_Encoder })
            codec   = @($thinwire | ForEach-Object { [string]$_.Component_VideoCodecUse })
            legacy  = @($graphics | ForEach-Object { [string]$_.IsActive })
            dcr     = @($d3d | ForEach-Object { [string]$_.Policy_AeroRedirection })
        }
    }
    return
}

# Multi-session only
Read-Value 'cpu_percent' {
    $samples = foreach ($n in 1..5) {
        if ($n -gt 1) { Start-Sleep -Seconds 1 }
        $total = @(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'")[0]
        if ($null -eq $total) { throw 'Windows returned no processor counter' }
        [double]$total.PercentProcessorTime
    }
    [math]::Round(($samples | Measure-Object -Average).Average, 1)
}
Read-Value 'memory_percent' {
    $system = Use-Found $os
    if (-not $system.TotalVisibleMemorySize) { throw 'Windows returned no memory size' }
    [math]::Round(($system.TotalVisibleMemorySize - $system.FreePhysicalMemory) / $system.TotalVisibleMemorySize * 100, 1)
}
foreach ($letter in $drives) {
    Read-Value "disk_$letter" {
        $disk = Get-Disk $letter
        if ($disk -and -not $disk.Size) { throw "Windows returned no size for drive ${letter}:" }
        $free = $null
        # Rounded down, so that 14.99 is not shown as 15.
        if ($disk) { $free = [math]::Floor($disk.FreeSpace / $disk.Size * 1000) / 10 }
        @{ present = $null -ne $disk; free_percent = $free }
    }
}
$terminal = Find-Once {
    $setting = @(Get-CimInstance -Namespace 'root\cimv2\TerminalServices' -ClassName Win32_TerminalServiceSetting)[0]
    if ($null -eq $setting) { throw 'Windows returned no Remote Desktop settings' }
    $setting
}
function Invoke-Terminal {
    param([string]$Method)
    $answer = Invoke-CimMethod -InputObject (Use-Found $terminal) -MethodName $Method
    if ($answer.ReturnValue) { throw "$Method ended with code $($answer.ReturnValue)" }
    $answer
}
Read-Value 'rds' {
    $setting = Use-Found $terminal
    @{ mode = $setting.TerminalServerMode; type = $setting.LicensingType; name = [string]$setting.LicensingName }
}
Read-Value 'rds_servers' { @{ servers = @((Invoke-Terminal 'GetSpecifiedLicenseServerList').SpecifiedLSList | Where-Object { $_ }) } }
Read-Value 'rds_grace' { (Invoke-Terminal 'GetGracePeriodDays').DaysLeft }
Read-Value 'rds_expired' {
    $filter = @{
        LogName   = 'Microsoft-Windows-TerminalServices-RemoteConnectionManager/Admin'
        Id        = 1069
        StartTime = (Use-Found $os).LastBootUpTime
    }
    try { @(Get-WinEvent -FilterHashtable $filter).Count }
    catch { if (Test-NoEvents $_) { 0 } else { throw } }
}
