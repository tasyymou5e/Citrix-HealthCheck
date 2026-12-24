# Runs on a machine with a Citrix session. Returns the text of ctxsession.exe; the app reads it.
$folders = @($env:ProgramFiles, ${env:ProgramFiles(x86)}) | Where-Object { $_ } | Select-Object -Unique
$tool = $folders | ForEach-Object { Join-Path $_ 'Citrix\HDX\bin\CtxSession.exe' } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $tool) { Stop-Script 'ctxsession.exe was not found on this machine' 'missing_tool' }

Read-Value 'ctxsession' {
    # In Windows PowerShell 5.1 a line on the error stream would stop the script under 'Stop'.
    $ErrorActionPreference = 'Continue'
    $lines = @(& $tool '/v' 2>&1 | ForEach-Object { [string]$_ })
    $text = ($lines -join "`n").Trim()
    if ($LASTEXITCODE -ne 0) { throw "ctxsession.exe ended with code $LASTEXITCODE. $text" }
    @{ text = $text }
}
