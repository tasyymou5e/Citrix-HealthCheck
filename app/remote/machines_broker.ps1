# Runs on a delivery controller. Lists machines, sessions, catalogs and who turned maintenance mode on.
# $P.log_days: how far back to look in the configuration log.
$days = $P.log_days -as [int]
if ($null -eq $days -or $days -lt 1 -or $days -gt 3650) { Stop-Script 'log_days must be a number from 1 to 3650' }
$logLimit = 50000
$noLimit = 10000000
Import-CitrixSnapin

function Read-Part {
    param([string]$Part, [scriptblock]$Script)
    try { & $Script }
    catch { Out-Row ([ordered]@{ row = 'error'; part = $Part; error = ($_.Exception.Message -replace '\s+', ' ') }) }
}

# A property that this Citrix version does not have is left out, so the app can tell it from an empty one.
function Copy-Field {
    param($Row, $From, [string]$Key, [string]$Name, [string]$As = 'text')
    $property = $From.PSObject.Properties[$Name]
    if ($null -eq $property) { return }
    $value = $property.Value
    if ($As -eq 'list') { $Row[$Key] = @($value | Where-Object { $null -ne $_ } | ForEach-Object { [string]$_ }); return }
    if ($null -eq $value) { $Row[$Key] = $null; return }
    $Row[$Key] = switch ($As) {
        'text' { [string]$value }
        'time' { ConvertTo-Utc $value }
        'milliseconds' { if ($value -is [timespan]) { [int64]$value.TotalMilliseconds } else { [int64]$value } }
        'raw' { $value }
    }
}

$script:inMaintenance = @{}

Read-Part 'site' { Out-Row ([ordered]@{ row = 'site'; name = [string](Get-BrokerSite).Name }) }

Read-Part 'machines' {
    Get-AllRecords 'Get-BrokerMachine' @{ SortBy = 'Uid' } -Limit $noLimit | ForEach-Object {
        $row = [ordered]@{ row = 'machine' }
        Copy-Field $row $_ 'uid' 'Uid' 'raw'
        Copy-Field $row $_ 'dns_name' 'DNSName'
        Copy-Field $row $_ 'machine_name' 'MachineName'
        Copy-Field $row $_ 'catalog' 'CatalogName'
        Copy-Field $row $_ 'delivery_group' 'DesktopGroupName'
        Copy-Field $row $_ 'power_state' 'PowerState'
        Copy-Field $row $_ 'registration_state' 'RegistrationState'
        Copy-Field $row $_ 'maintenance' 'InMaintenanceMode' 'raw'
        Copy-Field $row $_ 'hosted_on' 'HostingServerName'
        Copy-Field $row $_ 'agent_version' 'AgentVersion'
        Copy-Field $row $_ 'users' 'AssociatedUserNames' 'list'
        Copy-Field $row $_ 'tags' 'Tags' 'list'
        Copy-Field $row $_ 'image_out_of_date' 'ImageOutOfDate' 'raw'
        Copy-Field $row $_ 'provisioning_type' 'ProvisioningType'
        Copy-Field $row $_ 'last_connection' 'LastConnectionTime' 'time'
        Copy-Field $row $_ 'load_index' 'LoadIndex' 'raw'
        Copy-Field $row $_ 'session_count' 'SessionCount' 'raw'
        Copy-Field $row $_ 'session_support' 'SessionSupport'
        Copy-Field $row $_ 'session_user' 'SessionUserName'
        $row.maintenance_message = $null
        if ($_.MetadataMap) {
            $message = $_.MetadataMap['MaintenanceModeMessage']
            if ($message) { $row.maintenance_message = [string]$message }
        }
        if ($_.InMaintenanceMode) { $script:inMaintenance[[string]$_.MachineName] = $true }
        Out-Row $row
    }
}

Read-Part 'sessions' {
    Get-AllRecords 'Get-BrokerSession' @{ SortBy = 'Uid' } -Limit $noLimit | ForEach-Object {
        $row = [ordered]@{ row = 'session' }
        Copy-Field $row $_ 'uid' 'Uid' 'raw'
        Copy-Field $row $_ 'session_id' 'SessionId' 'raw'
        Copy-Field $row $_ 'dns_name' 'DNSName'
        Copy-Field $row $_ 'machine_name' 'MachineName'
        Copy-Field $row $_ 'catalog' 'CatalogName'
        Copy-Field $row $_ 'delivery_group' 'DesktopGroupName'
        Copy-Field $row $_ 'user' 'UserName'
        Copy-Field $row $_ 'brokering_user' 'BrokeringUserName'
        Copy-Field $row $_ 'state' 'SessionState'
        Copy-Field $row $_ 'app_state' 'AppState'
        Copy-Field $row $_ 'state_changed' 'SessionStateChangeTime' 'time'
        Copy-Field $row $_ 'brokered' 'BrokeringTime' 'time'
        Copy-Field $row $_ 'brokering_duration' 'BrokeringDuration' 'milliseconds'
        Copy-Field $row $_ 'establishment_duration' 'EstablishmentDuration' 'milliseconds'
        Copy-Field $row $_ 'connection_mode' 'ConnectionMode'
        Copy-Field $row $_ 'logon_in_progress' 'LogonInProgress' 'raw'
        Copy-Field $row $_ 'logoff_in_progress' 'LogoffInProgress' 'raw'
        Copy-Field $row $_ 'client_address' 'ClientAddress'
        Copy-Field $row $_ 'protocol' 'Protocol'
        Out-Row $row
    }
}

Read-Part 'catalogs' {
    $catalogs = @(Get-AllRecords 'Get-BrokerCatalog' @{ SortBy = 'Uid' } -Limit $noLimit)
    $cache = @{}
    $problem = $null
    if ($catalogs | Where-Object { [string]$_.ProvisioningType -eq 'MCS' }) {
        try {
            Get-AllRecords 'Get-ProvScheme' @{} -Limit $noLimit | ForEach-Object {
                $property = $_.PSObject.Properties['UseWriteBackCache']
                if ($property) { $cache[[string]$_.ProvisioningSchemeUid] = [bool]$property.Value }
            }
        }
        catch { $problem = $_.Exception.Message -replace '\s+', ' ' }
    }
    foreach ($catalog in $catalogs) {
        $row = [ordered]@{ row = 'catalog'; name = [string]$catalog.Name; write_back_cache = $false }
        if ([string]$catalog.ProvisioningType -eq 'MCS') {
            $id = [string]$catalog.ProvisioningSchemeId
            if ($cache.ContainsKey($id)) { $row.write_back_cache = $cache[$id] }
            else {
                $row.write_back_cache = $null
                $row.error = if ($problem) { $problem } else { 'Citrix did not return the provisioning scheme' }
            }
        }
        Out-Row $row
    }
}

# Newest first. Stops once every machine in maintenance mode has a name beside it.
if ($script:inMaintenance.Count) {
    Read-Part 'maintenance' {
        $since = (Get-Date).AddDays(-$days).ToString('yyyy-MM-dd HH:mm:ss')
        $waiting = $script:inMaintenance.Clone()
        $skip = 0
        do {
            $page = @(Get-LogLowLevelOperation -Filter "StartTime -ge `"$since`"" -SortBy '-StartTime' -MaxRecordCount 1000 -Skip $skip)
            foreach ($operation in $page) {
                foreach ($detail in @($operation.Details)) {
                    if ($null -eq $detail) { continue }
                    $name = [string]$detail.TargetName
                    if ([string]$detail.PropertyName -notin 'MAINTENANCEMODE', 'INMAINTENANCEMODE') { continue }
                    if (-not $waiting.ContainsKey($name) -or [string]$detail.NewValue -notmatch '^\$?(true|1)$') { continue }
                    if (-not $operation.User) { throw 'The Citrix log does not name the user' }
                    Out-Row ([ordered]@{ row = 'maintenance'; machine = $name; user = [string]$operation.User })
                    $waiting.Remove($name)
                }
            }
            $skip += $page.Count
        } while ($waiting.Count -and $page.Count -eq 1000 -and $skip -lt $logLimit)
        if ($waiting.Count -and $page.Count -eq 1000) { throw "Only the newest $logLimit log entries were searched" }
    }
}

Out-Row ([ordered]@{ row = 'done' })
