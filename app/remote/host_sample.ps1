# Samples one session host for $P.seconds: disk times and queue, processor, memory and process groups.
# $P.groups is a list of {name, prefixes}. Processor use of a group is the plain sum of its processes, so it
# can be above 100; the app divides it by the number of logical processors.
function Read-Sample {
    $sample = @{}
    foreach ($part in @{ disk = 'PerfDisk_PhysicalDisk'; cpu = 'PerfOS_Processor' }.GetEnumerator()) {
        try {
            $row = @(Get-CimInstance -ClassName "Win32_PerfRawData_$($part.Value)" -Filter "Name='_Total'")[0]
            if ($null -eq $row) { throw 'Windows returned no performance counters' }
            $sample[$part.Key] = $row
        }
        catch { $sample["$($part.Key)_error"] = $_.Exception.Message }
    }
    try {
        $sample.processes = @(Get-CimInstance -ClassName Win32_PerfRawData_PerfProc_Process |
            Where-Object { $_.Name -ne '_Total' -and $_.Name -ne 'Idle' })
        if (-not $sample.processes) { throw 'Windows returned no process counters' }
    }
    catch { $sample.processes_error = $_.Exception.Message }
    $sample
}
function Get-Part {
    param([string]$Name)
    foreach ($one in $first, $second) { if ($one["${Name}_error"]) { throw $one["${Name}_error"] } }
    $first[$Name]; $second[$Name]
}
# These counters are 32 bits wide and start again at zero.
function Get-Difference { param($Old, $New) $d = [double]$New - [double]$Old; if ($d -lt 0) { $d += 4294967296 }; $d }
function Get-Elapsed {
    param($Old, $New)
    $ticks = [double]$New.Timestamp_Sys100NS - [double]$Old.Timestamp_Sys100NS
    if ($ticks -le 0) { throw 'The performance counters did not move between two readings' }
    $ticks
}
# Average milliseconds for each operation, or null when there was none.
function Get-AverageTime {
    param($Old, $New, [string]$Field)
    $count = Get-Difference $Old."${Field}_Base" $New."${Field}_Base"
    if ($count -eq 0) { return $null }
    [math]::Round(1000 * (Get-Difference $Old.$Field $New.$Field) / [double]$New.Frequency_PerfTime / $count, 2)
}

$first = Read-Sample
Start-Sleep -Seconds ([int]$P.seconds)
$second = Read-Sample

Read-Value 'processors' { [int](Get-CimInstance -ClassName Win32_ComputerSystem).NumberOfLogicalProcessors }
Read-Value 'disk' {
    $old, $new = Get-Part 'disk'
    $queue = ([double]$new.AvgDiskQueueLength - [double]$old.AvgDiskQueueLength) / (Get-Elapsed $old $new)
    [ordered]@{
        read_ms  = Get-AverageTime $old $new 'AvgDisksecPerRead'
        write_ms = Get-AverageTime $old $new 'AvgDisksecPerWrite'
        reads    = Get-Difference $old.AvgDisksecPerRead_Base $new.AvgDisksecPerRead_Base
        writes   = Get-Difference $old.AvgDisksecPerWrite_Base $new.AvgDisksecPerWrite_Base
        queue    = [math]::Round([math]::Max(0, $queue), 3)
    }
}
Read-Value 'cpu' {
    $old, $new = Get-Part 'cpu'
    $idle = ([double]$new.PercentProcessorTime - [double]$old.PercentProcessorTime) / (Get-Elapsed $old $new)
    [math]::Round([math]::Min(100, [math]::Max(0, 100 * (1 - $idle))), 1)
}
Read-Value 'memory' {
    $system = Get-CimInstance -ClassName Win32_OperatingSystem
    if (-not $system.TotalVisibleMemorySize) { throw 'Windows did not report its memory size' }
    [math]::Round(100 * (1 - $system.FreePhysicalMemory / $system.TotalVisibleMemorySize), 1)
}
foreach ($group in @($P.groups)) {
    Read-Value "group:$($group.name)" {
        $parts = @{}
        foreach ($row in $(foreach ($one in $first, $second) { if ($one.processes_error) { throw $one.processes_error } }; $first.processes)) {
            $parts["$($row.IDProcess)"] = $row
        }
        $count = 0; $cpu = 0.0; $memory = 0.0
        foreach ($row in $second.processes) {
            $match = $false
            foreach ($prefix in @($group.prefixes)) {
                if ($row.Name.StartsWith([string]$prefix, [StringComparison]::OrdinalIgnoreCase)) { $match = $true }
            }
            if (-not $match) { continue }
            $count++
            $memory += [double]$row.WorkingSetPrivate
            $old = $parts["$($row.IDProcess)"]
            if ($null -eq $old) { continue }
            $used = [double]$row.PercentProcessorTime - [double]$old.PercentProcessorTime
            if ($used -gt 0) { $cpu += 100 * $used / (Get-Elapsed $old $row) }
        }
        [ordered]@{ count = $count; cpu_raw = [math]::Round($cpu, 1); memory_mb = [math]::Round($memory / 1MB, 1) }
    }
}
