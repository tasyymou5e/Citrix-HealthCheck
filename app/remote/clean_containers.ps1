# FSLogix container files on the file server that holds them. $P.action is 'list' (read-only) or 'compact'.
# 'compact' changes exactly one file: the one $P.file names, and only when nobody has it open.
# 'detach' only makes sure that this file is not left attached here after an answer was lost.
$smb = @(Get-SmbShare -Name $P.share -ErrorAction SilentlyContinue)
$paths = @($smb | ForEach-Object { $_.Path } | Where-Object { $_ } | Sort-Object -Unique)
if ($paths.Count -ne 1) {
    Stop-Script 'This server has no single share with that name. Compaction needs the Windows file server itself, not a DFS path or a storage appliance' 'missing_tool'
}
$root = $paths[0].TrimEnd('\')
if ($P.below) { $root = "$root\$($P.below)" }
if (-not (Test-Path -LiteralPath $root -PathType Container)) { Stop-Script 'The folder was not found on this server' 'denied' }

function Test-Free {
    param([string]$Path)
    try {
        $stream = [System.IO.File]::Open($Path, 'Open', 'Read', 'None')
        $stream.Close()
        $true
    }
    catch [System.IO.IOException] { $false }
}

# Whether a disk holds only the difference to another one. Read from the file itself, because names prove nothing.
# Throws when that cannot be told.
function Test-Difference {
    param([string]$Path)
    $stream = [System.IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite, Delete')
    try {
        function Read-Bytes {
            param([long]$At, [int]$Count)
            if ($At -lt 0 -or $At + $Count -gt $stream.Length) { throw 'The disk file is damaged or not whole' }
            $bytes = New-Object byte[] $Count
            $null = $stream.Seek($At, 'Begin')
            $have = 0
            while ($have -lt $Count) {
                $got = $stream.Read($bytes, $have, $Count - $have)
                if ($got -le 0) { throw 'The disk file ended too early' }
                $have += $got
            }
            , $bytes
        }
        # Where a table's entry with this id starts, or -1.
        function Find-Entry {
            param([byte[]]$Table, [int]$First, [int]$Count, [string]$Id)
            $wanted = [System.BitConverter]::ToString(([guid]$Id).ToByteArray())
            for ($i = 0; $i -lt $Count; $i++) {
                $at = $First + 32 * $i
                if ($at + 32 -gt $Table.Length) { break }
                if ([System.BitConverter]::ToString($Table, $at, 16) -eq $wanted) { return $at }
            }
            -1
        }
        if ($Path -match '\.vhd$') {
            $foot = Read-Bytes ($stream.Length - 512) 512
            if ([System.Text.Encoding]::ASCII.GetString($foot, 0, 8) -ne 'conectix') { throw 'This is not a disk of the kind VHD' }
            return [bool]($foot[60] -eq 0 -and $foot[61] -eq 0 -and $foot[62] -eq 0 -and $foot[63] -eq 4)
        }
        $head = Read-Bytes 0 8
        if ([System.Text.Encoding]::ASCII.GetString($head) -ne 'vhdxfile') { throw 'This is not a disk of the kind VHDX' }
        $regions = Read-Bytes 196608 65536
        if ([System.Text.Encoding]::ASCII.GetString($regions, 0, 4) -ne 'regi') { throw 'The disk file has no region table' }
        $at = Find-Entry $regions 16 ([System.BitConverter]::ToInt32($regions, 8)) '8B7CA206-4790-4B9A-B8FE-575F050F886E'
        if ($at -lt 0) { throw 'The disk file has no metadata' }
        $place = [System.BitConverter]::ToInt64($regions, $at + 16)
        $meta = Read-Bytes $place 65536
        if ([System.Text.Encoding]::ASCII.GetString($meta, 0, 8) -ne 'metadata') { throw 'The metadata of the disk file cannot be read' }
        $at = Find-Entry $meta 32 ([System.BitConverter]::ToUInt16($meta, 10)) 'CAA16737-FA36-4D43-B3B6-33F0AA44E76B'
        if ($at -lt 0) { throw 'The disk file does not say what kind of disk it is' }
        $file = Read-Bytes ($place + [System.BitConverter]::ToUInt32($meta, $at + 16)) 8
        [bool]($file[4] -band 2)
    }
    finally { $stream.Dispose() }
}

function Test-Attached {
    param([string]$Path)
    [bool](Get-DiskImage -ImagePath $Path -ErrorAction Stop).Attached
}

# Why a file must be left alone, or $null. Throws when that cannot be told.
function Get-Hindrance {
    param([System.IO.FileInfo]$File)
    if ($File.Attributes -band [System.IO.FileAttributes]::ReadOnly) { return 'read_only' }
    if (-not (Test-Free $File.FullName)) {
        try { if (Test-Attached $File.FullName) { return 'attached' } } catch { $null = $_ }  # in use is enough to know
        return 'in_use'
    }
    if (Test-Attached $File.FullName) { return 'attached' }
    if (Test-Difference $File.FullName) { return 'difference' }
    $beside = @(Get-ChildItem -LiteralPath $File.DirectoryName -File -Force -ErrorAction Stop |
        Where-Object { $_.Name -match '\.a?vhdx?$' -and $_.FullName -ne $File.FullName })
    if ($beside | Where-Object { $_.Name -match '^((RW|RO)[._-]|Merge\.)|_(ODFC|RW|RO)\.vhdx?$|\.avhdx?$' }) { return 'child_disks' }
    $unsure = $false
    foreach ($other in $beside) {
        try { if (Test-Difference $other.FullName) { return 'child_disks' } } catch { $unsure = $true }
    }
    if ($unsure) { return 'beside' }
    $null
}

if ($P.action -eq 'list') {
    # Links are not followed, so a folder that points elsewhere cannot lead out of the share.
    $waiting = New-Object System.Collections.Generic.Stack[string]
    $waiting.Push($root)
    while ($waiting.Count) {
        $folder = $waiting.Pop()
        try { $entries = @(Get-ChildItem -LiteralPath $folder -Force -ErrorAction Stop) }
        catch { Out-Row ([ordered]@{ unreadable = $folder.Substring($root.Length).TrimStart('\') }); continue }
        foreach ($e in $entries) {
            if ($e.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
            if ($e.PSIsContainer) { $waiting.Push($e.FullName); continue }
            if ($e.Name -notmatch '\.vhdx?$' -or $e.Name -match '^((RW|RO)[._-]|Merge\.)') { continue }
            $row = [ordered]@{ file = $e.FullName.Substring($root.Length).TrimStart('\'); bytes = $e.Length; modified = (ConvertTo-Utc $e.LastWriteTimeUtc) }
            if ($e.Length -ge [long]$P.least) {
                try { $row.hindrance = Get-Hindrance $e }
                catch { $row.error = ($_.Exception.Message -replace '\s+', ' ') }
            }
            Out-Row $row
        }
    }
    Out-Row ([ordered]@{ finished = $true })
    exit
}
if ($P.action -notin 'compact', 'detach') { Stop-Script 'Unknown action' }

if ($P.file -match '(^|\\)\.\.?(\\|$)' -or $P.file -match '[/:*?"<>|%]' -or $P.file -notmatch '\.vhdx?$') { Stop-Script 'Not a container file' }
# Every part of the path is checked, because a link in the middle would lead to another place.
$path = $root
foreach ($part in $P.file.Split('\')) {
    $path = "$path\$part"
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if (-not $item) { Out-Row ([ordered]@{ outcome = 'missing' }); exit }
    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { Out-Row ([ordered]@{ outcome = 'link' }); exit }
}
if ($path -match '[^\x20-\x7e]' -or $path.Contains('"')) { Out-Row ([ordered]@{ outcome = 'name' }); exit }

# The exit code, or $null when it took longer than the limit and was stopped.
function Invoke-DiskPart {
    param([string[]]$Lines, [int]$Seconds)
    $file = [System.IO.Path]::GetTempFileName()
    $tool = $null
    try {
        Set-Content -LiteralPath $file -Value $Lines -Encoding Ascii
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = "$env:SystemRoot\System32\diskpart.exe"
        $start.Arguments = "/s ""$file"""
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $tool = [System.Diagnostics.Process]::Start($start)
        $null = $tool.StandardOutput.ReadToEndAsync()  # a full pipe would make it wait for ever
        if ($tool.WaitForExit($Seconds * 1000)) { return $tool.ExitCode }
        $null
    }
    finally {
        if ($tool) {
            if (-not $tool.HasExited) { try { $tool.Kill(); $null = $tool.WaitForExit(30000) } catch { $null = $_ } }
            $tool.Dispose()
        }
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    }
}

$select = "select vdisk file=""$path"""

# $true or $false, or $null when it cannot be told.
function Get-Attached { try { Test-Attached $path } catch { $null } }
function Remove-Attachment {
    if ((Get-Attached) -eq $false) { return }
    $null = Invoke-DiskPart @($select, 'detach vdisk') 60
}

if ($P.action -eq 'detach') {
    Remove-Attachment
    Out-Row ([ordered]@{ attached = (Get-Attached) })
    exit
}

$why = Get-Hindrance $item
if ($why) { Out-Row ([ordered]@{ outcome = $why }); exit }
$before = $item.Length
$code = $null
try { $code = Invoke-DiskPart @($select, 'attach vdisk readonly', 'compact vdisk', 'detach vdisk') ([int]$P.seconds) }
finally { Remove-Attachment }
$after = (Get-Item -LiteralPath $path -Force).Length
Out-Row ([ordered]@{ outcome = 'finished'; code = $code; before = $before; after = $after; attached = (Get-Attached) })
