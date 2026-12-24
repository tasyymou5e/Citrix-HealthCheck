# Runs on a PVS server. Reads one part of the farm through the Citrix.PVS.SnapIn on the local SOAP service.
# $P.read: farm, servers, vdisks or devices. The connection is the session default and is never saved.

function Import-PvsTools {
    $name = 'Citrix.PVS.SnapIn'
    $problem = $null
    if (Get-PSSnapin -Registered -Name $name -ErrorAction SilentlyContinue) {
        try { Add-PSSnapin -Name $name -ErrorAction Stop; return }
        catch { $problem = $_.Exception.Message -replace '\s+', ' ' }
    }
    # The console installs the file, but registering it as a snap-in is a separate step that is often skipped.
    $dll = Join-Path $env:ProgramFiles 'Citrix\Provisioning Services Console\Citrix.PVS.SnapIn.dll'
    if (Test-Path -LiteralPath $dll) {
        try { Import-Module -Name $dll -ErrorAction Stop; return }
        catch { $problem = $_.Exception.Message -replace '\s+', ' ' }
    }
    if ($problem) { Stop-Script "The PVS PowerShell snap-in could not be loaded: $problem" 'missing_tool' }
    Stop-Script 'The PVS PowerShell snap-in (Citrix.PVS.SnapIn) is not installed. Install the Provisioning Services console on this server.' 'missing_tool'
}

function ConvertTo-Text { param($Value) if ($null -eq $Value) { return $null } [string]$Value }
function Get-Reason { param($Record) $Record.Exception.Message -replace '\s+', ' ' }

# The snap-in row goes out first, so a farm that does not answer is not mistaken for missing tools.
function Write-Farm {
    Out-Row ([ordered]@{ key = 'snapin'; value = $true })
    try {
        $farm = Get-PvsFarm
        if ($null -eq $farm) { throw 'Citrix returned no farm. Check that the account is a PVS administrator.' }
    }
    catch {
        Out-Row ([ordered]@{ key = 'farm'; error = "The PVS farm could not be read: $(Get-Reason $_)" })
        return
    }
    Read-Value 'FarmName' { ConvertTo-Text $farm.FarmName }
    Read-Value 'DatabaseServerName' { ConvertTo-Text $farm.DatabaseServerName }
    Read-Value 'DatabaseName' { ConvertTo-Text $farm.DatabaseName }
    Read-Value 'OfflineDatabaseSupportEnabled' { $farm.OfflineDatabaseSupportEnabled }
    Read-Value 'LicenseServer' { ConvertTo-Text $farm.LicenseServer }
}

function Write-Servers {
    foreach ($server in @(Get-PvsServer)) {
        $row = [ordered]@{ row = 'server'; name = (ConvertTo-Text $server.ServerName) }
        try {
            $state = Get-PvsServerStatus -ServerName $server.ServerName
            $row.status = $state.Status
            $row.device_count = $state.DeviceCount
        }
        catch { $row.error = Get-Reason $_ }
        Out-Row $row
    }
}

function Get-VersionRows {
    param($Disk)
    foreach ($v in @(Get-PvsDiskVersion -Name $Disk.Name -SiteName $Disk.SiteName -StoreName $Disk.StoreName)) {
        [ordered]@{
            version = $v.Version; file = (ConvertTo-Text $v.DiskFileName); device_count = $v.DeviceCount
            created = (ConvertTo-Text $v.CreateDate); good = $v.GoodInventoryStatus
        }
    }
}

function Write-Disks {
    foreach ($site in @(Get-PvsSite)) {
        try { $disks = @(Get-PvsDiskInfo -SiteName $site.SiteName) }
        catch {
            Out-Row ([ordered]@{ row = 'site_error'; site = [string]$site.SiteName; error = (Get-Reason $_) })
            continue
        }
        foreach ($disk in $disks) {
            $row = [ordered]@{
                row = 'vdisk'; name = (ConvertTo-Text $disk.Name); site = (ConvertTo-Text $disk.SiteName)
                store = (ConvertTo-Text $disk.StoreName); write_cache_type = $disk.WriteCacheType
                subnet_affinity = $disk.SubnetAffinity; server = (ConvertTo-Text $disk.ServerName)
            }
            try { $row.versions = @(Get-VersionRows $disk) }
            catch { $row.versions_error = Get-Reason $_ }
            Out-Row $row
        }
    }
}

function Write-Devices {
    foreach ($site in @(Get-PvsSite)) {
        try {
            foreach ($disk in @(Get-PvsDiskInfo -SiteName $site.SiteName)) {
                Out-Row ([ordered]@{ row = 'disk_type'; id = [string]$disk.DiskLocatorId; type = $disk.WriteCacheType })
            }
        }
        catch { Out-Row ([ordered]@{ row = 'site_error'; site = [string]$site.SiteName; error = (Get-Reason $_) }) }
    }
    foreach ($device in @(Get-PvsDeviceInfo)) {
        Out-Row ([ordered]@{
                row = 'device'; name = (ConvertTo-Text $device.Name); mac = (ConvertTo-Text $device.DeviceMac)
                domain = (ConvertTo-Text $device.DomainName); site = (ConvertTo-Text $device.SiteName)
                collection = (ConvertTo-Text $device.CollectionName); template = $device.Template
                active = $device.Active; status = (ConvertTo-Text $device.Status)
                disk_file = (ConvertTo-Text $device.DiskFileName); disk_version = $device.DiskVersion
                disk_id = (ConvertTo-Text $device.DiskLocatorId); server = (ConvertTo-Text $device.ServerName)
            })
    }
}

Import-PvsTools
try {
    switch ($P.read) {
        'farm' { Write-Farm }
        'servers' { Write-Servers }
        'vdisks' { Write-Disks }
        'devices' { Write-Devices }
        default { Stop-Script 'Unknown part of the farm' }
    }
}
catch { Stop-Script "The PVS farm could not be read: $(Get-Reason $_)" }
