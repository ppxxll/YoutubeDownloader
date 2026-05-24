@echo off
chcp 65001 >nul
echo ============================================
echo   YouTube Video Downloader - Setup
echo ============================================
echo.

cd /d "%~dp0"

echo [1/3] Installing Python dependencies...

REM Try python -m pip first (more reliable than bare pip)
python -m pip install --upgrade pip -q 2>nul
python -m pip install -r requirements.txt -q
if %errorlevel% neq 0 (
    REM Fallback to pip command
    pip install -r requirements.txt -q 2>nul
    if %errorlevel% neq 0 (
        echo ERROR: Failed to install Python dependencies.
        echo        Make sure Python 3.8+ is installed and added to PATH.
        echo        Download: https://www.python.org/downloads/
        pause
        exit /b 1
    )
)
echo       Done.

echo.
echo [2/3] Setting up ffmpeg...

if not exist "tools" mkdir tools

REM Check if ffmpeg already exists
if exist "tools\ffmpeg.exe" (
    echo       ffmpeg already exists in tools\ folder.
    goto :ffmpeg_done
)

REM Try to find system ffmpeg
where ffmpeg >nul 2>&1
if %errorlevel% equ 0 (
    echo       System ffmpeg found.
    goto :ffmpeg_done
)

REM Try winget
where winget >nul 2>&1
if %errorlevel% equ 0 (
    echo       Installing ffmpeg via winget...
    winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements 2>nul
    if %errorlevel% equ 0 (
        echo       ffmpeg installed via winget.
        goto :ffmpeg_done
    )
)

REM Download portable ffmpeg
echo       Downloading portable ffmpeg (~120MB)...
curl -L -o tools\ffmpeg.zip "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" 2>nul
if %errorlevel% neq 0 (
    powershell -Command "Invoke-WebRequest -Uri 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' -OutFile 'tools\ffmpeg.zip'" 2>nul
)
if not exist "tools\ffmpeg.zip" (
    echo       WARNING: Could not download ffmpeg.
    echo       Please manually copy ffmpeg.exe and ffprobe.exe to the tools\ folder.
    echo       Download from: https://www.gyan.dev/ffmpeg/builds/
    goto :ffmpeg_done
)

echo       Extracting...
powershell -Command "Expand-Archive -Force -Path 'tools\ffmpeg.zip' -DestinationPath 'tools\ffmpeg_tmp'" 2>nul
if exist "tools\ffmpeg_tmp" (
    for /d %%d in (tools\ffmpeg_tmp\*) do (
        if exist "%%d\bin\ffmpeg.exe" (
            copy /Y "%%d\bin\ffmpeg.exe" "tools\" >nul 2>&1
            copy /Y "%%d\bin\ffprobe.exe" "tools\" >nul 2>&1
        )
    )
    rmdir /s /q tools\ffmpeg_tmp >nul 2>&1
    del tools\ffmpeg.zip >nul 2>&1
    echo       ffmpeg extracted to tools\ folder.
)

:ffmpeg_done
echo.
echo [3/3] Setup complete!

echo.
echo ============================================
echo   Setup complete!
echo.
echo   Start:  python app.py
echo   Open:   http://localhost:5000
echo ============================================
pause
