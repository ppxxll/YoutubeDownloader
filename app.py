import os
import re
import sys
import json
import time
import shutil
import uuid
import threading
import subprocess
import tempfile
import queue
import webbrowser
import logging
from pathlib import Path

from flask import Flask, render_template, request, jsonify, Response, send_file


def _resource_dir():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).parent


def _app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent


RESOURCE_DIR = _resource_dir()
PROJECT_DIR = _app_dir()
FFMPEG_EXE = RESOURCE_DIR / "tools" / "ffmpeg.exe"
DOWNLOADS_DIR = PROJECT_DIR / "downloads"
LOG_FILE = PROJECT_DIR / "YouTubeDownloader.log"
WORKER_STDOUT_ENV = "YTDLP_WORKER_STDOUT"
WORKER_STDERR_ENV = "YTDLP_WORKER_STDERR"

app = Flask(__name__, template_folder=str(RESOURCE_DIR / "templates"))

_tasks = {}
_tasks_lock = threading.Lock()

# Windows reserved filenames that File System Access API rejects
_WINDOWS_RESERVED = {
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
}
_COOKIE_BROWSERS = {"chrome", "edge", "firefox", "brave"}


def _setup_file_logging():
    logging.basicConfig(
        filename=LOG_FILE,
        level=logging.INFO,
        encoding="utf-8",
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app.logger.handlers.clear()
    app.logger.propagate = True
    logging.getLogger("werkzeug").setLevel(logging.INFO)


def sanitize_filename(name):
    """Sanitize filename using whitelist — only keep characters known safe
    for both Windows filesystem and File System Access API."""
    result = []
    for ch in name:
        cp = ord(ch)
        # ASCII letters, digits, basic punctuation safe in filenames
        if ord('a') <= cp <= ord('z') or ord('A') <= cp <= ord('Z') or ord('0') <= cp <= ord('9'):
            result.append(ch)
        elif ch in (' ', '-', '_', '.', '(', ')', '[', ']'):
            result.append(ch)
        # CJK Unified Ideographs + Extensions
        elif 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0xF900 <= cp <= 0xFAFF:
            result.append(ch)
        # Hiragana, Katakana
        elif 0x3040 <= cp <= 0x309F or 0x30A0 <= cp <= 0x30FF:
            result.append(ch)
        # Hangul
        elif 0xAC00 <= cp <= 0xD7AF:
            result.append(ch)
        # Full-width parentheses
        elif ch in ('（', '）'):
            result.append(ch)
        # CJK full-width punctuation commonly in titles
        elif ch in ('、', '。', '，', '．', '：', '；', '！', '？'):
            result.append(ch)
        # All other characters: replace with a safe fallback (space or skip)
        # Skip zero-width, control, emoji, symbols, etc.
        elif ch.isspace():
            result.append(' ')
        # Everything else: silently dropped
    name = ''.join(result)
    # Strip leading/trailing dots and spaces
    name = name.strip('. ')
    # Collapse multiple spaces into one
    name = re.sub(r'\s+', ' ', name)
    # Truncate to safe length
    if len(name) > 100:
        name = name[:100]
    # Strip again after truncation
    name = name.strip('. ')
    # Handle Windows reserved names
    if name.upper() in _WINDOWS_RESERVED:
        name = '_' + name
    # Handle empty or dot-only result
    if not name or all(c == '.' for c in name):
        name = 'video_' + str(int(time.time()))
    return name


def find_ffmpeg():
    if FFMPEG_EXE.exists():
        return str(FFMPEG_EXE)
    return shutil.which("ffmpeg")


def _base_opts(proxy=None):
    opts = {"quiet": True, "no_warnings": True}
    if proxy:
        opts["proxy"] = proxy
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        opts["ffmpeg_location"] = str(Path(ffmpeg).parent)
    return opts


def _enable_high_dpi_awareness():
    if os.name != "nt":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _hide_console_window():
    if os.name != "nt":
        return
    try:
        import ctypes

        window = ctypes.windll.kernel32.GetConsoleWindow()
        if window:
            ctypes.windll.user32.ShowWindow(window, 0)
    except Exception:
        pass


def _stop_process(proc):
    if not proc or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _cleanup_download_cache(output_path):
    path = Path(output_path)
    for candidate in path.parent.glob(f"{path.stem}*"):
        if not candidate.is_file():
            continue
        try:
            candidate.unlink()
        except Exception:
            pass


def _cleanup_intermediate_cache(output_path):
    final_path = Path(output_path)
    for candidate in final_path.parent.glob(f"{final_path.stem}*"):
        if not candidate.is_file() or candidate == final_path:
            continue
        try:
            candidate.unlink()
        except Exception:
            pass


def _progress_payload(task):
    keys = [
        "overall_percent",
        "video_percent",
        "audio_percent",
        "phase",
        "speed",
        "eta",
        "status",
        "error",
        "had_merging",
    ]
    return {k: task.get(k, "") for k in keys}


def _yt_dlp_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--yt-dlp-worker"]
    return [sys.executable, "-m", "yt_dlp"]


def _cookie_args(cookie_browser=None, cookie_file=None):
    if cookie_file:
        path = Path(cookie_file)
        if not path.is_file():
            raise ValueError("Cookies 文件不存在，请重新选择 cookies.txt")
        return ["--cookies", str(path)]
    if cookie_browser:
        browser = cookie_browser.lower()
        if browser not in _COOKIE_BROWSERS:
            raise ValueError("不支持的浏览器 Cookies 来源")
        return ["--cookies-from-browser", browser]
    return []


def _friendly_yt_dlp_error(detail, action="获取视频信息"):
    if "Sign in to confirm you" in detail or "not a bot" in detail:
        return f"{action}失败: YouTube 要求登录验证，请选择已登录 YouTube 的浏览器 Cookies 或 cookies.txt 后重试"
    return f"{action}失败: {detail}"


def _new_worker_capture_file(suffix):
    fd, path = tempfile.mkstemp(prefix="youtube_downloader_", suffix=suffix)
    os.close(fd)
    return Path(path)


def _worker_environment(stdout_path=None, stderr_path=None):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if getattr(sys, "frozen", False):
        if stdout_path:
            env[WORKER_STDOUT_ENV] = str(stdout_path)
        if stderr_path:
            env[WORKER_STDERR_ENV] = str(stderr_path)
    return env


def _read_capture_file(path):
    if not path or not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _remove_capture_files(*paths):
    for path in paths:
        if not path:
            continue
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def _attach_worker_streams():
    stdout_path = os.environ.get(WORKER_STDOUT_ENV)
    stderr_path = os.environ.get(WORKER_STDERR_ENV)

    if stdout_path:
        sys.stdout = open(stdout_path, "w", encoding="utf-8", errors="replace", buffering=1)
    elif sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")

    if stderr_path and stderr_path == stdout_path:
        sys.stderr = sys.stdout
    elif stderr_path:
        sys.stderr = open(stderr_path, "w", encoding="utf-8", errors="replace", buffering=1)
    elif sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")


def _iter_captured_output(proc, capture_path):
    offset = 0
    pending = ""
    while True:
        try:
            with capture_path.open("r", encoding="utf-8", errors="replace") as captured:
                captured.seek(offset)
                chunk = captured.read()
                offset = captured.tell()
        except OSError:
            chunk = ""

        if chunk:
            pending += chunk
            lines = pending.splitlines(keepends=True)
            pending = ""
            for line in lines:
                if line.endswith(("\n", "\r")):
                    yield line
                else:
                    pending = line

        if proc.poll() is not None:
            if pending:
                yield pending
            return

        yield None
        time.sleep(0.2)


def _iter_piped_output(proc):
    output_queue = queue.Queue()
    complete = object()

    def read_lines():
        try:
            for line in proc.stdout:
                output_queue.put(line)
        finally:
            output_queue.put(complete)

    threading.Thread(target=read_lines, daemon=True).start()
    while True:
        try:
            line = output_queue.get(timeout=0.2)
        except queue.Empty:
            yield None
            continue
        if line is complete:
            return
        yield line


def _extract_video_info(url, proxy=None, cookie_browser=None, cookie_file=None):
    cmd = _yt_dlp_command() + [
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--quiet",
        "--no-warnings",
        "--socket-timeout",
        "20",
        "--retries",
        "1",
    ]
    if proxy:
        cmd.extend(["--proxy", proxy])
    cmd.extend(_cookie_args(cookie_browser, cookie_file))
    cmd.append(url)

    stdout_path = None
    stderr_path = None
    try:
        if getattr(sys, "frozen", False):
            stdout_path = _new_worker_capture_file(".out")
            stderr_path = _new_worker_capture_file(".err")
            result = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
                env=_worker_environment(stdout_path, stderr_path),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            stdout = _read_capture_file(stdout_path)
            stderr = _read_capture_file(stderr_path)
        else:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                env=_worker_environment(),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            stdout = result.stdout
            stderr = result.stderr
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("获取视频信息超时，请检查 VPN 或填写代理地址后重试") from e
    finally:
        _remove_capture_files(stdout_path, stderr_path)

    if result.returncode != 0:
        detail = (stderr or stdout or "未知错误").strip().splitlines()[-1]
        raise RuntimeError(_friendly_yt_dlp_error(detail))

    try:
        return json.loads(stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError("获取视频信息失败: 下载组件返回了无效数据") from e


def _start_task_thread(task_id):
    task = _tasks.get(task_id)
    if not task:
        return None

    thread = threading.Thread(
        target=_do_download,
        args=(
            task_id,
            task["url"],
            task["format_id"],
            task.get("proxy"),
            task["output_path"],
            task["has_audio"],
            task.get("cookie_browser"),
            task.get("cookie_file"),
        ),
        daemon=True,
    )
    task["thread"] = thread
    thread.start()
    return thread


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/folder/select", methods=["POST"])
def select_folder():
    try:
        _enable_high_dpi_awareness()

        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title="选择视频保存文件夹")
        root.destroy()

        if not folder:
            return jsonify({"cancelled": True, "path": ""})
        return jsonify({"cancelled": False, "path": str(Path(folder))})
    except Exception as e:
        app.logger.exception("Folder selection failed")
        return jsonify({"error": f"打开文件夹选择器失败: {e}"}), 500


@app.route("/cookies/select", methods=["POST"])
def select_cookies_file():
    try:
        _enable_high_dpi_awareness()

        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass
        root.attributes("-topmost", True)
        cookies_file = filedialog.askopenfilename(
            title="选择 cookies.txt",
            filetypes=[("Cookies 文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        root.destroy()

        if not cookies_file:
            return jsonify({"cancelled": True, "path": ""})
        return jsonify({"cancelled": False, "path": str(Path(cookies_file))})
    except Exception as e:
        app.logger.exception("Cookies file selection failed")
        return jsonify({"error": f"打开 Cookies 文件选择器失败: {e}"}), 500


@app.route("/formats", methods=["POST"])
def get_formats():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    proxy = (data.get("proxy") or "").strip()
    cookie_browser = (data.get("cookie_browser") or "").strip().lower()
    cookie_file = (data.get("cookie_file") or "").strip()

    if not url:
        return jsonify({"error": "请输入 YouTube 链接"}), 400

    try:
        _cookie_args(cookie_browser if cookie_browser else None, cookie_file if cookie_file else None)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    try:
        info = _extract_video_info(
            url,
            proxy if proxy else None,
            cookie_browser if cookie_browser else None,
            cookie_file if cookie_file else None,
        )

        formats = []
        for f in info.get("formats", []):
            if f.get("vcodec") == "none":
                continue
            height = f.get("height")
            if not height or height < 144:
                continue

            acodec = f.get("acodec")
            has_audio = bool(acodec) and acodec != "none"
            filesize = f.get("filesize") or f.get("filesize_approx") or 0
            size_str = f"{filesize / 1024 / 1024:.1f} MB" if filesize else "未知"

            formats.append(
                {
                    "id": f["format_id"],
                    "resolution": f"{height}p",
                    "fps": str(f.get("fps") or ""),
                    "ext": f.get("ext", ""),
                    "codec": (f.get("vcodec") or "")[:25],
                    "has_audio": has_audio,
                    "note": f.get("format_note", ""),
                    "size": size_str,
                }
            )

        return jsonify(
            {
                "title": info.get("title", "未知"),
                "duration": info.get("duration", 0),
                "thumbnail": info.get("thumbnail", ""),
                "formats": formats,
            }
        )

    except Exception as e:
        app.logger.exception("Format extraction failed for URL: %s", url)
        return jsonify({"error": str(e)}), 500


def _do_download(task_id, url, format_id, proxy, output_path, has_audio, cookie_browser=None, cookie_file=None):
    """Run in background thread. Tracks per-phase progress (video/audio/merging)."""
    task = _tasks.get(task_id)
    if not task:
        return

    capture_path = None
    try:
        if task.get("cancel_requested"):
            _cleanup_download_cache(output_path)
            task["phase"] = "cancelled"
            task["status"] = "cancelled"
            task["error"] = "下载已取消，已删除本地缓存"
            return
        if task.get("pause_requested"):
            task["phase"] = "paused"
            task["status"] = "paused"
            task["error"] = ""
            return

        task["status"] = "downloading"
        task["phase"] = "video" if not has_audio else "downloading"
        task["error"] = ""
        task["speed"] = ""
        task["eta"] = ""
        task["video_percent"] = 0
        if has_audio:
            task["audio_percent"] = 100
        else:
            task["audio_percent"] = 0
        task["overall_percent"] = 0
        task["had_merging"] = False

        format_str = (
            format_id
            if has_audio
            else f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/best"
        )

        cmd = _yt_dlp_command() + [
            "-f",
            format_str,
            "--merge-output-format",
            "mp4",
            "-o",
            output_path,
            "--newline",
            "--continue",
            "--no-simulate",
            url,
        ]

        ffmpeg = find_ffmpeg()
        if ffmpeg:
            cmd.extend(["--ffmpeg-location", str(Path(ffmpeg).parent)])
        if proxy:
            cmd.extend(["--proxy", proxy])
        cmd.extend(_cookie_args(cookie_browser, cookie_file))

        if getattr(sys, "frozen", False):
            capture_path = _new_worker_capture_file(".download.log")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL if capture_path else subprocess.PIPE,
            stderr=subprocess.DEVNULL if capture_path else subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=_worker_environment(capture_path, capture_path),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        task["proc"] = proc

        download_count = 0
        merge_recovered = False
        merge_size = None
        merge_stable_since = None
        last_error_line = ""
        output_lines = _iter_captured_output(proc, capture_path) if capture_path else _iter_piped_output(proc)

        for line in output_lines:
            if task.get("cancel_requested") or task.get("pause_requested"):
                _stop_process(proc)
                break

            if line is None:
                if task["phase"] == "merging":
                    final_file = Path(output_path)
                    if final_file.exists() and final_file.stat().st_size > 0:
                        current_size = final_file.stat().st_size
                        if current_size != merge_size:
                            merge_size = current_size
                            merge_stable_since = time.monotonic()
                        elif merge_stable_since and time.monotonic() - merge_stable_since >= 10:
                            app.logger.warning(
                                "Download task %s produced a stable merged file but worker did not exit; closing worker",
                                task_id,
                            )
                            _stop_process(proc)
                            merge_recovered = True
                            break
                continue

            line_str = line.strip()
            if "ERROR:" in line_str:
                last_error_line = line_str

            # Detect start of a new download stream
            if '[download] Destination:' in line_str:
                download_count += 1
                if download_count == 1:
                    task["phase"] = "video"
                elif download_count == 2:
                    task["phase"] = "audio"
                continue

            # Parse download progress percentage
            m = re.search(r"\[download\]\s+(\d+\.?\d*)%", line_str)
            if m:
                pct = float(m.group(1))

                if has_audio:
                    # Single download (format already has audio), 0-100%
                    task["video_percent"] = pct
                    task["audio_percent"] = 100  # Included, skip
                    task["overall_percent"] = pct
                elif download_count <= 1:
                    # First download: video stream, maps to 0-45%
                    task["video_percent"] = pct
                    task["overall_percent"] = pct * 0.45
                else:
                    # Second download: audio stream, maps to 45-90%
                    task["audio_percent"] = pct
                    task["overall_percent"] = 45 + pct * 0.45

                # Speed
                sm = re.search(r"at\s+([\d.]+\w+/\w+)", line_str)
                if sm:
                    task["speed"] = sm.group(1)

                # ETA
                em = re.search(r"ETA\s+(\S+)", line_str)
                if em:
                    task["eta"] = em.group(1)

                continue

            # Detect merging phase
            if "[Merger]" in line_str or "[VideoRemuxer]" in line_str or "[ExtractAudio]" in line_str:
                task["had_merging"] = True
                task["phase"] = "merging"
                task["overall_percent"] = 90
                task["video_percent"] = 100
                if not has_audio:
                    task["audio_percent"] = 100
                continue

        proc.wait()
        task["proc"] = None

        if task.get("cancel_requested"):
            _cleanup_download_cache(output_path)
            task["phase"] = "cancelled"
            task["status"] = "cancelled"
            task["error"] = "下载已取消，已删除本地缓存"
            task["speed"] = ""
            task["eta"] = ""
            return

        if task.get("pause_requested"):
            task["phase"] = "paused"
            task["status"] = "paused"
            task["error"] = ""
            task["speed"] = ""
            task["eta"] = ""
            return

        if proc.returncode != 0 and not merge_recovered:
            task["phase"] = "error"
            task["status"] = "error"
            task["error"] = (
                _friendly_yt_dlp_error(last_error_line, "下载")
                if last_error_line
                else "下载失败，请检查链接、代理或登录验证设置"
            )
            return

        if not Path(output_path).exists() or Path(output_path).stat().st_size == 0:
            task["phase"] = "error"
            task["status"] = "error"
            task["error"] = "下载文件为空"
            return

        if merge_recovered:
            _cleanup_intermediate_cache(output_path)

        task["overall_percent"] = 100
        task["video_percent"] = 100
        task["audio_percent"] = 100
        task["phase"] = "complete"
        task["status"] = "complete"

    except Exception as e:
        if task.get("cancel_requested"):
            _cleanup_download_cache(output_path)
            task["phase"] = "cancelled"
            task["status"] = "cancelled"
            task["error"] = "下载已取消，已删除本地缓存"
            task["speed"] = ""
            task["eta"] = ""
            return
        if task.get("pause_requested"):
            task["phase"] = "paused"
            task["status"] = "paused"
            task["error"] = ""
            task["speed"] = ""
            task["eta"] = ""
            return
        task["phase"] = "error"
        task["status"] = "error"
        task["error"] = str(e)
        app.logger.exception("Download task %s failed", task_id)
    finally:
        task["proc"] = None
        _remove_capture_files(capture_path)


@app.route("/download/start", methods=["POST"])
def start_download():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    format_id = (data.get("format_id") or "").strip()
    proxy = (data.get("proxy") or "").strip()
    cookie_browser = (data.get("cookie_browser") or "").strip().lower()
    cookie_file = (data.get("cookie_file") or "").strip()
    save_path = (data.get("save_path") or "").strip()
    raw_title = (data.get("title") or "").strip()
    keep_file = bool(data.get("keep_file", False))
    has_audio = data.get("has_audio", False)

    if not url or not format_id:
        return jsonify({"error": "缺少 url 或 format_id 参数"}), 400

    try:
        _cookie_args(cookie_browser if cookie_browser else None, cookie_file if cookie_file else None)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    safe_title = sanitize_filename(raw_title) if raw_title else "video"

    task_id = uuid.uuid4().hex[:8]
    filename = f"{safe_title}.mp4"

    save_mode = "browser_download"

    # Determine output directory
    if save_path and Path(save_path).is_dir():
        output_dir = Path(save_path)
        keep_file = True  # User-specified path: keep the file
        save_mode = "server_path"
    elif save_path:
        # Path doesn't exist, try to create it
        try:
            Path(save_path).mkdir(parents=True, exist_ok=True)
            output_dir = Path(save_path)
            keep_file = True
            save_mode = "server_path"
        except Exception:
            output_dir = DOWNLOADS_DIR
            output_dir.mkdir(exist_ok=True)
            keep_file = False
    else:
        output_dir = DOWNLOADS_DIR
        output_dir.mkdir(exist_ok=True)
        # keep_file is already set from the request

    output_path = str(output_dir / f"{safe_title}_{task_id}.mp4")

    with _tasks_lock:
        _tasks[task_id] = {
            "task_id": task_id,
            "overall_percent": 0,
            "video_percent": 0,
            "audio_percent": 0,
            "phase": "starting",
            "speed": "",
            "eta": "",
            "status": "starting",
            "output_path": output_path,
            "filename": filename,
            "error": "",
            "keep_file": keep_file,
            "save_mode": save_mode,
            "had_merging": False,
            "url": url,
            "format_id": format_id,
            "proxy": proxy if proxy else None,
            "cookie_browser": cookie_browser if cookie_browser else None,
            "cookie_file": cookie_file if cookie_file else None,
            "has_audio": has_audio,
            "proc": None,
            "pause_requested": False,
            "cancel_requested": False,
        }

    _start_task_thread(task_id)

    return jsonify(
        {
            "task_id": task_id,
            "filename": filename,
            "save_mode": save_mode,
            "saved_path": output_path if save_mode == "server_path" else "",
        }
    )


@app.route("/download/pause/<task_id>", methods=["POST"])
def pause_download(task_id):
    task = _tasks.get(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404

    if task["status"] == "paused":
        return jsonify({"ok": True, "status": "paused"})
    if task["status"] not in ("starting", "downloading", "pausing"):
        return jsonify({"error": "当前任务不能暂停"}), 409

    task["pause_requested"] = True
    task["status"] = "pausing"
    task["phase"] = "paused"
    task["speed"] = ""
    task["eta"] = ""
    _stop_process(task.get("proc"))

    if not task.get("proc"):
        task["status"] = "paused"
    return jsonify({"ok": True, "status": task["status"]})


@app.route("/download/resume/<task_id>", methods=["POST"])
def resume_download(task_id):
    task = _tasks.get(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    if task["status"] not in ("paused",):
        return jsonify({"error": "当前任务不能继续"}), 409

    task["pause_requested"] = False
    task["cancel_requested"] = False
    task["status"] = "starting"
    task["phase"] = "starting"
    task["error"] = ""
    task["speed"] = ""
    task["eta"] = ""
    _start_task_thread(task_id)
    return jsonify({"ok": True, "status": "starting"})


@app.route("/download/cancel/<task_id>", methods=["POST"])
def cancel_download(task_id):
    task = _tasks.get(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    if task["status"] == "complete":
        return jsonify({"error": "任务已完成，不能取消"}), 409

    task["cancel_requested"] = True
    task["pause_requested"] = False
    task["status"] = "cancelled"
    task["phase"] = "cancelled"
    task["speed"] = ""
    task["eta"] = ""
    task["error"] = "下载已取消，已删除本地缓存"
    _stop_process(task.get("proc"))
    _cleanup_download_cache(task["output_path"])
    return jsonify({"ok": True, "status": "cancelled"})


@app.route("/progress/<task_id>")
def progress(task_id):
    """SSE endpoint - streams download progress to the browser."""

    def generate():
        while True:
            task = _tasks.get(task_id)
            if not task:
                yield f"data: {json.dumps({'status': 'error', 'error': '任务不存在'})}\n\n"
                return

            yield f"data: {json.dumps(_progress_payload(task))}\n\n"

            if task["status"] in ("complete", "error", "cancelled"):
                return

            time.sleep(0.5)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/download/file/<task_id>")
def download_file(task_id):
    task = _tasks.get(task_id)
    if not task or task["status"] != "complete":
        return jsonify({"error": "文件尚未准备好"}), 404

    file_path = Path(task["output_path"])
    if not file_path.exists():
        return jsonify({"error": "文件已不存在"}), 404

    keep_file = task.get("keep_file", False)

    if not keep_file:
        # Default: cleanup after serving
        def cleanup():
            time.sleep(5)
            try:
                file_path.unlink(missing_ok=True)
            except Exception:
                pass
            with _tasks_lock:
                _tasks.pop(task_id, None)

        threading.Thread(target=cleanup, daemon=True).start()
    else:
        # User-specified path: keep the file, just clean up task entry
        def cleanup_task():
            time.sleep(5)
            with _tasks_lock:
                _tasks.pop(task_id, None)

        threading.Thread(target=cleanup_task, daemon=True).start()

    return send_file(
        file_path,
        mimetype="video/mp4",
        as_attachment=True,
        download_name=task["filename"],
    )


@app.route("/api/shutdown", methods=["POST"])
def shutdown():
    def _shutdown():
        time.sleep(0.5)
        os._exit(0)

    threading.Thread(target=_shutdown, daemon=True).start()
    return jsonify({"status": "ok"})


# Cleanup old tasks periodically (10 minutes)
def _cleanup_old_tasks():
    while True:
        time.sleep(600)
        with _tasks_lock:
            stale = [tid for tid, t in _tasks.items() if t["status"] in ("complete", "error", "cancelled")]
            for tid in stale:
                t = _tasks.pop(tid, None)
                if t and not t.get("keep_file") and Path(t["output_path"]).exists():
                    try:
                        Path(t["output_path"]).unlink()
                    except Exception:
                        pass


threading.Thread(target=_cleanup_old_tasks, daemon=True).start()


if __name__ == "__main__":
    if getattr(sys, "frozen", False) and len(sys.argv) > 1 and sys.argv[1] == "--yt-dlp-worker":
        _attach_worker_streams()
        from yt_dlp import main as yt_dlp_main

        yt_dlp_main(sys.argv[2:])
    elif getattr(sys, "frozen", False):
        _hide_console_window()
        _setup_file_logging()
        app.logger.info("Starting YouTubeDownloader at http://127.0.0.1:5000")
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
        app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
    else:
        app.run(host="0.0.0.0", port=5000, debug=True, threaded=True)
