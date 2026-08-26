[CmdletBinding()]
param(
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$sourceFile = Join-Path $repoRoot "src\pdf_crop_gui.py"
$buildRoot = Join-Path $repoRoot ".build\pyinstaller"
$releaseRoot = Join-Path $repoRoot "release"
$portableDir = Join-Path $releaseRoot "PDFCropTool-Portable"
$zipPath = Join-Path $releaseRoot "PDFCropTool-Portable.zip"

function Assert-PathInsideRepository {
    param([Parameter(Mandatory = $true)][string]$Path)

    $resolved = [System.IO.Path]::GetFullPath($Path)
    $prefix = $repoRoot.TrimEnd('\') + '\'
    if (-not $resolved.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to modify a path outside the repository: $resolved"
    }
}

foreach ($path in @($buildRoot, $portableDir, $zipPath)) {
    Assert-PathInsideRepository -Path $path
}

if (-not (Test-Path -LiteralPath $sourceFile)) {
    throw "Source file not found: $sourceFile"
}

if (Test-Path -LiteralPath $buildRoot) {
    Remove-Item -LiteralPath $buildRoot -Recurse -Force
}
if (Test-Path -LiteralPath $portableDir) {
    Remove-Item -LiteralPath $portableDir -Recurse -Force
}
if (Test-Path -LiteralPath $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}

New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
New-Item -ItemType Directory -Path $releaseRoot -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $buildRoot "tmp") -Force | Out-Null

$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$oldPyInstallerConfig = $env:PYINSTALLER_CONFIG_DIR

try {
    $env:TEMP = Join-Path $buildRoot "tmp"
    $env:TMP = $env:TEMP
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $buildRoot "cache"

    & $PythonExe -m PyInstaller `
        --noconfirm `
        --clean `
        --onedir `
        --windowed `
        --noupx `
        --optimize 1 `
        --name "PDFCropTool" `
        --contents-directory "_internal" `
        --collect-data tkinterdnd2 `
        --collect-binaries pymupdf `
        --hidden-import fitz `
        --hidden-import pymupdf._extra `
        --hidden-import pymupdf._mupdf `
        --exclude-module pandas `
        --exclude-module numpy `
        --exclude-module pyarrow `
        --exclude-module scipy `
        --exclude-module matplotlib `
        --exclude-module pygame `
        --distpath $releaseRoot `
        --workpath (Join-Path $buildRoot "work") `
        --specpath (Join-Path $buildRoot "spec") `
        $sourceFile

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    $generatedDir = Join-Path $releaseRoot "PDFCropTool"
    if (-not (Test-Path -LiteralPath $generatedDir)) {
        throw "Expected output directory not found: $generatedDir"
    }
    Rename-Item -LiteralPath $generatedDir -NewName "PDFCropTool-Portable"

    $portableReadme = Join-Path $portableDir "PORTABLE_README.txt"
    @"
PDF Crop Tool - Portable Edition
================================

Keep PDFCropTool.exe and the _internal directory together.
Double-click PDFCropTool.exe, open or drop a PDF, adjust the crop box, and save a copy.

This is an onedir build. It does not unpack dependencies to a _MEI directory at startup.
"@ | Set-Content -LiteralPath $portableReadme -Encoding UTF8

    Compress-Archive -LiteralPath $portableDir -DestinationPath $zipPath -CompressionLevel Optimal
    Write-Host "Portable folder: $portableDir"
    Write-Host "Portable archive: $zipPath"
}
finally {
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    $env:PYINSTALLER_CONFIG_DIR = $oldPyInstallerConfig
    if (Test-Path -LiteralPath $buildRoot) {
        Remove-Item -LiteralPath $buildRoot -Recurse -Force
    }
}
