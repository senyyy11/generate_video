$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:PIP_CACHE_DIR = Join-Path $Root '.cache\pip'
$env:TEMP = Join-Path $Root 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONPYCACHEPREFIX = Join-Path $Root '.cache\pycache'
New-Item -ItemType Directory -Force $env:PIP_CACHE_DIR,$env:TEMP,$env:PYTHONPYCACHEPREFIX | Out-Null
if (-not (Test-Path (Join-Path $Root '.venv\Scripts\python.exe'))) { python -m venv (Join-Path $Root '.venv') }
& (Join-Path $Root '.venv\Scripts\python.exe') -m pip install --disable-pip-version-check -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed with exit code $LASTEXITCODE" }
if (-not (Test-Path (Join-Path $Root 'secrets\.env'))) { Copy-Item (Join-Path $Root 'secrets\.env.example') (Join-Path $Root 'secrets\.env') }
Write-Host 'Setup complete. Edit secrets\.env and configure the research, mailbox, and video model settings.'
