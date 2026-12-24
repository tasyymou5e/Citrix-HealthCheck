# Runs on a Delivery Controller. Reads one part of the site through the Citrix PowerShell snap-ins.
# $P.read: site, audit, catalogs, groups, tags, failures or hypervisors.
# $P.days, $P.hours: how far back to read. A property this Citrix version does not have is left out of the row.
Import-CitrixSnapin
$agentPages = 1000
$noLimit = 10000000  # the logs of a large site hold more than the usual limit

function Get-Reason { param($Record) $Record.Exception.Message -replace '\s+', ' ' }

function ConvertTo-Plain {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value.GetType().IsPrimitive) { return $Value }
    if ($Value -is [datetime]) {
        # A date without a time is that day everywhere, so it is not moved to another time zone.
        if ($Value.TimeOfDay.Ticks -eq 0) { return $Value.ToString('yyyy-MM-dd') + 'T00:00:00Z' }
        return ConvertTo-Utc $Value
    }
    if ($Value -is [timespan]) { return $Value.TotalSeconds }
    if ($Value -is [array]) { return , @($Value | ForEach-Object { [string]$_ }) }
    [string]$Value
}

function Select-Fields {
    param($Object, [string[]]$Names)
    $row = [ordered]@{}
    foreach ($name in $Names) {
        if ($null -ne $Object.PSObject.Properties[$name]) { $row[$name] = ConvertTo-Plain $Object.$name }
    }
    $row
}

function Get-MaintenanceMessage {
    param($Object)
    if ($null -eq $Object.MetadataMap) { return '' }
    foreach ($name in $Object.MetadataMap.Keys) {
        if ($name -eq 'MaintenanceModeMessage') { return [string]$Object.MetadataMap[$name] }
    }
    ''
}

function Write-Controllers {
    $names = 'DNSName', 'MachineName', 'ControllerVersion', 'State', 'DesktopsRegistered', 'ActiveSiteServices',
        'LasConnectionStatus', 'LasActivationStatus', 'LasActivationExpiry'
    try {
        foreach ($one in @(Get-AllRecords 'Get-BrokerController')) {
            $row = Select-Fields $one $names
            $row.row = 'controller'
            Out-Row $row
        }
    }
    catch { Out-Row ([ordered]@{ key = 'controllers'; error = (Get-Reason $_) }) }
}

function Write-Site {
    Read-Value 'site' {
        $site = Get-BrokerSite
        if ($null -eq $site) { throw 'Citrix returned no site. Check that the account is a Citrix administrator.' }
        Select-Fields $site @('Name', 'LicenseServerName', 'LicenseServerPort', 'LicenseEdition', 'LicenseModel',
            'LicensingGracePeriodActive', 'LicensingGraceHoursLeft', 'ConnectionLeasingEnabled', 'LocalHostCacheEnabled',
            'LicensedSessionsActive', 'LicensingBurnInDate', 'LicensingBurnIn')
    }
    # A SQL sign-in can put a password in this text. It must never leave the server.
    Read-Value 'database' {
        $text = [string](Get-BrokerDBConnection)
        if (-not $text) { return '' }
        $parts = New-Object System.Data.Common.DbConnectionStringBuilder
        $parts.set_ConnectionString($text)
        foreach ($name in 'Password', 'Pwd') { [void]$parts.Remove($name) }
        $parts.get_ConnectionString()
    }
    Read-Value 'snapins' { , @(Get-PSSnapin -Name 'Citrix.*' | ForEach-Object { [string]$_.Name } | Sort-Object) }
    Write-Controllers
}

# The filter reads one day more than asked, so a time zone difference cannot hide an entry. The exact time is then applied here.
function Get-DateFilter { param([string]$Property, [datetime]$Since) "$Property -ge '{0:yyyy-MM-dd HH:mm:ss}'" -f $Since.AddDays(-1) }

function Write-Audit {
    $since = (Get-Date).AddDays(-[int]$P.days)
    $query = @{ Filter = (Get-DateFilter 'StartTime' $since); SortBy = 'StartTime' }
    Get-AllRecords 'Get-LogLowLevelOperation' $query -Limit $noLimit | ForEach-Object {
        $entry = $_
        if ($entry.StartTime -lt $since) { return }
        foreach ($detail in @($entry.Details)) {
            if ($null -eq $detail -or $detail.PropertyName -notin 'MAINTENANCEMODE', 'INMAINTENANCEMODE') { continue }
            Out-Row ([ordered]@{
                    row = 'change'; user = [string]$entry.User; property = [string]$detail.PropertyName
                    target_type = [string]$detail.TargetType; target = [string]$detail.TargetName
                    new_value = [string]$detail.NewValue; previous_value = [string]$detail.PreviousValue
                    started = (ConvertTo-Utc $entry.StartTime); ended = (ConvertTo-Utc $entry.EndTime)
                })
        }
    }
}

# Machine counts by one property, as {value: count}. Citrix counts them, so large sites stay quick.
function Get-Counts {
    param([hashtable]$Of, [string]$Property)
    $counts = [ordered]@{}
    foreach ($group in (Get-AllRecords 'Group-BrokerMachine' ($Of + @{ Property = $Property; SortBy = 'Name' }) $agentPages)) {
        $counts[[string]$group.Name] = [int]$group.Count
    }
    $counts
}

function Add-Counts {
    param($Row, [string]$Name, [hashtable]$Of, [string]$Property)
    try { $Row[$Name] = Get-Counts $Of $Property } catch { $Row["${Name}_error"] = Get-Reason $_ }
}

function Write-Catalogs {
    $catalogs = @(Get-AllRecords 'Get-BrokerCatalog' @{ SortBy = 'Uid' })
    $schemes = @{}; $problem = $null
    if (@($catalogs | Where-Object { $_.ProvisioningType -eq 'MCS' }).Count) {
        try { foreach ($scheme in (Get-AllRecords 'Get-ProvScheme')) { $schemes[[string]$scheme.ProvisioningSchemeUid] = $scheme } }
        catch { $problem = Get-Reason $_ }
    }
    $names = 'Name', 'AssignedCount', 'UnassignedCount', 'UsedCount', 'AvailableUnassignedCount', 'MinimumFunctionalLevel', 'AllocationType', 'ProvisioningType'
    $details = 'ProvisioningSchemeName', 'HostingUnitName', 'IdentityPoolName', 'CpuCount', 'MemoryMB', 'DiskSize', 'CleanOnBoot',
        'MasterImageVM', 'MasterImageVMDate', 'UseFullDiskCloneProvisioning', 'UseWriteBackCache', 'WriteBackCacheMemorySize', 'WriteBackCacheDiskSize'
    foreach ($catalog in $catalogs) {
        $row = Select-Fields $catalog $names
        $row.row = 'catalog'
        Add-Counts $row 'versions' @{ CatalogUid = $catalog.Uid } 'AgentVersion'
        if ($catalog.ProvisioningType -eq 'MCS') {
            $scheme = $schemes[[string]$catalog.ProvisioningSchemeId]
            if ($null -ne $scheme) { $row.scheme = Select-Fields $scheme $details }
            elseif ($problem) { $row.scheme_error = $problem }
            else { $row.scheme_error = 'Citrix returned no provisioning scheme for this catalog' }
        }
        Out-Row $row
    }
}

function Write-Groups {
    $names = 'Name', 'PublishedName', 'TotalDesktops', 'DesktopsAvailable', 'DesktopsInUse', 'DesktopsUnregistered', 'DesktopKind',
        'SessionSupport', 'ShutdownDesktopsAfterUse', 'MinimumFunctionalLevel', 'Enabled', 'InMaintenanceMode'
    $unused = "LastConnectionTime -lt '-$([int]$P.days)'"
    foreach ($group in (Get-AllRecords 'Get-BrokerDesktopGroup' @{ SortBy = 'Uid' })) {
        $row = Select-Fields $group $names
        $row.row = 'group'
        $row.message = Get-MaintenanceMessage $group
        $of = @{ DesktopGroupUid = $group.Uid }
        Add-Counts $row 'versions' $of 'AgentVersion'
        Add-Counts $row 'power' $of 'PowerState'
        Add-Counts $row 'maintenance' $of 'InMaintenanceMode'
        Add-Counts $row 'unused' ($of + @{ Filter = $unused }) 'DesktopGroupUid'
        Out-Row $row
    }
}

function Write-Tags {
    foreach ($tag in (Get-AllRecords 'Get-BrokerTag' @{ SortBy = 'Uid' })) {
        $row = Select-Fields $tag @('Name', 'Description')
        $row.row = 'tag'
        Out-Row $row
    }
}

function Write-Failures {
    $since = (Get-Date).AddHours(-[int]$P.hours)
    $query = @{ Filter = (Get-DateFilter 'BrokeringTime' $since); SortBy = 'Uid' }
    $names = 'MachineDNSName', 'MachineName', 'BrokeringTime', 'ConnectionFailureReason', 'BrokeringUserName', 'BrokeringUserUPN'
    Get-AllRecords 'Get-BrokerConnectionLog' $query -Limit $noLimit | ForEach-Object {
        $entry = $_
        if ($entry.BrokeringTime -lt $since) { return }
        if ($null -eq $entry.ConnectionFailureReason -or [string]$entry.ConnectionFailureReason -eq 'None') { return }
        $row = Select-Fields $entry $names
        $row.row = 'failure'
        Out-Row $row
    }
}

function Write-Hypervisors {
    $names = 'Name', 'State', 'IsReady', 'MachineCount', 'FaultState', 'FaultReason', 'TimeFaultStateEntered', 'FaultStateDuration'
    foreach ($connection in (Get-AllRecords 'Get-BrokerHypervisorConnection' @{ SortBy = 'Uid' })) {
        $row = Select-Fields $connection $names
        $row.row = 'hypervisor'
        $row.message = Get-MaintenanceMessage $connection
        Out-Row $row
    }
}

try {
    switch ($P.read) {
        'site' { Write-Site }
        'audit' { Write-Audit }
        'catalogs' { Write-Catalogs }
        'groups' { Write-Groups }
        'tags' { Write-Tags }
        'failures' { Write-Failures }
        'hypervisors' { Write-Hypervisors }
        default { Stop-Script 'Unknown part of the site' }
    }
}
catch { Stop-Script "Citrix could not read the $($P.read): $(Get-Reason $_)" }
