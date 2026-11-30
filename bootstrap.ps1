<#
.SYNOPSIS
  Builds (or repairs) the whole toolchain from pinned versions. Safe to re-run.
  Nothing here touches your config, state, runs or archive folders.
#>
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$pins = Get-Content tools/pins.json -Raw | ConvertFrom-Json

function Step($m) { Write-Host "`n== $m" -ForegroundColor Cyan }
function Run($exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $exe $($argv -join ' ')" }
}

# --- 1. Python 3.12 or 3.13 (the lockfile is resolved for these; 3.14 may lack wheels for some packages)
Step 'Python'
$py = $null
if ($IsWindows) {
    foreach ($v in '3.13', '3.12') {
        & py "-$v" -c "import sys" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = @('py', "-$v"); break }
    }
    if (-not $py) { throw "Python 3.12 or 3.13 not found. Install with: winget install Python.Python.3.12" }
} else {
    $py = @('python3')
}
$pyexe, $pyargs = $py[0], @($py | Select-Object -Skip 1)

$venv = Join-Path $PSScriptRoot 'tools/.venv'
if (-not (Test-Path $venv)) { Run $pyexe ($pyargs + @('-m', 'venv', $venv)) }
$vpy = if ($IsWindows) { Join-Path $venv 'Scripts/python.exe' } else { Join-Path $venv 'bin/python' }

# --- 2. Hash-locked packages
Step 'Locked Python packages (hashes verified)'
Run $vpy @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--require-hashes', '-r', 'tools/requirements.txt')

# --- 3. Pinned git packages (commit hashes are content addresses)
Step 'Pinned git packages'
foreach ($name in $pins.git_packages.PSObject.Properties.Name) {
    $g = $pins.git_packages.$name
    Run $vpy @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--no-deps', '--force-reinstall',
               "git+$($g.repo)@$($g.commit)")
}

# --- 4. jsonnet binary, checksum verified
Step 'jsonnet'
$bin = Join-Path $PSScriptRoot 'tools/bin'
New-Item -ItemType Directory -Force $bin | Out-Null
$exeName = if ($IsWindows) { 'jsonnet.exe' } else { 'jsonnet' }
$jexe = Join-Path $bin $exeName
$need = $true
if (Test-Path $jexe) { if ((& $jexe --version) -match [regex]::Escape($pins.jsonnet.version)) { $need = $false } }
if ($need) {
    $url = if ($IsWindows) { $pins.jsonnet.windows_url } else { $pins.jsonnet.linux_url }
    $sha = if ($IsWindows) { $pins.jsonnet.windows_sha256 } else { $pins.jsonnet.linux_sha256 }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) 'jsonnet-dl.tar.gz'
    Invoke-WebRequest $url -OutFile $tmp
    $got = (Get-FileHash $tmp -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $sha) { throw "jsonnet download checksum mismatch ($got). Refusing to install." }
    Run 'tar' @('-xzf', $tmp, '-C', $bin, $exeName)
    Remove-Item $tmp
}
Write-Host (& $jexe --version)

# --- 5. Template and form repos at pinned commits
Step 'Vendored repos'
New-Item -ItemType Directory -Force vendor | Out-Null
$repos = @(
    @{ dir = 'vendor/ixbrl-reporter-jsonnet'; url = $pins.templates.repo; commit = $pins.templates.commit },
    @{ dir = 'vendor/ct600-fill'; url = $pins.git_packages.'ct600-fill'.repo; commit = $pins.git_packages.'ct600-fill'.commit }
)
foreach ($r in $repos) {
    if (-not (Test-Path (Join-Path $r.dir '.git'))) { Run 'git' @('clone', '--quiet', $r.url, $r.dir) }
    else { Run 'git' @('-C', $r.dir, 'fetch', '--quiet', 'origin') }
    Run 'git' @('-C', $r.dir, 'checkout', '--quiet', '--detach', $r.commit)
    Write-Host "$($r.dir) at $((& git -C $r.dir rev-parse --short HEAD))"
}

# --- 6. Private git repo for scripts, templates, config, state
Step 'Git repo for the tool itself (it holds no company data)'
if (-not (Test-Path .git)) { Run 'git' @('init', '--quiet'); Write-Host 'initialised. The tool holds no company data, so any remote is safe; sources.local.json is gitignored.' }

Step 'Done'
Write-Host 'Next: create sources.local.json (see sources.local.example.json), then .\filing.ps1 doctor'
