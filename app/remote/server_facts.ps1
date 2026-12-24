# Reads facts from the Windows server it runs on. Used through app/packs/server_facts.py.
# $P.groups: which readings to make. $P.patterns: service name patterns. $P.services: exact service names.
# $P.event_hours: how far back to count System log errors.
# Every limit is applied elsewhere. Rounding is always downwards, so 14.999 is never shown as 15.
$groups = @($P.groups)
$timeout = 30

function Get-Floor { param([double]$Number) [math]::Floor($Number * 100) / 100 }
function Get-Cim { param([string]$Class, [string]$Filter)
    if ($Filter) { return Get-CimInstance -ClassName $Class -Filter $Filter -OperationTimeoutSec $timeout -ErrorAction Stop }
    Get-CimInstance -ClassName $Class -OperationTimeoutSec $timeout -ErrorAction Stop
}

function Write-Cpu {
    Read-Value 'cpu' {
        $samples = foreach ($n in 1..5) {
            if ($n -gt 1) { Start-Sleep -Seconds 1 }
            $loads = @(Get-Cim 'Win32_Processor' | Where-Object { $null -ne $_.LoadPercentage } | ForEach-Object { [double]$_.LoadPercentage })
            if (-not $loads.Count) { throw 'Windows returned no processor load' }
            ($loads | Measure-Object -Average).Average
        }
        Get-Floor ($samples | Measure-Object -Average).Average
    }
}

function Write-Processors {
    $all = $null; $problem = $null
    try { $all = @(Get-Cim 'Win32_Processor') } catch { $problem = $_.Exception.Message }
    Read-Value 'sockets' { if ($problem) { throw $problem }; if (-not $all.Count) { throw 'Windows returned no processors' }; $all.Count }
    Read-Value 'logical_processors' {
        if ($problem) { throw $problem }
        $sum = ($all | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
        if (-not $sum) { throw 'Windows returned no processor count' }
        [int]$sum
    }
    Read-Value 'cores_per_socket' {
        if ($problem) { throw $problem }
        $most = ($all | Measure-Object -Property NumberOfCores -Maximum).Maximum
        if (-not $most) { throw 'Windows returned no core count' }
        [int]$most
    }
}

function Write-System {
    $os = $null; $problem = $null
    try { $os = Get-Cim 'Win32_OperatingSystem' } catch { $problem = $_.Exception.Message }
    if (-not $problem -and $null -eq $os) { $problem = 'Windows returned no system information' }
    Read-Value 'os_caption' { if ($problem) { throw $problem }; $os.Caption }
    Read-Value 'os_build' { if ($problem) { throw $problem }; $os.Version }
    Read-Value 'uptime' {
        if ($problem) { throw $problem }
        if ($null -eq $os.LastBootUpTime) { throw 'Windows returned no start time' }
        $now = if ($null -ne $os.LocalDateTime) { $os.LocalDateTime } else { Get-Date }
        Get-Floor ($now - $os.LastBootUpTime).TotalDays
    }
    Read-Value 'memory_percent' {
        if ($problem) { throw $problem }
        if (-not $os.TotalVisibleMemorySize -or $null -eq $os.FreePhysicalMemory) { throw 'Windows returned no memory figures' }
        $total = [double]$os.TotalVisibleMemorySize
        Get-Floor (100 * ($total - [double]$os.FreePhysicalMemory) / $total)
    }
}

function Write-MemorySize {
    Read-Value 'memory_gb' {
        $bytes = (Get-Cim 'Win32_PhysicalMemory' | Measure-Object -Property Capacity -Sum).Sum
        if (-not $bytes) { throw 'Windows returned no installed memory size' }
        Get-Floor ($bytes / 1GB)
    }
}

function Write-Disks {
    try { $disks = @(Get-Cim 'Win32_LogicalDisk' 'DriveType=3') }
    catch { Out-Row ([ordered]@{ key = 'disks'; error = ($_.Exception.Message -replace '\s+', ' ') }); return }
    foreach ($disk in $disks) {
        $row = [ordered]@{ row = 'disk'; drive = [string]$disk.DeviceID }
        if (-not $disk.Size -or $null -eq $disk.FreeSpace) { $row.error = 'Windows returned no size for this drive' }
        else { $row.value = Get-Floor (100 * [double]$disk.FreeSpace / [double]$disk.Size) }
        Out-Row $row
    }
    if (-not $disks.Count) { Out-Row ([ordered]@{ key = 'disks'; error = 'Windows returned no fixed drives' }) }
}

function Write-Services {
    $all = $null; $problem = $null
    try { $all = @(Get-Cim 'Win32_Service') } catch { $problem = $_.Exception.Message }
    Read-Value 'services' {
        if ($problem) { throw $problem }
        $states = [ordered]@{}
        foreach ($service in ($all | Sort-Object -Property Name)) {
            $wanted = @($P.patterns | Where-Object { $service.Name -like $_ }).Count -gt 0
            if ($wanted -and $service.StartMode -eq 'Auto') { $states[[string]$service.Name] = [string]$service.State }
        }
        $states
    }
    foreach ($name in @($P.services | Where-Object { $_ })) {
        Read-Value "service:$name" {
            if ($problem) { throw $problem }
            $found = @($all | Where-Object { $_.Name -eq $name })
            if (-not $found.Count) { throw "The service $name is not installed on this server" }
            [string]$found[0].State
        }
    }
}

function ConvertTo-Hex { param($Bytes) (@($Bytes) | Where-Object { $null -ne $_ } | ForEach-Object { '{0:X2}' -f [int]$_ }) -join '' }
function ConvertTo-Tags { param($Value)
    if ($Value -is [string]) { return $Value.Trim([char]0, ' ') }
    -join (@($Value) | Where-Object { $_ -ge 32 -and $_ -le 126 } | ForEach-Object { [char]$_ })
}

function Write-CrowdStrike {
    Read-Value 'crowdstrike_service' {
        $found = @(Get-Cim 'Win32_Service' "Name='CSFalconService'")
        if ($found.Count) { [string]$found[0].State } else { 'Not installed' }
    }
    Read-Value 'crowdstrike_driver' {
        $found = @(Get-Cim 'Win32_SystemDriver' "Name='CSAgent'")
        if ($found.Count) { [string]$found[0].State } else { 'Not installed' }
    }
    Read-Value 'crowdstrike_registry' {
        $path = 'HKLM:\SYSTEM\CrowdStrike\{9b03c1d9-3138-44ed-9fae-d9f4c034b88d}\{16e0423f-7058-48c9-a204-725362b67639}\Default'
        $found = [ordered]@{ agent_id = ''; customer_id = ''; tags = '' }
        if (Test-Path -LiteralPath $path -ErrorAction Stop) {
            $key = Get-ItemProperty -LiteralPath $path -ErrorAction Stop
            if ($null -ne $key.AG) { $found.agent_id = ConvertTo-Hex $key.AG }
            if ($null -ne $key.CU) { $found.customer_id = ConvertTo-Hex $key.CU }
            if ($null -ne $key.GroupingTags) { $found.tags = ConvertTo-Tags $key.GroupingTags }
        }
        $found
    }
    Read-Value 'crowdstrike_version' {
        $versions = foreach ($root in 'HKLM:\SOFTWARE\Microsoft', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft') {
            $path = "$root\Windows\CurrentVersion\Uninstall"
            if (-not (Test-Path -LiteralPath $path)) { continue }
            foreach ($key in @(Get-ChildItem -LiteralPath $path -ErrorAction Stop)) {
                if ([string]$key.GetValue('DisplayName') -match 'CrowdStrike Windows Sensor') { [string]$key.GetValue('DisplayVersion') }
            }
        }
        if (@($versions).Count -ne 1) { throw "Expected one CrowdStrike sensor in the installed programs, found $(@($versions).Count)" }
        @($versions)[0]
    }
}

function Write-EventLog {
    Read-Value 'event_log' {
        $limit = 1000
        $filter = @{ LogName = 'System'; Level = 1, 2; StartTime = (Get-Date).AddHours(-[int]$P.event_hours) }
        try { $events = @(Get-WinEvent -FilterHashtable $filter -MaxEvents $limit -ErrorAction Stop) }
        catch {
            if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
            $events = @()
        }
        $sources = @($events | Group-Object -Property ProviderName | Sort-Object -Property Count -Descending | Select-Object -First 5)
        $top = [ordered]@{}
        foreach ($source in $sources) { $top[[string]$source.Name] = $source.Count }
        [ordered]@{ hours = [int]$P.event_hours; count = $events.Count; limit_reached = ($events.Count -ge $limit); top_sources = $top }
    }
}

if ($groups -contains 'cpu') { Write-Cpu }
if ($groups -contains 'processors') { Write-Processors }
if ($groups -contains 'system') { Write-System }
if ($groups -contains 'memory_gb') { Write-MemorySize }
if ($groups -contains 'disks') { Write-Disks }
if ($groups -contains 'services') { Write-Services }
if ($groups -contains 'crowdstrike') { Write-CrowdStrike }
if ($groups -contains 'event_log') { Write-EventLog }
