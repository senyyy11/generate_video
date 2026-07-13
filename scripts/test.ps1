$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:TEMP = Join-Path $Root 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONPYCACHEPREFIX = Join-Path $Root '.cache\pycache'
Set-Location $Root
& (Join-Path $Root '.venv\Scripts\python.exe') -m pytest -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
