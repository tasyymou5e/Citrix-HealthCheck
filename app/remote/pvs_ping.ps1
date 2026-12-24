# Runs on a PVS server. Pings $P.names together and reports each reply, for example Success or TimedOut.
$pending = foreach ($name in @($P.names)) {
    $sender = New-Object System.Net.NetworkInformation.Ping
    try { @{ name = $name; task = $sender.SendPingAsync([string]$name, 1000) } }
    catch { @{ name = $name; problem = $_.Exception.Message } }
}
foreach ($one in @($pending)) {
    Read-Value $one.name {
        if ($one.problem) { throw $one.problem }
        try { [string]$one.task.GetAwaiter().GetResult().Status }
        catch { throw $_.Exception.GetBaseException().Message }
    }
}
