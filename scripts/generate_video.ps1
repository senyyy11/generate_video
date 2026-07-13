param(
    [Parameter(Mandatory = $true)]
    [string]$Report,
    [switch]$Execute,
    [switch]$Test
)

$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:TEMP = Join-Path $Root 'tmp'
$env:TMP = $env:TEMP
$env:PYTHONPYCACHEPREFIX = Join-Path $Root '.cache\pycache'
Set-Location $Root

$Arguments = @('-m', 'app.video_generation', $Report)
if ($Execute) { $Arguments += '--execute' }
if ($Test) { $Arguments += '--test' }
& (Join-Path $Root '.venv\Scripts\python.exe') @Arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
