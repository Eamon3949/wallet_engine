<#
    wallet_engine launcher.

    Starts the collision engine together with the observability dashboard
    and opens the dashboard in the default browser.

    The script does not touch Clash or any other proxy configuration: the
    engine's HTTP session has ``trust_env`` disabled, so it connects
    directly and never routes traffic through the system proxy.

    Parameters:
        -Port    TCP port for the dashboard. 0 picks a free port.
        -Engine  Path to the engine directory.
        -Python  Path to the Python interpreter.
#>
[CmdletBinding()]
param(
    [int]$Port = 8765,
    [string]$Engine = 'D:\Documents\deepseek-harness\default-workspace\wallet_engine',
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$OutputEncoding = [System.Text.Encoding]::UTF8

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
    $candidate = Get-Command python -ErrorAction SilentlyContinue
    if ($candidate) {
        $Python = $candidate.Source
    } else {
        $fallbacks = @(
            'C:\Users\Administrator\AppData\Local\Programs\Python\Python314\python.exe',
            'C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
        )
        foreach ($f in $fallbacks) {
            if (Test-Path $f) { $Python = $f; break }
        }
    }
}
if (-not $Python) {
    Write-Host '[ERROR] Python not found' -ForegroundColor Red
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
Push-Location -LiteralPath $Engine
try {
    & $Python -m engine.cli run --dashboard-port $Port --selfcheck-interval 3600
} finally {
    Pop-Location
    Remove-Job $browser -ErrorAction SilentlyContinue
}

Write-Host ''
Write-Host '[DONE] engine stopped.' -ForegroundColor Cyan
Read-Host 'press Enter to close'
