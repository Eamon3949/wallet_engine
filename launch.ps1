<#
    wallet_engine launcher.

    Starts the collision engine together with the observability dashboard
    and opens the dashboard in the default browser.

    The script does not touch Clash or any other proxy configuration: the
    engine's HTTP session has ``trust_env`` disabled, so it connects
    directly and never routes traffic through the system proxy.

    The engine directory is derived from this script's own location, so the
    launcher works from a fresh clone without any edits.

    Parameters:
        -Port    TCP port for the dashboard. 0 picks a free port.
        -Engine  Path to the engine directory. Defaults to the folder that
                  contains this script.
        -Python  Path to the Python interpreter. Autodetected when omitted.
#>
[CmdletBinding()]
param(
    [int]$Port = 8765,
    [string]$Engine = '',
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$OutputEncoding = [System.Text.Encoding]::UTF8

# The engine lives next to this script unless told otherwise.
if (-not $Engine) {
    $Engine = Split-Path -Parent $MyInvocation.MyCommand.Path
}
$Engine = (Resolve-Path -LiteralPath $Engine).Path

function Write-Banner {
    param([string]$Text)
    Write-Host ''
    Write-Host ('=' * 62) -ForegroundColor DarkCyan
    Write-Host "  $Text" -ForegroundColor Cyan
    Write-Host ('=' * 62) -ForegroundColor DarkCyan
    Write-Host ''
}

# --- locate the engine ------------------------------------------------
if (-not (Test-Path (Join-Path $Engine 'engine\cli.py'))) {
    Write-Host "[ERROR] engine not found at: $Engine" -ForegroundColor Red
    Write-Host "        edit the -Engine parameter in this script" -ForegroundColor Yellow
    Read-Host "press Enter to close"
    exit 1
}

# --- locate python ----------------------------------------------------
if (-not $Python) {
    # Prefer a launcher on PATH.
    foreach ($name in @('python', 'python3', 'py')) {
        $candidate = Get-Command $name -ErrorAction SilentlyContinue
        if ($candidate) {
            $Python = $candidate.Source
            break
        }
    }
}
if (-not $Python) {
    # Fall back to the usual per-user installation directories.
    $roots = @(
        "$env:LOCALAPPDATA\Programs\Python",
        "$env:LOCALAPPDATA\Programs",
        'C:\Python*',
        "$env:USERPROFILE\AppData\Local\Microsoft\WindowsApps"
    )
    foreach ($root in $roots) {
        $found = Get-ChildItem -Path $root -Filter 'python.exe' -Recurse -Depth 2 -ErrorAction SilentlyContinue |
                 Sort-Object FullName -Descending |
                 Select-Object -First 1
        if ($found) {
            $Python = $found.FullName
            break
        }
    }
}
if (-not $Python) {
    Write-Host '[ERROR] Python not found. Install Python 3.11+ or pass -Python <path>.' -ForegroundColor Red
    Read-Host 'press Enter to close'
    exit 1
}

# The Windows Store stub reports a version but cannot run scripts.
try {
    $version = & $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if (-not $version) {
        Write-Host "[ERROR] could not run: $Python" -ForegroundColor Red
        Read-Host 'press Enter to close'
        exit 1
    }
    $parts = $version.Trim().Split('.')
    if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 11)) {
        Write-Host "[ERROR] Python 3.11+ required, found $version" -ForegroundColor Red
        Read-Host 'press Enter to close'
        exit 1
    }
} catch {
    Write-Host "[ERROR] could not run: $Python" -ForegroundColor Red
    Read-Host 'press Enter to close'
    exit 1
}

# --- pick a free port -------------------------------------------------
function Test-PortInUse {
    param([int]$Number)
    $listener = Get-NetTCPConnection -LocalPort $Number -State Listen -ErrorAction SilentlyContinue
    return [bool]$listener
}

# A previous run may still be shutting down, so give the preferred port a
# moment to clear before deciding it is taken.
for ($wait = 0; $wait -lt 10 -and (Test-PortInUse -Number $Port); $wait++) {
    Start-Sleep -Milliseconds 500
}

if (Test-PortInUse -Number $Port) {
    Write-Host "[INFO] port $Port is busy, looking for a free one..." -ForegroundColor Yellow
    $found = $false
    foreach ($candidate in 8766..8799) {
        if (-not (Test-PortInUse -Number $candidate)) {
            $Port = $candidate
            $found = $true
            break
        }
    }
    if (-not $found) {
        Write-Host '[ERROR] no free port in 8766-8799' -ForegroundColor Red
        Read-Host 'press Enter to close'
        exit 1
    }
}

$url = "http://127.0.0.1:$Port"

Write-Banner 'wallet_engine  -  collision engine + observability dashboard'
Write-Host "  engine     : $Engine" -ForegroundColor Gray
Write-Host "  python     : $Python" -ForegroundColor Gray
Write-Host "  dashboard  : $url" -ForegroundColor Green
Write-Host "  stop       : press Ctrl+C here" -ForegroundColor Gray
Write-Host "  proxy      : direct (Clash untouched)" -ForegroundColor DarkGray
Write-Host ''

# --- open the dashboard once the server is listening ------------------
# The browser is opened from a background job: the main thread is occupied
# by the engine process, and a job gives it its own working directory so
# the engine module still resolves.
$browser = Start-Job -ScriptBlock {
    param($Target)
    for ($i = 0; $i -lt 120; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $probe = Invoke-WebRequest -Uri $Target -UseBasicParsing -TimeoutSec 2
            if ($probe.StatusCode -eq 200) {
                Start-Process $Target
                return $true
            }
        } catch { }
    }
    return $false
} -ArgumentList $url

# --- run the engine in this window ------------------------------------
# The engine is started as a child process so the console keeps streaming
# its output and Ctrl+C reaches it. Waiting on it keeps the window open
# until the engine stops.
Push-Location -LiteralPath $Engine
try {
    # The argument list is passed as one quoted string: Start-Process
    # otherwise splits "-m" from its module argument and Python receives a
    # truncated command line.
    $engineArgs = '-m engine.cli run --dashboard-port {0} --selfcheck-interval 3600' -f $Port

    # Force UTF-8 on the child so the Chinese status lines survive a
    # console with a legacy code page and a redirected output stream.
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'

    $engine = Start-Process -FilePath $Python `
        -ArgumentList $engineArgs `
        -WorkingDirectory $Engine `
        -NoNewWindow `
        -PassThru

    # Give the server a moment to bind the port, then let the browser job
    # take over.
    Start-Sleep -Seconds 2

    while (-not $engine.HasExited) {
        Start-Sleep -Milliseconds 500
    }
    Write-Host ''
    Write-Host "[engine] exited with code $($engine.ExitCode)" -ForegroundColor DarkGray
} finally {
    Pop-Location
    Remove-Job $browser -ErrorAction SilentlyContinue
}

Write-Host ''
Write-Host '[DONE] engine stopped.' -ForegroundColor Cyan
Read-Host 'press Enter to close'
