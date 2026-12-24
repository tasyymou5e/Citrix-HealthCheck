# Runs on a PVS target device. Reads the Citrix WMI provider, Personality.ini and the write cache.
# $P.drive: letter of the write cache drive, used when the WMI provider does not name one.
if ([string]$P.drive -notmatch '^[A-Za-z]$') { Stop-Script 'The write cache drive must be one letter' }

function Get-CitrixInstance {
    param([string]$Class)
    try {
        $found = @(Get-CimInstance -Namespace 'root/Citrix/PVS' -ClassName $Class)[0]
        if ($null -eq $found) { return @{ error = "The PVS target software returned no $Class data" } }
        @{ data = $found }
    }
    catch { @{ error = $_.Exception.Message } }
}
function Get-Property { param($From, [string]$Name) if ($From.error) { throw $From.error } $From.data.$Name }

$target = Get-CitrixInstance 'PVS_Target'
$vdisk = Get-CitrixInstance 'PVS_VDisk'
Read-Value 'boot_seconds' { Get-Property $target 'Boot_Time_In_Sec' }
Read-Value 'software_version' { Get-Property $target 'Target_Software_Version' }
Read-Value 'wmi_vdisk' { Get-Property $vdisk 'VDisk_Name' }
Read-Value 'cache_volume_bytes' {
    $size = Get-Property $vdisk 'Write_Cache_Volume_Size'
    if ($null -ne $size) { [int64]$size * 1MB }
}

$ini = @{}
try {
    $file = Get-ChildItem -LiteralPath "$env:SystemDrive\" -Filter '*Personality.ini' -Force |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($null -eq $file) { throw 'Personality.ini was not found on the system drive' }
    $ini.lines = @(Get-Content -LiteralPath $file.FullName)
}
catch { $ini.error = $_.Exception.Message }

# Only the two named settings leave the target: the file can hold other, private values.
function Get-Setting {
    param([string]$Name)
    if ($ini.error) { throw $ini.error }
    foreach ($line in $ini.lines) {
        if ($line -match "^\s*\`$?$Name\s*=\s*(.*?)\s*$") { return $Matches[1] }
    }
    throw "Personality.ini has no $Name"
}
Read-Value 'personality' { if ($ini.error) { throw $ini.error } $true }
Read-Value 'cache_type' { [int](Get-Setting 'WriteCacheType') }
Read-Value 'disk_name' { Get-Setting 'DiskName' }

$letter = [string]$P.drive
if ($vdisk.data -and [string]$vdisk.data.Write_Cache_Volume_Drive_Letter -match '^\s*([A-Za-z]):?\\?\s*$') { $letter = $Matches[1] }
function Get-FileBytes {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { throw "$Path was not found" }
    [int64](Get-Item -LiteralPath $Path -Force).Length
}
Read-Value 'disk_cache_bytes' { Get-FileBytes "${letter}:\.vdiskcache" }
Read-Value 'overflow_bytes' { Get-FileBytes "${letter}:\vdiskdif.vhdx" }
Read-Value 'nonpaged_bytes' { [int64](Get-CimInstance -ClassName Win32_PerfFormattedData_PerfOS_Memory).PoolNonpagedBytes }
