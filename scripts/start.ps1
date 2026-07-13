$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:PIP_CACHE_DIR = Join-Path $Root '.cache\pip'
$env:TEMP = Join-Path $Root 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONPYCACHEPREFIX = Join-Path $Root '.cache\pycache'
Set-Location $Root
& (Join-Path $Root '.venv\Scripts\python.exe') -m uvicorn app.main:app --host 127.0.0.1 --port 8000

