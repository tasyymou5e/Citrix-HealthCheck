# Sent ahead of every script. Windows PowerShell 5.1. Read-only: no script may change a server, except clean_containers.ps1.
# $P holds the parameters. Every script writes JSON lines with Out-Row and nothing else.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[System.Threading.Thread]::CurrentThread.CurrentCulture = [cultureinfo]::InvariantCulture

function Out-Row {
    param([Parameter(Mandatory)][System.Collections.IDictionary]$Row)
    ConvertTo-Json -InputObject $Row -Depth 6 -Compress
}

# One reading. Any failure becomes {key, error}, never a zero or an empty value.
# A block that returns nothing gives value null; the caller decides what that means.
function Read-Value {
    param([Parameter(Mandatory)][string]$Key, [Parameter(Mandatory)][scriptblock]$Script)
    try {
        $value = & $Script
        if ($null -eq $value) { $value = $null }  # 5.1 would write a block with no output as {}
        Out-Row ([ordered]@{ key = $Key; value = $value })
    }
    catch {
        Out-Row ([ordered]@{ key = $Key; error = ($_.Exception.Message -replace '\s+', ' ') })
    }
}

# Stops the script with a reason the app shows. Kind: denied, missing_tool or script.
function Stop-Script {
    param([string]$Message, [string]$Kind = 'script')
    Out-Row ([ordered]@{ fatal = $Message; kind = $Kind })
    exit
}

function ConvertTo-Utc { param($Date) if ($null -eq $Date) { return $null } ([datetime]$Date).ToUniversalTime().ToString('o') }

function Import-CitrixSnapin {
    param([string]$Pattern = 'Citrix.*')
    $found = @(Get-PSSnapin -Registered -Name $Pattern -ErrorAction SilentlyContinue)
    if (-not $found) { Stop-Script "The Citrix PowerShell tools ($Pattern) are not installed on this server" 'missing_tool' }
    Add-PSSnapin -Name $found.Name -ErrorAction SilentlyContinue
}

# Citrix commands return 250 records unless told otherwise. This reads every page.
# A list that stops at the limit is an error, so it can never pass for the whole list.
function Get-AllRecords {
    param([Parameter(Mandatory)][string]$Command, [hashtable]$Arguments = @{}, [int]$PageSize = 1000, [int]$Limit = 100000)
    $skip = 0
    do {
        $page = @(& $Command @Arguments -MaxRecordCount $PageSize -Skip $skip -ErrorAction Stop)
        $page
        $skip += $page.Count
    } while ($page.Count -eq $PageSize -and $skip -lt $Limit)
    if ($page.Count -eq $PageSize) { throw "There are $skip or more records, which is too many to read" }
}
