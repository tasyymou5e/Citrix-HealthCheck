# Whether FSLogix can shrink containers by itself at sign-out on this session host. Read-only.
foreach ($name in 'defragsvc', 'smphost') {
    Read-Value "service:$name" {
        $s = Get-CimInstance Win32_Service -Filter "Name='$name'" -ErrorAction Stop
        if ($s) { $s.StartMode }
    }
}
Read-Value 'version' { (Get-ItemProperty 'HKLM:\SOFTWARE\FSLogix\Apps' -ErrorAction Stop).InstallVersion }
# FSLogix reads this setting in one place only. In the others it is a common mistake that has no effect.
Read-Value 'compact_disk' {
    $v = (Get-ItemProperty 'HKLM:\SOFTWARE\FSLogix\Apps' -ErrorAction Stop).VHDCompactDisk
    if ($null -ne $v) { [int]$v }
}
Read-Value 'compact_disk_elsewhere' {
    @(foreach ($key in 'HKLM:\SOFTWARE\FSLogix\Profiles', 'HKLM:\SOFTWARE\Policies\FSLogix\Profiles') {
        if ($null -ne (Get-ItemProperty $key -ErrorAction SilentlyContinue).VHDCompactDisk) { $key }
    }) -join ', '
}
Read-Value 'log' {
    $folder = 'C:\ProgramData\FSLogix\Logs\Profile'
    if (-not (Test-Path $folder)) { return }
    $file = Get-ChildItem $folder -Filter '*.log' -ErrorAction Stop | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $file) { return }
    $lines = @(Select-String -LiteralPath $file.FullName -Pattern 'compact|VHDCompactDisk|SizeOnDisk|defrag|smphost' -ErrorAction Stop)
    @{ file = $file.Name; matches = $lines.Count; errors = @($lines | Where-Object { $_.Line -match 'ERROR|fail' }).Count }
}
