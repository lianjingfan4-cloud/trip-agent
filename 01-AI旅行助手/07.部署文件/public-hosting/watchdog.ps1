#requires -Version 5.1
<#
  Keeps the public 环游 (Trip Agent) backend on 127.0.0.1:8766 and its public Tunnelmole URL alive.
  - Restarts the local Python server if /api/health stops answering.
  - Restarts the Tunnelmole tunnel process if the public URL stops answering.
  - When the free tunnel assigns a new URL, rebuilds me/travel, syncs dist/travel and pushes
    the updated config to GitHub Pages so https://lianjingfan4-cloud.github.io/flj520/travel/
    keeps talking to the right API origin.
  Secrets stay in %USERPROFILE%\.trip-agent\{deepseek,amap}.key and are never written here.
#>
param([int]$IntervalSec = 25)

$ErrorActionPreference = 'Continue'
$deploy = $PSScriptRoot
$root = Split-Path -Parent $deploy
$app = Join-Path $root 'trip-agent\01-AI旅行助手\06.源代码\trip-agent'
$dist = Join-Path $root 'dist'
$meTravel = Join-Path $root 'me\travel'
$apiFile = Join-Path $deploy 'api-base.txt'
$currentFile = Join-Path $deploy 'current-url.txt'
$logFile = Join-Path $deploy 'watchdog.log'
$stateDir = Join-Path $HOME '.trip-agent'

# Make sure only one watchdog runs.
$pidFile = Join-Path $deploy 'watchdog.pid'
if (Test-Path $pidFile) {
  try {
    $oldPid = [int](Get-Content -LiteralPath $pidFile -Raw)
    if ($oldPid -ne $PID) {
      $old = Get-CimInstance Win32_Process -Filter "ProcessId=$oldPid" -ErrorAction SilentlyContinue
      if ($old -and $old.CommandLine -match 'watchdog\.ps1') {
        Write-Output "watchdog already running pid=$oldPid"
        exit 0
      }
    }
  } catch {}
}
Set-Content -LiteralPath $pidFile -Value $PID -Encoding ASCII

function Log([string]$message) {
  try {
    Add-Content -LiteralPath $logFile -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $message) -Encoding UTF8
  } catch {}
}

# Environment inherited by the Python server (absolute paths; no secrets in this script).
$env:TRIP_AGENT_PORT = '8766'
$env:TRIP_AGENT_DEEPSEEK_KEY_FILE = Join-Path $stateDir 'deepseek.key'
$env:TRIP_AGENT_AMAP_KEY_FILE = Join-Path $stateDir 'amap.key'
$env:TRIP_AGENT_QUOTA_DB = Join-Path $stateDir 'public-quota.sqlite3'
$env:TRIP_AGENT_MEMORY_DB = Join-Path $stateDir 'memory.sqlite3'
$env:TRIP_AGENT_ALLOWED_ORIGINS = 'https://lianjingfan4-cloud.github.io,http://127.0.0.1:8766,http://localhost:8766,http://127.0.0.1:8770'
$env:GIT_TERMINAL_PROMPT = '0'

function Find-Python {
  if ($env:TRIP_AGENT_PYTHON -and (Test-Path -LiteralPath $env:TRIP_AGENT_PYTHON)) { return $env:TRIP_AGENT_PYTHON }
  $venv = Join-Path $stateDir 'venv\Scripts\python.exe'
  if (Test-Path -LiteralPath $venv) { return $venv }
  $anaconda = 'D:\qq\anaconda\python.exe'
  if (Test-Path -LiteralPath $anaconda) { return $anaconda }
  return 'python'
}

function Test-Backend {
  try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8766/api/health' -UseBasicParsing -TimeoutSec 5
    return ($r.StatusCode -eq 200 -and $r.Content -match '"ready":true')
  } catch { return $false }
}

function Stop-Backend {
  $pf = Join-Path $stateDir 'public-server.pid'
  if (Test-Path -LiteralPath $pf) {
    try { $id = [int](Get-Content -LiteralPath $pf -Raw); if ($id -ne $PID) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } } catch {}
  }
}

function Start-Backend {
  try {
    $py = Find-Python
    $out = Join-Path $deploy 'server.out.log'
    $err = Join-Path $deploy 'server.err.log'
    $p = Start-Process -FilePath $py -ArgumentList '-B', '-X', 'utf8', 'server.py' -WorkingDirectory $app -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
    Set-Content -LiteralPath (Join-Path $stateDir 'public-server.pid') -Value $p.Id -Encoding ASCII
    Log "backend launching pid=$($p.Id) python=$py"
  } catch { Log ("backend start failed: " + $_.Exception.Message) }
}

function Get-TunnelUrl {
  $f = Join-Path $deploy 'tunnel.out.log'
  if (Test-Path -LiteralPath $f) {
    try {
      $t = Get-Content -LiteralPath $f -Raw -ErrorAction SilentlyContinue
      if ($t) {
        $m = [regex]::Match($t, 'https://[a-z0-9-]+\.tunnelmole\.net')
        if ($m.Success) { return $m.Value }
      }
    } catch {}
  }
  return ''
}

function Stop-Tunnel {
  $pf = Join-Path $deploy 'tunnel.pid'
  if (Test-Path -LiteralPath $pf) {
    try { $id = [int](Get-Content -LiteralPath $pf -Raw); Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch {}
  }
  Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -match 'tunnelmole' -and $_.CommandLine -match '8766'
  } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Start-Tunnel {
  Stop-Tunnel
  Start-Sleep -Seconds 1
  $out = Join-Path $deploy 'tunnel.out.log'
  $err = Join-Path $deploy 'tunnel.err.log'
  Remove-Item -LiteralPath $out, $err -Force -ErrorAction SilentlyContinue
  $tm = Join-Path $deploy 'tm\node_modules\tunnelmole\dist\bin\tunnelmole.js'
  if (-not (Test-Path -LiteralPath $tm)) { Log "tunnelmole missing at $tm"; return '' }
  $p = Start-Process -FilePath 'node.exe' -ArgumentList $tm, '8766' -WorkingDirectory $deploy -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
  Set-Content -LiteralPath (Join-Path $deploy 'tunnel.pid') -Value $p.Id -Encoding ASCII
  Log "tunnel launching pid=$($p.Id)"
  $url = ''
  for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 700
    $url = Get-TunnelUrl
    if ($url) { break }
  }
  return $url
}

function Test-PublicUrl([string]$url) {
  if (-not $url) { return $false }
  try {
    $r = Invoke-WebRequest -Uri ($url + '/api/health') -UseBasicParsing -TimeoutSec 15 -Headers @{ 'User-Agent' = 'Mozilla/5.0 TripWatchdog'; 'Accept' = 'application/json' }
    return ($r.StatusCode -eq 200 -and $r.Content -match '"ready":true')
  } catch { return $false }
}

$publishLock = $false
function Publish-Url([string]$url) {
  if (-not $url -or $publishLock) { return }
  $current = ''
  if (Test-Path -LiteralPath $currentFile) { $current = (Get-Content -LiteralPath $currentFile -Raw).Trim() }
  $config = Join-Path $meTravel 'config.js'
  $inConfig = ((Test-Path -LiteralPath $config) -and ((Get-Content -LiteralPath $config -Raw) -match [regex]::Escape($url)))
  if ($url -eq $current -and $inConfig) { return }
  $script:publishLock = $true
  try {
    Set-Content -LiteralPath $apiFile -Value $url -Encoding ASCII
    Set-Content -LiteralPath $currentFile -Value $url -Encoding ASCII
    $buildLog = Join-Path $deploy 'build-travel.log'
    Push-Location $root
    & node (Join-Path $root 'me\_tools\build-travel.mjs') $url *> $buildLog
    Pop-Location
    if (-not (Test-Path -LiteralPath (Join-Path $meTravel 'index.html'))) { throw 'me/travel build output missing' }
    if (Test-Path -LiteralPath (Join-Path $dist 'travel')) { Remove-Item -LiteralPath (Join-Path $dist 'travel') -Recurse -Force }
    if (Test-Path -LiteralPath $dist) { Copy-Item -LiteralPath $meTravel -Destination (Join-Path $dist 'travel') -Recurse -Force }
    Log "published new API origin $url"
    if (Test-Path -LiteralPath (Join-Path $dist '.git')) {
      Push-Location $dist
      & git add -A travel *> (Join-Path $deploy 'git-publish.log')
      & git diff --cached --quiet
      if ($LASTEXITCODE -ne 0) {
        & git commit -m 'chore: refresh travel API origin' *>> (Join-Path $deploy 'git-publish.log')
      }
      $pushed = $false
      for ($i = 0; $i -lt 8; $i++) {
        & git push origin main *>> (Join-Path $deploy 'git-publish.log')
        if ($LASTEXITCODE -eq 0) { $pushed = $true; break }
        Start-Sleep -Seconds 10
      }
      Pop-Location
      if ($pushed) { Log 'pushed new API origin to GitHub Pages' } else {
        Log 'WARN: git push failed; will retry next loop'
        Remove-Item -LiteralPath $currentFile -Force -ErrorAction SilentlyContinue
      }
    }
  } catch {
    Log ("publish failed: " + $_.Exception.Message)
    Remove-Item -LiteralPath $currentFile -Force -ErrorAction SilentlyContinue
  } finally {
    $script:publishLock = $false
  }
}

Log 'watchdog started'
$backendFails = 0
$urlFails = 0
if (-not (Test-Backend)) { Start-Backend; Start-Sleep -Seconds 4 }
$url = Get-TunnelUrl
if (-not $url) { $url = Start-Tunnel }
if ($url -and (Test-PublicUrl $url)) { Publish-Url $url } else { Log 'initial tunnel URL not healthy yet; loop will retry' }

while ($true) {
  try {
    if (-not (Test-Backend)) {
      $backendFails++
      if ($backendFails -ge 2) { Log 'backend unhealthy; restarting'; Stop-Backend; Start-Sleep -Seconds 1; Start-Backend; Start-Sleep -Seconds 4; $backendFails = 0 }
    } else { $backendFails = 0 }

    $url = Get-TunnelUrl
    if (-not $url) {
      Log 'tunnel URL missing; starting tunnel'
      $url = Start-Tunnel
      $urlFails = 0
    } elseif (-not (Test-PublicUrl $url)) {
      $urlFails++
      Log "public health failed ($urlFails/2)"
      if ($urlFails -ge 2) {
        Log 'public tunnel unhealthy; restarting'
        $url = Start-Tunnel
        $urlFails = 0
        if ($url -and (Test-PublicUrl $url)) { Publish-Url $url }
      }
    } else {
      $urlFails = 0
      Publish-Url $url
    }
  } catch { Log ("loop error: " + $_.Exception.Message) }
  Start-Sleep -Seconds $IntervalSec
}
