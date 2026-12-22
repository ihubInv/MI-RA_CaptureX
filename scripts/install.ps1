# MI-RA CaptureX - installer for a Windows 10/11 lab PC.
# Run it through install.bat (double-click). Safe to run again: finished steps are skipped,
# and after "git pull" (or a new ZIP) it updates the Python packages and rebuilds the dashboard.
#
# Options (for scripted installs):
#   -Database sqlite|postgres   skip the database question
#   -SkipFirewall -SkipShortcut -NoStart
#   admin login from env MIRA_ADMIN_NAME / MIRA_ADMIN_PASSWORD instead of asking
param(
    [ValidateSet('', 'sqlite', 'postgres')][string]$Database = '',
    [switch]$SkipFirewall,
    [switch]$SkipShortcut,
    [switch]$NoStart
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $PSScriptRoot
$MediaMtxVersion = 'v1.22.1'
$script:Problems = @()

New-Item -ItemType Directory -Force (Join-Path $Root 'logs') | Out-Null
$log = Join-Path $Root ("logs\install-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
try { Start-Transcript -Path $log -ErrorAction Stop | Out-Null } catch {}

function Write-Step([int]$n, [string]$text) { Write-Host ''; Write-Host ("[{0}/11] {1}" -f $n, $text) -ForegroundColor Cyan }
function Write-Ok([string]$t) { Write-Host "   [OK] $t" -ForegroundColor Green }
function Write-Warn2([string]$t) { Write-Host "   [!]  $t" -ForegroundColor Yellow; $script:Problems += $t }
function Stop-Install([string]$t) {
    Write-Host ''
    Write-Host "   [X] $t" -ForegroundColor Red
    Write-Host "   Installation stopped. Fix the problem above and run install.bat again." -ForegroundColor Red
    Write-Host "   Log: $log"
    try { Stop-Transcript | Out-Null } catch {}
    exit 1
}
function Update-PathFromRegistry {
    $m = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $u = [Environment]::GetEnvironmentVariable('Path', 'User')
    $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
    $env:Path = "$m;$u;$links"
}
function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
function Install-WithWinget([string]$id, [string]$what, [string[]]$extra = @()) {
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        Stop-Install "$what is missing and winget is not available. Install $what by hand (see INSTALL.md) and run install.bat again."
    }
    Write-Host "   Installing $what with winget (a few minutes)..."
    & winget.exe install -e --id $id --accept-package-agreements --accept-source-agreements --silent @extra
    $code = $LASTEXITCODE
    Update-PathFromRegistry
    # -1978335189 = already installed
    if ($code -ne 0 -and $code -ne -1978335189) { Write-Host "   winget exit code $code" -ForegroundColor Yellow }
}
function Read-YesNo([string]$q, [bool]$default = $true) {
    $hint = if ($default) { '[Y/n]' } else { '[y/N]' }
    $a = Read-Host "   $q $hint"
    if ([string]::IsNullOrWhiteSpace($a)) { return $default }
    return $a.Trim().ToLower().StartsWith('y')
}
function Read-Default([string]$q, [string]$default) {
    $a = Read-Host "   $q [$default]"
    if ([string]::IsNullOrWhiteSpace($a)) { return $default }
    return $a.Trim()
}
function Read-Secret([string]$q) {
    $s = Read-Host "   $q" -AsSecureString
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

Write-Host ''
Write-Host '  ==========================================================' -ForegroundColor DarkCyan
Write-Host '    MI-RA CAPTUREX  -  Advanced Multimodal Data Capture' -ForegroundColor White
Write-Host '    Installer for this PC' -ForegroundColor Gray
Write-Host '  ==========================================================' -ForegroundColor DarkCyan
Write-Host "  Folder: $Root"
Write-Host "  Log:    $log"
if (-not (Test-Admin)) { Write-Warn2 'Not running as administrator: installing programs and firewall rules may fail. Use install.bat.' }
Update-PathFromRegistry

# ------------------------------------------------------------------ 1. Python
Write-Step 1 'Python 3.9 - 3.12'
function Find-Python {
    $cands = @()
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { foreach ($v in '3.11', '3.12', '3.10', '3.9') { $cands += , @('py.exe', "-$v") } }
    foreach ($p in @("$env:ProgramFiles\Python311\python.exe", "$env:ProgramFiles\Python312\python.exe",
            "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe")) {
        if (Test-Path $p) { $cands += , @($p) }
    }
    $c = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($c -and $c.Source -notlike '*WindowsApps*') { $cands += , @($c.Source) }
    foreach ($cand in $cands) {
        $exe = $cand[0]; $pre = @($cand | Select-Object -Skip 1)
        $out = & $exe @pre -c "import sys; print('%d.%d|%s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { continue }
        $parts = "$out".Trim().Split('|')
        $mm = $parts[0].Split('.')
        if ([int]$mm[0] -eq 3 -and [int]$mm[1] -ge 9 -and [int]$mm[1] -le 12) { return @{ Version = $parts[0]; Exe = $parts[1] } }
    }
    return $null
}
$py = Find-Python
if (-not $py) {
    Install-WithWinget 'Python.Python.3.11' 'Python 3.11' @('--scope', 'machine')
    $py = Find-Python
}
if (-not $py) { Stop-Install 'Python 3.9-3.12 not found. Install Python 3.11 from python.org (tick "Add python.exe to PATH").' }
Write-Ok ("Python {0}  ({1})" -f $py.Version, $py.Exe)

# ------------------------------------------------------------------ 2. Node.js
Write-Step 2 'Node.js 18 or newer (builds the dashboard)'
function Get-NodeMajor {
    if (-not (Get-Command node.exe -ErrorAction SilentlyContinue)) { return 0 }
    $v = & node.exe --version 2>$null
    if ($v -match '^v(\d+)') { return [int]$Matches[1] } else { return 0 }
}
if ((Get-NodeMajor) -lt 18) { Install-WithWinget 'OpenJS.NodeJS.LTS' 'Node.js LTS' }
$nm = Get-NodeMajor
if ($nm -lt 18) { Stop-Install 'Node.js 18+ not found. Install the LTS version from nodejs.org.' }
Write-Ok ("Node.js {0}" -f (& node.exe --version))

# ------------------------------------------------------------------ 3. ffmpeg
Write-Step 3 'ffmpeg (frame extraction, live capture)'
function Find-Ffmpeg {
    $c = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in @('C:\ffmpeg\ffmpeg.exe', 'C:\ffmpeg\bin\ffmpeg.exe', (Join-Path $Root 'tools\ffmpeg\bin\ffmpeg.exe'))) { if (Test-Path $p) { return $p } }
    return $null
}
$ff = Find-Ffmpeg
if (-not $ff) { Install-WithWinget 'Gyan.FFmpeg' 'ffmpeg'; $ff = Find-Ffmpeg }
if ($ff) { Write-Ok "ffmpeg: $ff" } else { Write-Warn2 'ffmpeg not found. Put ffmpeg.exe in C:\ffmpeg\ (see INSTALL.md); everything else still installs.' }

# ------------------------------------------------------------------ 4. MediaMTX
Write-Step 4 "MediaMTX $MediaMtxVersion (live view server)"
$mtxDir = Join-Path $Root 'tools\mediamtx'
$mtxExe = Join-Path $mtxDir 'mediamtx.exe'
if (Test-Path $mtxExe) {
    Write-Ok 'already in tools\mediamtx'
} else {
    $url = "https://github.com/bluenviron/mediamtx/releases/download/$MediaMtxVersion/mediamtx_${MediaMtxVersion}_windows_amd64.zip"
    $zip = Join-Path $env:TEMP "mediamtx_$MediaMtxVersion.zip"
    $tmp = Join-Path $env:TEMP "mediamtx_$MediaMtxVersion"
    try {
        Write-Host "   Downloading $url"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -ErrorAction Stop
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
        Expand-Archive -Path $zip -DestinationPath $tmp -Force
        New-Item -ItemType Directory -Force $mtxDir | Out-Null
        Copy-Item (Join-Path $tmp 'mediamtx.exe') $mtxExe -Force
        if (Test-Path (Join-Path $tmp 'LICENSE')) { Copy-Item (Join-Path $tmp 'LICENSE') $mtxDir -Force }
        Remove-Item -Force $zip; Remove-Item -Recurse -Force $tmp
        Write-Ok 'downloaded to tools\mediamtx'
    } catch {
        Write-Warn2 "MediaMTX download failed ($($_.Exception.Message)). Live view needs tools\mediamtx\mediamtx.exe (see INSTALL.md)."
    }
}

# ------------------------------------------------------------------ 5. Python environment
Write-Step 5 'Python packages (.venv)'
$venvPy = Join-Path $Root '.venv\Scripts\python.exe'
if (Test-Path $venvPy) {
    & $venvPy -c "import sys" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host '   .venv was copied from another PC and does not work here - making a new one.'
        Remove-Item -Recurse -Force (Join-Path $Root '.venv')
    }
}
if (-not (Test-Path $venvPy)) {
    & $py.Exe -m venv (Join-Path $Root '.venv')
    if ($LASTEXITCODE -ne 0) { Stop-Install 'could not create .venv' }
}
& $venvPy -m pip install --upgrade pip --disable-pip-version-check -q
Write-Host '   Installing packages (first time: several minutes)...'
& $venvPy -m pip install --disable-pip-version-check -q -e "$Root\backend[postgres]"
if ($LASTEXITCODE -ne 0) { Stop-Install 'pip install failed (internet connection?). See the messages above.' }
Write-Ok 'packages installed'

# ------------------------------------------------------------------ 6. Dashboard
Write-Step 6 'Dashboard (npm install + build)'
Push-Location (Join-Path $Root 'frontend')
& npm.cmd ci --no-audit --no-fund --loglevel=error
if ($LASTEXITCODE -ne 0) { Pop-Location; Stop-Install 'npm ci failed (internet connection?)' }
& npm.cmd run build
$buildCode = $LASTEXITCODE
Pop-Location
if ($buildCode -ne 0) { Stop-Install 'dashboard build failed' }
Write-Ok 'dashboard built (frontend\dist)'

# ------------------------------------------------------------------ 7. Database settings
Write-Step 7 'Database'
$helper = Join-Path $Root 'scripts\install_helper.py'
$envFile = Join-Path $Root '.env'
if (Test-Path $envFile) {
    Write-Ok '.env already exists - database settings kept'
} else {
    $choice = $Database
    if (-not $choice) {
        Write-Host '   Which database should this PC use?'
        Write-Host '     1) PostgreSQL  - recommended; PostgreSQL must already be installed'
        Write-Host '     2) SQLite      - nothing to install; one file in this folder; fine for a single PC'
        $a = Read-Default 'Choose 1 or 2' '1'
        $choice = if ($a -eq '2') { 'sqlite' } else { 'postgres' }
    }
    if ($choice -eq 'postgres' -and -not (Get-Service -Name 'postgresql*' -ErrorAction SilentlyContinue)) {
        Write-Host '   PostgreSQL is not installed on this PC.' -ForegroundColor Yellow
        Write-Host '   Install it from https://www.postgresql.org/download/windows/ (remember the "postgres" password),'
        Write-Host '   then run install.bat again - or continue now with SQLite.'
        if (Read-YesNo 'Continue with SQLite instead?' $true) { $choice = 'sqlite' } else { Stop-Install 'install PostgreSQL first' }
    }
    if ($choice -eq 'postgres') {
        $okPg = $false
        for ($try = 1; $try -le 3 -and -not $okPg; $try++) {
            $env:MIRA_PG_HOST = Read-Default 'PostgreSQL host' 'localhost'
            $env:MIRA_PG_PORT = Read-Default 'Port' '5432'
            $env:MIRA_PG_DB = Read-Default 'Database name (created if missing)' 'mira_capturex'
            $env:MIRA_PG_USER = Read-Default 'PostgreSQL user' 'postgres'
            $env:MIRA_PG_PASSWORD = Read-Secret 'Password of that user'
            & $venvPy $helper pg
            $okPg = ($LASTEXITCODE -eq 0)
            if (-not $okPg) { Write-Host '   Try again.' -ForegroundColor Yellow }
        }
        if (-not $okPg) { Stop-Install 'could not connect to PostgreSQL' }
        $env:MIRA_DB = 'postgres'
    } else {
        $env:MIRA_DB = 'sqlite'
    }
    & $venvPy $helper env
    Remove-Item Env:MIRA_PG_PASSWORD -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { Stop-Install 'could not write .env' }
}

# ------------------------------------------------------------------ 8. Tables + admin
Write-Step 8 'Tables and admin login'
& $venvPy $helper init-db
if ($LASTEXITCODE -ne 0) { Stop-Install 'database set-up failed (see above)' }
& $venvPy $helper has-users
if ($LASTEXITCODE -eq 0) {
    Write-Ok 'logins already exist - none added'
} else {
    if ($env:MIRA_ADMIN_NAME -and $env:MIRA_ADMIN_PASSWORD) {
        Write-Host "   Using admin login from MIRA_ADMIN_NAME"
    } else {
        Write-Host '   Create the first admin login (you sign in with this).'
        $env:MIRA_ADMIN_NAME = Read-Default 'Admin user name' 'admin'
        while ($true) {
            $p1 = Read-Secret 'Password (at least 6 characters)'
            $p2 = Read-Secret 'Same password again'
            if ($p1.Length -lt 6) { Write-Host '   Too short.' -ForegroundColor Yellow; continue }
            if ($p1 -ne $p2) { Write-Host '   The two passwords differ.' -ForegroundColor Yellow; continue }
            break
        }
        $env:MIRA_ADMIN_PASSWORD = $p1
        $p1 = $null; $p2 = $null
    }
    & $venvPy $helper admin
    $code = $LASTEXITCODE
    Remove-Item Env:MIRA_ADMIN_PASSWORD -ErrorAction SilentlyContinue
    if ($code -ne 0) { Stop-Install 'could not create the admin login' }
}

# ------------------------------------------------------------------ 9. Firewall
Write-Step 9 'Windows Firewall (camera streams, live view, dashboard)'
if ($SkipFirewall) {
    Write-Host '   skipped (-SkipFirewall)'
} elseif (-not (Test-Admin)) {
    Write-Warn2 'not administrator: firewall rules not added (run install.bat again as administrator)'
} else {
    $rules = @(
        @{ Name = 'MI-RA CaptureX - camera streams (RTMP)'; Proto = 'TCP'; Port = '1935' },
        @{ Name = 'MI-RA CaptureX - live view (WebRTC)'; Proto = 'TCP'; Port = '8889' },
        @{ Name = 'MI-RA CaptureX - live view (WebRTC media)'; Proto = 'UDP'; Port = '8189' },
        @{ Name = 'MI-RA CaptureX - live view (HLS)'; Proto = 'TCP'; Port = '8888' },
        @{ Name = 'MI-RA CaptureX - dashboard'; Proto = 'TCP'; Port = '8000' }
    )
    foreach ($r in $rules) {
        Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
        try {
            New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -Action Allow -Protocol $r.Proto -LocalPort $r.Port -Profile Any -ErrorAction Stop | Out-Null
            Write-Ok ("{0} {1} {2}" -f $r.Proto, $r.Port, $r.Name)
        } catch { Write-Warn2 "firewall rule failed: $($r.Name)" }
    }
}

# ------------------------------------------------------------------ 10. Shortcut
Write-Step 10 'Desktop shortcut'
if ($SkipShortcut) {
    Write-Host '   skipped (-SkipShortcut)'
} else {
    try {
        $ws = New-Object -ComObject WScript.Shell
        $lnkPath = Join-Path ([Environment]::GetFolderPath('Desktop')) 'MI-RA CaptureX.lnk'
        $lnk = $ws.CreateShortcut($lnkPath)
        $lnk.TargetPath = Join-Path $Root 'start-vrcs.bat'
        $lnk.WorkingDirectory = $Root
        $lnk.IconLocation = Join-Path $Root 'deploy\mira.ico'
        $lnk.Description = 'MI-RA CaptureX - Advanced Multimodal Data Capture'
        $lnk.Save()
        Write-Ok "shortcut on the desktop: MI-RA CaptureX"
    } catch { Write-Warn2 "could not create the desktop shortcut: $($_.Exception.Message)" }
}

# ------------------------------------------------------------------ 11. Check
Write-Step 11 'Final check'
& $venvPy $helper check
$checkOk = ($LASTEXITCODE -eq 0)

Write-Host ''
Write-Host '  ==========================================================' -ForegroundColor DarkCyan
if ($checkOk -and $script:Problems.Count -eq 0) {
    Write-Host '   MI-RA CaptureX is installed.' -ForegroundColor Green
} else {
    Write-Host '   Installed, with warnings:' -ForegroundColor Yellow
    foreach ($p in $script:Problems) { Write-Host "    - $p" -ForegroundColor Yellow }
}
Write-Host '   Start it:  double-click "MI-RA CaptureX" on the desktop (or start-vrcs.bat).'
Write-Host '   Then:      sign in -> System > Rig setup -> set this PC''s IP, scan for the cameras, Save.'
Write-Host '  ==========================================================' -ForegroundColor DarkCyan
try { Stop-Transcript | Out-Null } catch {}

if (-not $NoStart -and (Read-YesNo 'Start MI-RA CaptureX now?' $true)) {
    # explorer.exe starts it as the normal (not elevated) user
    Start-Process explorer.exe (Join-Path $Root 'start-vrcs.bat')
}
