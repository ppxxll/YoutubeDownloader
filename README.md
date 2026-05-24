# YouTube Video Downloader

A self-hosted YouTube video downloader with web UI. Paste a YouTube link, pick a resolution, and download videos with audio — all from your browser.

Built with Flask + yt-dlp + FFmpeg. Ships as a standalone `.exe` (no Python required for end users).

## Features

- **Web-based UI** — clean, responsive, light theme
- **Multi-resolution** — 144p to 4K, with frame rate info
- **Audio merging** — auto-downloads best audio track and merges with FFmpeg
- **Real-time progress** — separate progress bars for video/audio download and merging
- **Pause / Resume / Cancel** — with yt-dlp checkpoint caching
- **Folder picker** — uses native system folder dialog to choose save location
- **Cookie support** — login via Chrome/Edge/Firefox/Brave cookies
- **Auto-shutdown** — closing the browser tab stops the background process

## Quick Start

### Option 1: Run the exe (end users)

[Download YouTubeDownloader.exe](https://github.com/YOUR_USER/YOUR_REPO/releases) and double-click. No Python, FFmpeg, or yt-dlp needed.

### Option 2: Run from source

```bash
# 1. Install dependencies
setup.bat

# 2. Start
python app.py

# 3. Open browser
# http://localhost:5000
```

**Requirements:** Python 3.8+, Windows 10/11 (macOS/Linux also work with ffmpeg installed).

## Build exe

```bash
# Run packaging script
package.bat

# Output: dist/YouTubeDownloader.exe
```

## Project Structure

```
app.py              # Flask backend
templates/
  index.html        # Web UI
setup.bat           # Dependency installer (Python + ffmpeg)
package.bat         # PyInstaller wrapper
package.ps1         # PyInstaller packaging script
requirements.txt    # Python deps (Flask, yt-dlp)
```

## Notes

- **CN users:** YouTube is blocked in mainland China. Use a system VPN / global proxy.
- Downloaded videos are for personal study only. Respect YouTube's ToS and copyright.
- [中文使用说明](使用说明.md)

## License

MIT
