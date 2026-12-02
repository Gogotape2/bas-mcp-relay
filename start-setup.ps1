param(
    [switch]$NoBrowser,
    [switch]$Panel,
    [switch]$Check,
    [switch]$NoLaunch,
    [string[]]$Client = @()
)
$ErrorActionPreference = 'Stop'
$relayFolder = $PSScriptRoot
$relayPython = $null

function Test-RelayPython([string]$executable, [string[]]$prefix = @()) {
    try {
        $relayVersion = & $executable @prefix -c 'import sys; print(sys.executable if sys.version_info >= (3,11) else str())' 2>$null
        if ($LASTEXITCODE -eq 0 -and $relayVersion -and (Test-Path -LiteralPath $relayVersion.Trim())) {
            return $relayVersion.Trim()
        }
    } catch {}
    return $null
}

function Find-RelayPython {
    $relayLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($relayLauncher) {
        $relayFound = Test-RelayPython $relayLauncher.Source @('-3')
        if ($relayFound) { return $relayFound }
    }
    foreach ($relayName in @('python.exe','python3.exe')) {
        $relayCommand = Get-Command $relayName -ErrorAction SilentlyContinue
        if ($relayCommand -and $relayCommand.Source -notmatch '\\WindowsApps\\') {
            $relayFound = Test-RelayPython $relayCommand.Source
            if ($relayFound) { return $relayFound }
        }
    }
    $relayRoots = @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles\Python", 'C:\')
    foreach ($relayRoot in $relayRoots) {
        if (-not (Test-Path -LiteralPath $relayRoot)) { continue }
        $relayCandidates = Get-ChildItem -LiteralPath $relayRoot -Directory -Filter 'Python*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($relayCandidate in $relayCandidates) {
            $relayExecutable = Join-Path $relayCandidate.FullName 'python.exe'
            if (Test-Path -LiteralPath $relayExecutable) {
                $relayFound = Test-RelayPython $relayExecutable
                if ($relayFound) { return $relayFound }
            }
        }
    }
    return $null
}

try {
    Write-Host 'BAS Relay: searching for Python 3.11+...'
    $relayPython = Find-RelayPython
    if (-not $relayPython) {
        $relayWinget = Get-Command winget.exe -ErrorAction SilentlyContinue
        if (-not $relayWinget) {
            throw 'Python 3.11+ and WinGet were not found. Install Python from https://www.python.org/downloads/windows/ and run this file again.'
        }
        Write-Host 'Installing Python 3.13 with WinGet...'
        & $relayWinget.Source install --id Python.Python.3.13 --exact --source winget --scope user --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw 'WinGet could not install Python. Install Python manually and try again.' }
        $relayPython = Find-RelayPython
        if (-not $relayPython) { throw 'Python installed but was not located. Restart this launcher.' }
    }
    Write-Host "Using $relayPython"
    if (-not $Panel -and -not $NoBrowser) {
        $env:PYTHONIOENCODING = 'utf-8'
        $env:PYTHONDONTWRITEBYTECODE = '1'
        $relayTerminalScript = Join-Path $relayFolder 'bas_quick_setup.py'
        if (-not (Test-Path -LiteralPath $relayTerminalScript)) {
            throw 'bas_quick_setup.py is missing. Unpack the whole release.'
        }
        $relayTerminalArgs = @('-B', '-u', $relayTerminalScript)
        if ($Check) { $relayTerminalArgs += '--check' }
        if ($NoLaunch) { $relayTerminalArgs += '--no-launch' }
        foreach ($relayClient in $Client) { $relayTerminalArgs += @('--client', $relayClient) }
        & $relayPython @relayTerminalArgs
        exit $LASTEXITCODE
    }
    $relayUrl = 'http://127.0.0.1:8765'
    try {
        $relayExisting = Invoke-RestMethod -Uri "$relayUrl/api/health" -TimeoutSec 2
        if ($relayExisting.service -eq 'bas-mcp-control' -and $relayExisting.directory -eq $relayFolder) {
            if (-not $NoBrowser) { Start-Process -FilePath $relayUrl }
            Write-Host 'The existing control panel is ready.'
            exit 0
        }
    } catch {}
    # The setup page installs optional dependencies on its automatic-setup button.
    # Python's standard library is sufficient to display status and instructions.
    $relayScript = Join-Path $relayFolder 'bas_mcp_setup.py'
    $relayStartupArgs = @('-u', ('"{0}"' -f $relayScript))
    if ($NoBrowser) { $relayStartupArgs += '--no-browser' }
    $relayLogFolder = Join-Path $relayFolder 'runtime'
    New-Item -ItemType Directory -Force -Path $relayLogFolder | Out-Null
    $relayLogTag = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-ffff')
    $relayErrorLog = Join-Path $relayLogFolder "setup-$relayLogTag.stderr.log"
    $relayOutputLog = Join-Path $relayLogFolder "setup-$relayLogTag.stdout.log"
    $relaySetupProcess = Start-Process -FilePath $relayPython -ArgumentList $relayStartupArgs -WorkingDirectory $relayFolder -WindowStyle Hidden -PassThru -RedirectStandardOutput $relayOutputLog -RedirectStandardError $relayErrorLog
    $relayDeadline = [DateTime]::UtcNow.AddSeconds(15)
    $relayReady = $false
    while ([DateTime]::UtcNow -lt $relayDeadline) {
        try {
            $relayHealth = Invoke-RestMethod -Uri "$relayUrl/api/health" -TimeoutSec 1
            if ($relayHealth.service -eq 'bas-mcp-control' -and $relayHealth.directory -eq $relayFolder) { $relayReady = $true; break }
        } catch {}
        if ($relaySetupProcess.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not $relayReady) {
        $relayLaunchError = Get-Content -LiteralPath $relayErrorLog -Raw -ErrorAction SilentlyContinue
        throw "The control panel could not start. Port 8765 may be occupied. Log: $relayErrorLog`n$relayLaunchError"
    }
    Write-Host 'The local control page is ready.'
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
