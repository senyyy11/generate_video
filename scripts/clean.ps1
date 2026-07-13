$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
foreach ($Relative in @('.cache','tmp','.pytest_cache')) {
  $Target = [IO.Path]::GetFullPath((Join-Path $Root $Relative))
  if (-not $Target.StartsWith($Root + [IO.Path]::DirectorySeparatorChar)) { throw "Refusing out-of-workspace cleanup: $Target" }
  if (Test-Path -LiteralPath $Target) { Remove-Item -LiteralPath $Target -Recurse -Force }
}
Write-Host 'Rebuildable workspace files cleaned.'

