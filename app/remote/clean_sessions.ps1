# Who has a session now, also disconnected ones: their profiles are in use. Read-only.
# Pages follow the Uid and not a position: a session that ends between two pages would shift the positions,
# and one person would be missed.
Import-CitrixSnapin 'Citrix.Broker.*'
Read-Value 'sessions' {
    $names = New-Object System.Collections.Generic.List[string]
    $unnamed = 0
    $last = [long]-1
    do {
        $page = @(Get-BrokerSession -Filter "Uid -gt $last" -SortBy 'Uid' -MaxRecordCount 1000 -ErrorAction Stop)
        foreach ($s in $page) {
            if ([long]$s.Uid -le $last) { throw 'The list of sessions came back out of order, so it may not be whole' }
            $last = [long]$s.Uid
            $found = @($s.UserName, $s.BrokeringUserName, $s.UserSID, $s.BrokeringUserSID, $s.UserUPN, $s.BrokeringUserUPN) | Where-Object { $_ }
            if (-not $found) { $unnamed++ }
            foreach ($name in $found) { $names.Add([string]$name) }
            if ($s.UserFullName) { $names.Add([string]$s.UserFullName) }
        }
    } while ($page.Count -eq 1000)
    @{ names = @($names | Sort-Object -Unique); unnamed = $unnamed }
}
