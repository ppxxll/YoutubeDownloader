$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

Write-Host "========================================"
Write-Host "YouTube Downloader - packaging script"
Write-Host "========================================"
Write-Host ""

$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) {
    $python = (Get-Command py -ErrorAction SilentlyContinue)
}
if (-not $python) {
    throw "Python was not found. Please install Python 3.8+ first."
}

$pythonCmd = $python.Source
$pythonArgs = @()
if ($python.Name -eq "py.exe" -or $python.Name -eq "py") {
    $pythonArgs = @("-3")
}

Write-Host "[1/4] Installing runtime dependencies..."
& $pythonCmd @pythonArgs -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    throw "Installing runtime dependencies failed. Please check the output above."
}

Write-Host ""
Write-Host "[2/4] Checking PyInstaller..."
$previousErrorActionPreference = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $pythonCmd @pythonArgs -m PyInstaller --version *> $null
$pyInstallerMissing = $LASTEXITCODE -ne 0
$ErrorActionPreference = $previousErrorActionPreference
if ($pyInstallerMissing) {
    Write-Host "PyInstaller is not installed. Installing..."
    & $pythonCmd @pythonArgs -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) {
        throw "Installing PyInstaller failed. Please check the output above."
    }
}

Write-Host ""
Write-Host "[3/4] Cleaning old build files..."

# Check if the exe is currently running
$runningExe = Get-Process -Name "YouTubeDownloader" -ErrorAction SilentlyContinue
if ($runningExe) {
    Write-Host "ERROR: YouTubeDownloader.exe is currently running."
    Write-Host "Please close the app first, then re-run package.bat."
    Write-Host "If you can't find the window, open Task Manager and end the YouTubeDownloader process."
    pause
    exit 1
}

try { if (Test-Path build) { Remove-Item build -Recurse -Force -ErrorAction Stop } } catch {}
try { if (Test-Path dist) { Remove-Item dist -Recurse -Force -ErrorAction Stop } } catch {}
if (Test-Path YouTubeDownloader.spec) { Remove-Item YouTubeDownloader.spec -Force -ErrorAction SilentlyContinue }

Write-Host ""
Write-Host "[4/4] Building exe..."
& $pythonCmd @pythonArgs -m PyInstaller `
    --onefile `
    --windowed `
    --name YouTubeDownloader `
    --add-data "templates;templates" `
    --add-binary "tools\ffmpeg.exe;tools" `
    --add-binary "tools\ffprobe.exe;tools" `
    --collect-all yt_dlp `
    --hidden-import tkinter `
    --hidden-import tkinter.filedialog `
    app.py

if ($LASTEXITCODE -ne 0) {
    throw "Packaging failed. Please check the output above."
}

Write-Host ""
Write-Host "========================================"
Write-Host "Packaging complete"
Write-Host "Exe path: $PSScriptRoot\dist\YouTubeDownloader.exe"
Write-Host "========================================"
Write-Host ""
Write-Host "Double-click YouTubeDownloader.exe to start in the background and open the browser."
Write-Host "If the browser does not open automatically, visit http://127.0.0.1:5000"
