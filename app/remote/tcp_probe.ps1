# Times TCP connections from this computer to $P.targets ({key, host, port}), and pings those without a port.
# Sends no data after connecting.
# value.times holds milliseconds, or null for an attempt that failed. The name lookup is not timed.
foreach ($target in @($P.targets)) {
    Read-Value ([string]$target.key) {
        $address = $null
        if (-not [System.Net.IPAddress]::TryParse([string]$target.host, [ref]$address)) {
            try { $address = @([System.Net.Dns]::GetHostAddresses([string]$target.host))[0] } catch { $address = $null }
            if ($null -eq $address) { throw "The name $($target.host) could not be found" }
        }
        $times = New-Object System.Collections.ArrayList
        for ($i = 0; $i -lt [int]$P.attempts; $i++) {
            if ($i -gt 0) { Start-Sleep -Milliseconds 100 }
            if (-not $target.port) {
                $ping = New-Object System.Net.NetworkInformation.Ping
                $watch = [System.Diagnostics.Stopwatch]::StartNew()
                $took = $null
                try {
                    $reply = $ping.Send($address, [int]$P.timeout_ms)
                    if ($reply.Status -eq [System.Net.NetworkInformation.IPStatus]::Success) {
                        $took = [math]::Round($watch.Elapsed.TotalMilliseconds, 2)
                    }
                }
                catch { $took = $null }
                finally { $ping.Dispose() }
                [void]$times.Add($took)
                continue
            }
            $client = New-Object System.Net.Sockets.TcpClient($address.AddressFamily)
            $watch = [System.Diagnostics.Stopwatch]::StartNew()
            $took = $null
            try {
                $pending = $client.BeginConnect($address, [int]$target.port, $null, $null)
                if ($pending.AsyncWaitHandle.WaitOne([int]$P.timeout_ms)) {
                    $elapsed = $watch.Elapsed.TotalMilliseconds
                    $client.EndConnect($pending)
                    $took = [math]::Round($elapsed, 2)
                }
            }
            catch { $took = $null }
            finally { $client.Close() }
            [void]$times.Add($took)
        }
        @{ times = $times.ToArray() }
    }
}
