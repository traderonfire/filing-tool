# Launcher: always runs filing.py inside the pinned virtual environment.
#   .\filing.ps1 doctor
$ErrorActionPreference = 'Stop'
$venvPy = if ($IsWindows) { Join-Path $PSScriptRoot 'tools\.venv\Scripts\python.exe' } else { Join-Path $PSScriptRoot 'tools/.venv/bin/python' }
if (-not (Test-Path $venvPy)) { throw "Virtual environment not found. Run .\bootstrap.ps1 first." }
$env:PYTHONUTF8 = '1'
& $venvPy (Join-Path $PSScriptRoot 'filing.py') @args
exit $LASTEXITCODE
