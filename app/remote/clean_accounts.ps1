# Whether the accounts that profile folders are named after still exist. Runs on a domain controller. Read-only.
# It asks the global catalog on the server itself, so every domain of the forest counts.
try { Import-Module ActiveDirectory -ErrorAction Stop }
catch { Stop-Script 'The Active Directory PowerShell module is not on this server. Enter a domain controller' 'missing_tool' }
$catalog = 'localhost:3268'

Read-Value 'forest' {
    $me = Get-ADDomainController -Identity $env:COMPUTERNAME -Server localhost
    $own = @((Get-ADForest -Server localhost).Domains | ForEach-Object { $_.ToLowerInvariant() })
    $outside = 0
    foreach ($t in @(Get-ADObject -LDAPFilter '(objectClass=trustedDomain)' -SearchBase '' -Server $catalog -Properties trustPartner)) {
        if (-not $t.trustPartner) { throw 'A trust could not be read' }
        if ($own -notcontains ([string]$t.trustPartner).ToLowerInvariant()) { $outside++ }
    }
    @{ global_catalog = [bool]$me.IsGlobalCatalog; outside_trusts = $outside }
}

function Protect-Value {
    param([string]$Text)
    $out = New-Object System.Text.StringBuilder
    foreach ($c in $Text.ToCharArray()) {
        if ('\*()'.IndexOf($c) -ge 0 -or [int]$c -lt 32) { [void]$out.AppendFormat('\{0:x2}', [int]$c) }
        else { [void]$out.Append($c) }
    }
    $out.ToString()
}

foreach ($name in @($P.names)) {
    try {
        $v = Protect-Value $name
        if ($name -match '^S-1-\d+(-\d+)+$') { $which = "(objectSid=$v)" }
        else { $which = "(|(sAMAccountName=$v)(cn=$v)(displayName=$v)(userPrincipalName=$v@*)(mail=$v@*))" }
        $filter = "(&(objectCategory=person)(objectClass=user)$which)"
        $enabled = 0; $disabled = 0; $unclear = 0
        foreach ($u in @(Get-ADUser -LDAPFilter $filter -SearchBase '' -Server $catalog -Properties userAccountControl)) {
            if ($null -eq $u.userAccountControl) { $unclear++ }
            elseif ($u.userAccountControl -band 2) { $disabled++ }
            else { $enabled++ }
        }
        Out-Row ([ordered]@{ name = $name; enabled = $enabled; disabled = $disabled; unclear = $unclear })
    }
    catch { Out-Row ([ordered]@{ name = $name; error = ($_.Exception.Message -replace '\s+', ' ') }) }
}
