# Reads licences. $P.read: 'pools' runs on the licence server itself and reads its CIM classes.
# 'inventory' asks the licensing web service at $P.address through the Citrix licensing snap-in.

function Get-Reason { param($Record) $Record.Exception.Message -replace '\s+', ' ' }

function Write-Pools {
    try { $pools = @(Get-CimInstance -Namespace 'ROOT\CitrixLicensing' -ClassName 'Citrix_GT_License_Pool' -OperationTimeoutSec 60 -ErrorAction Stop) }
    catch {
        $row = [ordered]@{ key = 'pools'; error = (Get-Reason $_) }
        $row.absent = [string]$_.Exception.NativeErrorCode -in 'InvalidNamespace', 'InvalidClass'
        Out-Row $row
        return
    }
    Out-Row ([ordered]@{ key = 'pools'; value = $pools.Count })
    # PowerShell answers .Count on any object, so a missing property must be looked for by name.
    foreach ($pool in $pools) {
        $row = [ordered]@{ row = 'pool' }
        foreach ($pair in @(@('product', 'PLD'), @('count', 'Count'), @('in_use', 'InUseCount'), @('overdraft', 'Overdraft'))) {
            $property = $pool.PSObject.Properties[$pair[1]]
            $row[$pair[0]] = if ($null -ne $property) { $property.Value } else { $null }
        }
        Out-Row $row
    }
}

function Select-Text { param($First, $Second) if ([string]$First) { return [string]$First }; [string]$Second }

# Licence dates are whole days, so they are not moved to another time zone. Text that is no date stays as it is.
function ConvertTo-Day {
    param($Value)
    if ($null -eq $Value) { return $null }
    try { ([datetime]$Value).ToString('yyyy-MM-dd') + 'T00:00:00Z' } catch { [string]$Value }
}

function Write-Licenses {
    param([string]$Source, [object[]]$Items)
    $number = 0
    foreach ($item in $Items) {
        $number++
        $row = [ordered]@{ row = 'license'; source = $Source; number = $number }
        $row.product = Select-Text $item.LocalizedLicenseProductName $item.LicenseProductName
        $row.edition = Select-Text $item.LicenseLocalizedEdition $item.LicenseEdition
        $row.type = Select-Text $item.LocalizedLicenseType $item.LicenseType
        $row.available = $item.LicensesAvailable
        $row.in_use = $item.LicensesInUse
        $support = if ($Source -eq 'las') { $item.LicenseSubscriptionAdvantageDate } else { $item.LicenseCustomerSuccessServicesDate }
        foreach ($pair in @(@('expires', $item.LicenseExpirationDate), @('support_until', $support))) {
            $row[$pair[0]] = ConvertTo-Day $pair[1]
        }
        Out-Row $row
    }
}

function Get-CertificateHash {
    param($Certificate)
    if ($null -ne $Certificate.PSObject.Properties['CertHash']) { return $Certificate.CertHash }
    $Certificate.GetCertHashString()
}

function Write-Inventory {
    Import-CitrixSnapin 'Citrix.Licensing.Admin.*'
    $ask = @{ AdminAddress = [string]$P.address; ErrorAction = 'Stop' }
    try { $ask.CertHash = Get-CertificateHash (Get-LicCertificate @ask) }
    catch { Out-Row ([ordered]@{ key = 'certificate'; error = (Get-Reason $_) }); return }
    Out-Row ([ordered]@{ key = 'certificate'; value = $true })

    if (Get-Command -Name 'Get-LicLasInventory' -ErrorAction SilentlyContinue) {
        try {
            $items = @(Get-LicLasInventory @ask | Where-Object { $null -ne $_ })
            if ($items.Count) { Write-Licenses 'las' $items; return }
        }
        catch { Out-Row ([ordered]@{ key = 'las_inventory'; error = (Get-Reason $_) }) }
    }
    try { Write-Licenses 'inventory' @(Get-LicInventory @ask | Where-Object { $null -ne $_ }) }
    catch { Out-Row ([ordered]@{ key = 'inventory'; error = (Get-Reason $_) }) }
}

switch ($P.read) {
    'pools' { Write-Pools }
    'inventory' { Write-Inventory }
    default { Stop-Script 'Unknown part of the licence data' }
}
