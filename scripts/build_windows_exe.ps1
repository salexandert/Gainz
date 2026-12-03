param([string]$OutputSubdirectory = '', [switch]$Incremental)
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$projectPython = Join-Path $repoRoot "venv\Scripts\python.exe"
$python = if ($env:PYTHON) {
    $env:PYTHON
}
elseif (Test-Path -LiteralPath $projectPython) {
    $projectPython
}
else {
    "python"
}
$version = (Get-Content -LiteralPath (Join-Path $repoRoot "VERSION") -Raw).Trim()
& $python -c "import sys, urllib3, certifi; assert sys.version_info >= (3, 10), 'Use Python 3.10+ and install requirements.txt'; assert tuple(map(int, urllib3.__version__.split('.'))) >= (2, 8, 0), 'Install requirements.txt: urllib3 2.8.0+ is required for security fixes'; assert tuple(map(int, certifi.__version__.split('.'))) >= (2026, 10, 19), 'Install requirements.txt: certifi 2026.10.19+ is required for GHSA-6q48-6c7w-9gw2'"
if ($LASTEXITCODE -ne 0) { throw "Packaging dependency preflight failed. No release was built." }
& $python -c "import pypdf; assert tuple(map(int, pypdf.__version__.split('.'))) >= (7, 1, 1), 'Install requirements.txt: pypdf 7.1.1+ is required for local PDF evidence extraction'"
if ($LASTEXITCODE -ne 0) { throw "PDF dependency preflight failed. No release was built." }
$distDir = Join-Path $repoRoot "dist"
if ($OutputSubdirectory) {
    if ($OutputSubdirectory -notmatch '^[a-zA-Z0-9_-]+$') { throw 'Use a simple output subdirectory name.' }
    $distDir = Join-Path $distDir $OutputSubdirectory
}
$packageName = "Gainz-Windows-v$version"
$packageDir = Join-Path $distDir $packageName
$versionedZip = Join-Path $distDir "$packageName.zip"
$latestZip = Join-Path $distDir "Gainz-Windows.zip"
$iconPath = Join-Path $repoRoot "gainz_logo.ico"

if (-not (Test-Path -LiteralPath $iconPath)) {
    throw "Missing Gainz icon asset: $iconPath"
}
$cleanArgs = @()
if (-not $Incremental) { $cleanArgs += '--clean' }

& $python -m PyInstaller `
    --noconfirm `
    @cleanArgs `
    --onefile `
    --windowed `
    --exclude-module pytest `
    --exclude-module pip_audit `
    --name Gainz `
    --distpath $distDir `
    --icon $iconPath `
    --add-data "VERSION;." `
    --add-data "app_version.py;." `
    --add-data "gainz_logo.ico;." `
    --add-data "gainz_logo.png;." `
    --add-data "app;app" `
    --add-data "demo_data;demo_data" `
    --add-data "Templates;Templates" `
    --add-data "Tax Forms;Tax Forms" `
    --collect-data certifi `
    --add-data "Gainz_Export_Template-DO_NOT_MODIFY.xlsx;." `
    --add-data "Import_Transactions_Template.xlsx;." `
    --hidden-import app.add_links.routes `
    --hidden-import app.add_transactions.routes `
    --hidden-import app.auto_link.routes `
    --hidden-import app.base.routes `
    --hidden-import app.export.routes `
    --hidden-import app.history.routes `
    --hidden-import app.holdings_accounting.routes `
    --hidden-import app.home.routes `
    --hidden-import app.import_transactions.routes `
    --hidden-import app.model.routes `
    --hidden-import app.results.routes `
    --hidden-import app.privacy.routes `
    --hidden-import app.tax_filing_review.routes `
    --hidden-import app.setting.routes `
    --hidden-import app.stats.routes `
    --hidden-import pypdf `
    launcher.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE. No release package was created."
}

$exePath = Join-Path $distDir "Gainz.exe"
if (-not (Test-Path -LiteralPath $exePath)) {
    throw "PyInstaller completed without creating the expected executable: $exePath"
}

if ($env:GAINZ_WINDOWS_PFX_BASE64) {
    if (-not $env:GAINZ_WINDOWS_PFX_PASSWORD) {
        throw "GAINZ_WINDOWS_PFX_BASE64 was provided without GAINZ_WINDOWS_PFX_PASSWORD."
    }

    $tempRoot = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [System.IO.Path]::GetTempPath() }
    $certificatePath = Join-Path $tempRoot "gainz-code-signing.pfx"
    [System.IO.File]::WriteAllBytes($certificatePath, [Convert]::FromBase64String($env:GAINZ_WINDOWS_PFX_BASE64))
    try {
        $signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue
        if (-not $signtool) {
            throw "signtool.exe was not found on this runner."
        }

        & $signtool.Source sign `
            /fd SHA256 `
            /tr "http://timestamp.digicert.com" `
            /td SHA256 `
            /f $certificatePath `
            /p $env:GAINZ_WINDOWS_PFX_PASSWORD `
            $exePath

        if ($LASTEXITCODE -ne 0) {
            throw "Windows code signing failed."
        }
        Write-Host "Signed dist\Gainz.exe"
    }
    finally {
        if (Test-Path -LiteralPath $certificatePath) {
            Remove-Item -LiteralPath $certificatePath -Force
        }
    }
}
else {
    Write-Host "No Windows code-signing certificate configured; packaging unsigned executable."
}

$resolvedDist = Resolve-Path -LiteralPath $distDir
if (-not $resolvedDist.Path.StartsWith((Resolve-Path -LiteralPath $repoRoot).Path)) {
    throw "Refusing to package outside the repository dist directory."
}

if (Test-Path -LiteralPath $packageDir) {
    Remove-Item -LiteralPath $packageDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $packageDir | Out-Null

Copy-Item -LiteralPath $exePath -Destination $packageDir
$packageReadme = Join-Path $packageDir "README.md"
Copy-Item -LiteralPath (Join-Path $repoRoot "README.md") -Destination $packageReadme
Add-Content -LiteralPath $packageReadme -Value "`nCurrent packaged version: $version"
Copy-Item -LiteralPath (Join-Path $repoRoot "LICENSE") -Destination $packageDir
Copy-Item -LiteralPath (Join-Path $repoRoot "VERSION") -Destination $packageDir

if (Test-Path -LiteralPath $versionedZip) {
    Remove-Item -LiteralPath $versionedZip -Force
}
Compress-Archive -Path (Join-Path $packageDir "*") -DestinationPath $versionedZip -Force
Copy-Item -LiteralPath $versionedZip -Destination $latestZip -Force

$versionedHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $versionedZip).Hash.ToLowerInvariant()
$latestHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $latestZip).Hash.ToLowerInvariant()
Set-Content -LiteralPath "$versionedZip.sha256" -Value "$versionedHash  $packageName.zip"
Set-Content -LiteralPath "$latestZip.sha256" -Value "$latestHash  Gainz-Windows.zip"

Write-Host ""
Write-Host "Built dist\Gainz.exe"
Write-Host "Packaged dist\$packageName.zip"
Write-Host "Packaged dist\Gainz-Windows.zip"
Write-Host "Double-click Gainz.exe to start the desktop launcher."
