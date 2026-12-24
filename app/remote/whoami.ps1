# Proves the account works on this server. Reads nothing else.
Out-Row ([ordered]@{ user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name; computer = $env:COMPUTERNAME })
