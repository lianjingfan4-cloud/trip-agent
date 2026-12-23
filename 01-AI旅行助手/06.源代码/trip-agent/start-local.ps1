$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$projectPython = Join-Path $HOME '.trip-agent\venv\Scripts\python.exe'
if ($env:TRIP_AGENT_PYTHON) {
    & $env:TRIP_AGENT_PYTHON -B -X utf8 server.py
} elseif (Test-Path -LiteralPath $projectPython -PathType Leaf) {
    & $projectPython -B -X utf8 server.py
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    py -3 -B -X utf8 server.py
} else {
    python -B -X utf8 server.py
}
exit $LASTEXITCODE
