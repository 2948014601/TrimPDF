[CmdletBinding()]
param(
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$sourceFile = Join-Path $repoRoot "src\pdf_crop_gui.py"
$buildParent = Join-Path $repoRoot ".build"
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
$oldPath = $env:PATH
$oldTclLibrary = $env:TCL_LIBRARY
$oldTkLibrary = $env:TK_LIBRARY

try {
    $env:TEMP = Join-Path $buildRoot "tmp"
    $env:TMP = $env:TEMP
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $buildRoot "cache"

    # A direct conda-environment python.exe does not activate its Library\bin
    # on PATH. Without this, PyInstaller may collect Tcl/Tk DLLs from the base
    # Anaconda installation while collecting init.tcl from the environment.
    $resolvedPython = (Get-Command $PythonExe -ErrorAction Stop).Source
    $pythonRoot = Split-Path -Parent $resolvedPython
    $condaBin = Join-Path $pythonRoot "Library\bin"
    $condaTcl = Join-Path $pythonRoot "Library\lib\tcl8.6"
    $condaTk = Join-Path $pythonRoot "Library\lib\tk8.6"
    if (Test-Path -LiteralPath $condaBin) {
        $env:PATH = "$condaBin;$oldPath"
    }
    if (Test-Path -LiteralPath (Join-Path $condaTcl "init.tcl")) {
        $env:TCL_LIBRARY = $condaTcl
    }
    if (Test-Path -LiteralPath (Join-Path $condaTk "tk.tcl")) {
        $env:TK_LIBRARY = $condaTk
    }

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

    # PyInstaller can resolve Tcl/Tk DLLs from the base Anaconda install while
    # collecting the script libraries from a conda environment. Synchronize the
    # script libraries to the version of the DLL that was actually packaged.
    $portableInternal = Join-Path $portableDir "_internal"
    $packagedTclDll = Join-Path $portableInternal "tcl86t.dll"
    $packagedTclVersion = (Get-Item -LiteralPath $packagedTclDll).VersionInfo.FileVersion
    $candidateBaseRoot = Split-Path -Parent (Split-Path -Parent $pythonRoot)
    $dataRoots = @(
        (Join-Path $pythonRoot "Library\lib"),
        (Join-Path $candidateBaseRoot "Library\lib")
    ) | Select-Object -Unique
    $matchingDataRoot = $null
    foreach ($dataRoot in $dataRoots) {
        $candidateInit = Join-Path $dataRoot "tcl8.6\init.tcl"
        $candidateTk = Join-Path $dataRoot "tk8.6\tk.tcl"
        if (
            (Test-Path -LiteralPath $candidateInit) -and
            (Test-Path -LiteralPath $candidateTk)
        ) {
            $requirement = Select-String -LiteralPath $candidateInit `
                -Pattern "package require -exact Tcl" |
                Select-Object -First 1
            if ($requirement.Line.Contains($packagedTclVersion)) {
                $matchingDataRoot = $dataRoot
                break
            }
        }
    }
    if ($null -eq $matchingDataRoot) {
        throw "No Tcl/Tk script library matches packaged Tcl $packagedTclVersion"
    }
    foreach ($mapping in @(
        @{ Source = "tcl8.6"; Destination = "_tcl_data" },
        @{ Source = "tk8.6"; Destination = "_tk_data" }
    )) {
        $sourceData = Join-Path $matchingDataRoot $mapping.Source
        $destinationData = Join-Path $portableInternal $mapping.Destination
        if (Test-Path -LiteralPath $destinationData) {
            Remove-Item -LiteralPath $destinationData -Recurse -Force
        }
        Copy-Item -LiteralPath $sourceData -Destination $destinationData -Recurse
    }

    $portableReadme = Join-Path $portableDir "PORTABLE_README.txt"
    @"
PDF Crop Tool V2 - Portable Edition
===================================

Keep PDFCropTool.exe and the _internal directory together.
Double-click PDFCropTool.exe, open or drop a PDF, adjust the crop box, and save a copy.
V2 includes a high-DPI interface, supersampled PDF preview, and larger margin controls.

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
    $env:PATH = $oldPath
    $env:TCL_LIBRARY = $oldTclLibrary
    $env:TK_LIBRARY = $oldTkLibrary
    if (Test-Path -LiteralPath $buildRoot) {
        Remove-Item -LiteralPath $buildRoot -Recurse -Force
    }
    if (
        (Test-Path -LiteralPath $buildParent) -and
        -not (Get-ChildItem -LiteralPath $buildParent -Force | Select-Object -First 1)
    ) {
        Remove-Item -LiteralPath $buildParent -Force
    }
}
