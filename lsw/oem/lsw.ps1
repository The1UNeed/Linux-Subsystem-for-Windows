# LSW guest bridge for Windows PowerShell 5.1. Keep this file ASCII.
#
# The host starts it as a RemoteApp, one request per connection:
#   powershell.exe ... -File C:\OEM\lsw.ps1 <verb> <token> [argument]
# All three values are lowercase hex or a fixed word chosen by the host.
# The answer goes to the host's private redirected drive as <token>.json:
#   {"ok": true, ...}  or  {"ok": false, "error": "..."}
param([string]$Verb, [string]$Token, [string]$Argument)

$ErrorActionPreference = 'Stop'
$Drive = '\\tsclient\LSW'

# Start menu entries that are not programs: links, documents, uninstallers.
$NotAnApp = '^\w+://|\.(url|website|chm|txt|rtf|pdf|html?)$|\\unins[^\\]*$'

if ($Token -notmatch '^[0-9a-f]{32}\z') { exit 2 }

# The redirected drive can lag a moment behind the start of the session.
for ($i = 0; $i -lt 60 -and -not (Test-Path -LiteralPath $Drive); $i++) {
    Start-Sleep -Milliseconds 500
}

function ConvertTo-Hex([byte[]]$Bytes) {
    -join ($Bytes | ForEach-Object { $_.ToString('x2') })
}

# shell:AppsFolder is the Start menu's "All apps" list: classic shortcuts and
# packaged apps alike. An app id is derived from the entry's shell name, so it
# stays the same across scans and never has to leave Windows in raw form.
function Get-StartApp {
    $sha = [Security.Cryptography.SHA256]::Create()
    $folder = (New-Object -ComObject Shell.Application).NameSpace('shell:AppsFolder')
    foreach ($item in $folder.Items()) {
        $path = [string]$item.Path
        if (-not $path -or $path -match $NotAnApp) { continue }
        $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($path.ToLowerInvariant()))
        [pscustomobject]@{
            Id   = ConvertTo-Hex $hash[0..7]
            Name = [string]$item.Name
            Path = $path
        }
    }
}

# Returns the file opened so that nobody can change it, or nothing when its
# SHA-256 is not the approved one.
function Open-Approved([string]$Path, [string]$Digest) {
    $stream = [IO.File]::Open($Path, 'Open', 'Read', 'Read')
    $actual = ConvertTo-Hex ([Security.Cryptography.SHA256]::Create().ComputeHash($stream))
    if ($actual -eq $Digest) { return $stream }
    $stream.Dispose()
}

$reply = @{ ok = $true }
try {
    switch ($Verb) {
        'scan' {
            $reply.apps = @{}
            foreach ($app in Get-StartApp) { $reply.apps[$app.Id] = $app.Name }
        }
        'launch' {
            $app = Get-StartApp | Where-Object { $_.Id -eq $Argument } | Select-Object -First 1
            if (-not $app) { throw 'This app is no longer installed. Scan Windows again.' }
            # A shell name, not a command line: nothing in it is parsed as arguments.
            [void][Diagnostics.Process]::Start('shell:AppsFolder\' + $app.Path)
        }
        'install' {
            if ($Argument -notmatch '^[0-9a-f]{64}\z') { throw 'Malformed digest.' }
            $folder = Join-Path $env:LOCALAPPDATA 'LSW'
            [void](New-Item -ItemType Directory -Force -Path $folder)
            $exe = Join-Path $folder "$Argument.exe"
            $approved = $null
            if (Test-Path -LiteralPath $exe) { $approved = Open-Approved $exe $Argument }
            if (-not $approved) {
                Copy-Item -LiteralPath (Join-Path $Drive "$Argument.exe") -Destination $exe -Force
                $approved = Open-Approved $exe $Argument
            }
            if (-not $approved) {
                Remove-Item -LiteralPath $exe -Force
                throw 'The copy in Windows does not match the approved SHA-256.'
            }
            # The file stays write-locked from the hash until the process exists.
            try {
                $start = New-Object Diagnostics.ProcessStartInfo $exe
                $start.WorkingDirectory = $folder
                [void][Diagnostics.Process]::Start($start)
            } finally {
                $approved.Dispose()
            }
        }
        default { throw "Unknown request '$Verb'." }
    }
} catch {
    $reply = @{ ok = $false; error = [string]$_.Exception.Message }
}

$json = ConvertTo-Json -InputObject $reply -Depth 3 -Compress
$partial = Join-Path $Drive "$Token.tmp"
[IO.File]::WriteAllText($partial, $json, (New-Object Text.UTF8Encoding $false))
Move-Item -LiteralPath $partial -Destination (Join-Path $Drive "$Token.json") -Force
