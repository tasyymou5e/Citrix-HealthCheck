# Which profile engines this session host is set up to use. Reads registry values and service states only.
function Get-RegistryValue {
    param([string]$Path, [string]$Name)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $item = Get-Item -LiteralPath $Path
    if (@($item.GetValueNames()) -notcontains $Name) { return $null }
    # A path such as \\server\share\%username% must stay as it was written.
    $item.GetValue($Name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
}

$citrix = 'HKLM:\SOFTWARE\Policies\Citrix\UserProfileManager'
Read-Value 'fslogix_enabled' { Get-RegistryValue 'HKLM:\SOFTWARE\FSLogix\Profiles' 'Enabled' }
Read-Value 'odfc_enabled' { Get-RegistryValue 'HKLM:\SOFTWARE\FSLogix\ODFC' 'Enabled' }
Read-Value 'odfc_policy_enabled' { Get-RegistryValue 'HKLM:\SOFTWARE\Policies\FSLogix\ODFC' 'Enabled' }
Read-Value 'cpm_active' { Get-RegistryValue $citrix 'ServiceActive' }
Read-Value 'cpm_store' { Get-RegistryValue $citrix 'PathToUserStore' }
Read-Value 'cpm_container' { Get-RegistryValue $citrix 'EnableProfileContainer' }
foreach ($name in 'frxsvc', 'ctxProfile') {
    Read-Value "service:$name" {
        $service = @(Get-Service | Where-Object { $_.Name -eq $name })
        if ($service.Count -eq 0) { 'Not installed' } else { [string]$service[0].Status }
    }
}
