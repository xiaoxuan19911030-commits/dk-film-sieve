"""DK 影片快筛 Windows 独立桌面入口（Edge WebView2 原生窗口 + 内置 Uvicorn 服务）。"""

from __future__ import annotations

import argparse
import ctypes
import http.cookiejar
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_TITLE = "DK 影片快筛"
SINGLE_INSTANCE_MUTEX_NAME = "Local\\DKFilmSieveDesktopMutex"


def _resolve_paths() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bundle_dir = Path(getattr(sys, "_MEIPASS", exe_dir)).resolve()
    else:
        bundle_dir = Path(__file__).resolve().parents[1]
        exe_dir = bundle_dir
    return exe_dir, bundle_dir


def _resolve_data_dir(exe_dir: Path) -> Path:
    """选择运行数据目录：优先环境变量与便携同级 data/，安装版写入 %LOCALAPPDATA%/DKFilmSieve/data。"""
    env_dir = os.environ.get("DK_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    portable_data = exe_dir / "data"
    if portable_data.is_dir():
        return portable_data

    local_app_data = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    installed_data = local_app_data / "DKFilmSieve" / "data"
    if (exe_dir / "installed.flag").is_file():
        return installed_data

    if os.name == "nt":
        for root_env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            root_val = os.environ.get(root_env, "").strip()
            if not root_val:
                continue
            try:
                if exe_dir.resolve(strict=False).is_relative_to(Path(root_val).resolve(strict=False)):
                    return installed_data
            except (OSError, ValueError):
                continue

    try:
        portable_data.mkdir(parents=True, exist_ok=True)
        probe = portable_data / f".dk_write_probe_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return portable_data
    except OSError:
        return installed_data


def _find_icon(exe_dir: Path, bundle_dir: Path) -> Path | None:
    for candidate in (
        bundle_dir / "icon.ico",
        exe_dir / "icon.ico",
        bundle_dir / "desktop" / "icon.ico",
        exe_dir / "desktop" / "icon.ico",
    ):
        if candidate.is_file():
            return candidate
    return None


def _load_tray_image(icon_path: Path | None):
    from PIL import Image, ImageDraw

    if icon_path is not None and icon_path.is_file():
        try:
            with Image.open(icon_path) as img:
                return img.convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (11, 15, 23, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(16, 24, 38, 255), outline=(56, 217, 169, 255), width=3)
    draw.polygon([(25, 20), (47, 32), (25, 44)], fill=(56, 217, 169, 255))
    return img


def _bring_window_to_front(title: str = APP_TITLE) -> bool:
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        SW_SHOW = 5
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _acquire_single_instance_mutex():
    """防止重复双击托盘已常驻的桌面应用启动第二份实例。"""
    if os.name != "nt":
        return None, True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX_NAME)
        last_err = kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if handle and last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None, False
        return handle, True
    except Exception:
        return None, True


def _find_static_dir(exe_dir: Path, bundle_dir: Path) -> Path:
    candidates = [
        bundle_dir / "static",
        exe_dir / "static",
        bundle_dir / "frontend" / "dist",
        exe_dir / "frontend" / "dist",
    ]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return candidates[0]


def _find_tool(name: str, exe_dir: Path, bundle_dir: Path) -> str:
    exe_name = f"{name}.exe" if os.name == "nt" else name
    for candidate in (
        exe_dir / "bin" / exe_name,
        bundle_dir / "bin" / exe_name,
    ):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return str(candidate)
    found = shutil.which(name)
    return found or exe_name


def _pick_free_port(preferred: int = 18686) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return 18686


def _wait_health(base_url: str, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=2.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def _configure_env(exe_dir: Path, bundle_dir: Path, data_dir: Path, port: int) -> None:
    os.environ["DESKTOP_MODE"] = "1"
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["MEDIA_ROOT"] = str(data_dir / "_unused_media_root")
    os.environ["STATIC_DIR"] = str(_find_static_dir(exe_dir, bundle_dir))
    os.environ["FFMPEG_BIN"] = _find_tool("ffmpeg", exe_dir, bundle_dir)
    os.environ["FFPROBE_BIN"] = _find_tool("ffprobe", exe_dir, bundle_dir)
    os.environ["HOST"] = "127.0.0.1"
    os.environ["PORT"] = str(port)
    os.environ["COOKIE_SECURE"] = "false"
    os.environ["TZ"] = os.environ.get("TZ", "Asia/Shanghai")


def _start_uvicorn(port: int):
    import uvicorn
    from app.main import app

    if getattr(sys, "frozen", False):
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
    uv_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        workers=1,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(uv_config)
    # 桌面嵌入模式下信号由窗口/进程退出管理，关闭 uvicorn 自身信号覆盖
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, name="dk-uvicorn", daemon=True)
    thread.start()
    return server, thread


class DesktopBridge:
    """暴露给前端的桌面端原生能力（多/单文件夹选择框 + 打开资源管理器）。"""

    def __init__(self) -> None:
        self._window = None

    def bind_window(self, window) -> None:
        self._window = window

    def pick_folders(self) -> list[str]:
        if self._window is None:
            return []
        import webview

        folder_mode = (
            getattr(webview.FileDialog, "FOLDER", None)
            if hasattr(webview, "FileDialog")
            else getattr(webview, "FOLDER_DIALOG", 20)
        )
        result = self._window.create_file_dialog(folder_mode, allow_multiple=True)
        if not result:
            return []
        if isinstance(result, str):
            return [result]
        return [str(item) for item in result if item]

    def pick_folder(self) -> str:
        if self._window is None:
            return ""
        import webview

        folder_mode = (
            getattr(webview.FileDialog, "FOLDER", None)
            if hasattr(webview, "FileDialog")
            else getattr(webview, "FOLDER_DIALOG", 20)
        )
        result = self._window.create_file_dialog(folder_mode, allow_multiple=False)
        if not result:
            return ""
        if isinstance(result, str):
            return result
        if isinstance(result, (list, tuple)) and result:
            return str(result[0] or "")
        return str(result)

    def open_in_explorer(self, path: str) -> bool:
        target = Path(str(path or "").strip())
        if not target.exists():
            return False
        folder = target if target.is_dir() else target.parent
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return True
        webbrowser.open(folder.as_uri())
        return True


def _open_folder_safe(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        else:
            webbrowser.open(folder.as_uri())
    except Exception:
        pass


class _TrayController:
    """Windows 系统状态栏常驻托盘：支持最小化后台运行、恢复主窗口与完全退出。"""

    def __init__(self, window, data_dir: Path, icon_path: Path | None) -> None:
        self._window = window
        self._data_dir = data_dir
        self._icon_path = icon_path
        self._icon = None
        self.quitting = threading.Event()
        self.active = False
        self._notified_once = False

    def _current_cache_dir(self) -> Path:
        try:
            from app import config as app_config

            return Path(app_config.SCREENSHOT_DIR)
        except Exception:
            return self._data_dir / "screenshots"

    def show_window(self, *_args) -> None:
        try:
            self._window.show()
            self._window.restore()
        except Exception:
            pass
        _bring_window_to_front(APP_TITLE)

    def _open_cache(self, *_args) -> None:
        _open_folder_safe(self._current_cache_dir())

    def _open_data(self, *_args) -> None:
        _open_folder_safe(self._data_dir)

    def exit_app(self, *_args) -> None:
        self.quitting.set()
        self.stop()
        try:
            self._window.destroy()
        except Exception:
            pass

    def start(self) -> bool:
        try:
            import pystray

            image = _load_tray_image(self._icon_path)
            menu = pystray.Menu(
                pystray.MenuItem("显示主窗口", self.show_window, default=True),
                pystray.MenuItem("打开截图缓存目录", self._open_cache),
                pystray.MenuItem("打开数据目录", self._open_data),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出程序", self.exit_app),
            )
            icon = pystray.Icon("dk-film-sieve", image, APP_TITLE, menu=menu)
            icon.run_detached()
            self._icon = icon
            self.active = True
            return True
        except Exception:
            self.active = False
            return False

    def notify_minimized_once(self) -> None:
        if self._notified_once or self._icon is None:
            return
        self._notified_once = True

        def _send() -> None:
            try:
                self._icon.notify(
                    "已最小化到状态栏托盘，后台扫描与截图会继续运行；右键托盘图标可退出。",
                    APP_TITLE,
                )
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        self.active = False
        if icon is not None:
            try:
                icon.visible = False
            except Exception:
                pass
            try:
                icon.stop()
            except Exception:
                pass


def _run_browser_fallback(url: str) -> None:
    webbrowser.open(url)
    try:
        import tkinter as tk

        root = tk.Tk()
        root.title("DK 影片快筛")
        root.geometry("360x150")
        root.resizable(False, False)
        label = tk.Label(
            root,
            text=f"DK 影片快筛正在运行\n{url}\n（未检测到 WebView2，已改用默认浏览器打开）",
            pady=16,
        )
        label.pack()
        btn_frame = tk.Frame(root)
        btn_frame.pack(pady=6)
        tk.Button(btn_frame, text="重新打开页面", command=lambda: webbrowser.open(url), width=14).pack(
            side=tk.LEFT, padx=6
        )
        tk.Button(btn_frame, text="退出程序", command=root.destroy, width=12).pack(
            side=tk.LEFT, padx=6
        )
        root.mainloop()
    except Exception:
        while True:
            time.sleep(1)


def _run_smoke_check(exe_dir: Path, bundle_dir: Path, smoke_log: str | None) -> int:
    logs: list[str] = []

    def log(msg: str) -> None:
        logs.append(msg)
        print(msg, flush=True)

    tmp_root = Path(tempfile.mkdtemp(prefix="dk_desktop_smoke_"))
    server = None
    thread = None
    try:
        data_dir = tmp_root / "data"
        sample_dir = tmp_root / "sample_videos"
        data_dir.mkdir(parents=True, exist_ok=True)
        sample_dir.mkdir(parents=True, exist_ok=True)

        port = _pick_free_port(0)
        _configure_env(exe_dir, bundle_dir, data_dir, port)

        ffmpeg_bin = os.environ["FFMPEG_BIN"]
        sample_mp4 = sample_dir / "Smoke_640x360.mp4"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=3:size=640x360:rate=12",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "mpeg4",
                str(sample_mp4),
            ],
            capture_output=True,
            text=True,
            creationflags=creationflags,
        )
        if res.returncode != 0 or not sample_mp4.is_file():
            raise RuntimeError(f"Bundled ffmpeg failed: {res.stderr}")

        server, thread = _start_uvicorn(port)
        base_url = f"http://127.0.0.1:{port}"
        if not _wait_health(base_url, timeout=25.0):
            raise RuntimeError("Embedded uvicorn /api/health timed out")

        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

        def call_json(path: str, method: str = "GET", body: dict | None = None):
            data = None if body is None else json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json"} if data is not None else {}
            req = urllib.request.Request(
                f"{base_url}{path}", data=data, headers=headers, method=method
            )
            with opener.open(req, timeout=15.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        with opener.open(f"{base_url}/", timeout=10.0) as html_resp:
            html_text = html_resp.read().decode("utf-8", errors="ignore")
            assert html_resp.status == 200 and "<div id=\"root\">" in html_text

        st, sess = call_json("/api/auth/session")
        assert st == 200 and sess["desktop_mode"] is True and sess["auth_required"] is False, sess

        st, settings = call_json("/api/settings")
        assert st == 200 and settings["hardware"]["webp_supported"] is True, settings

        st, browse_drives = call_json("/api/directories/browse")
        assert st == 200 and browse_drives["media_root"] == "此电脑" and len(browse_drives["items"]) >= 1

        st, added = call_json("/api/directories", "POST", {"path": str(sample_dir), "name": "桌面自测"})
        assert st == 201, added

        st, _scan = call_json("/api/scan", "POST", {"mode": "full"})
        assert st == 202
        for _ in range(100):
            _, scan_st = call_json("/api/scan/status")
            if not scan_st["running"]:
                break
            time.sleep(0.1)

        _, q = call_json("/api/movies/queue", "POST", {"category": "unclassified", "limit": 10})
        assert len(q["items"]) == 1
        mid = q["items"][0]["id"]

        ready_shots = None
        for _ in range(120):
            _, s = call_json(f"/api/movies/{mid}/screenshots")
            if s["status"] == "ready":
                ready_shots = s
                break
            time.sleep(0.2)
        assert ready_shots is not None and len(ready_shots["screenshots"]) == 9
        assert ready_shots["screenshots"][0]["url"].split("?", 1)[0].endswith(".webp")

        range_req = urllib.request.Request(
            f"{base_url}/api/media/video/{mid}",
            headers={"Range": "bytes=0-255"},
        )
        with opener.open(range_req, timeout=10.0) as vr:
            assert vr.status == 206
            assert len(vr.read()) == 256

        import pystray  # noqa: F401
        import webview  # noqa: F401
        icon_path = _find_icon(exe_dir, bundle_dir)
        assert icon_path is not None and icon_path.is_file(), f"icon.ico missing near {bundle_dir}"
        tray_img = _load_tray_image(icon_path)
        assert tray_img.size[0] >= 16 and tray_img.size[1] >= 16
        inst_dir = tmp_root / "installed_probe"
        inst_dir.mkdir(parents=True, exist_ok=True)
        (inst_dir / "installed.flag").write_text("installed", encoding="utf-8")
        resolved_inst_data = _resolve_data_dir(inst_dir)
        assert resolved_inst_data.name == "data" and resolved_inst_data.parent.name == "DKFilmSieve"
        log("FROZEN_DESKTOP_SMOKE_OK")
        return 0
    except Exception as exc:
        log(f"FROZEN_DESKTOP_SMOKE_FAIL: {exc!r}")
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=8.0)
        shutil.rmtree(tmp_root, ignore_errors=True)
        if smoke_log:
            Path(smoke_log).write_text("\n".join(logs) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--smoke-check", action="store_true")
    parser.add_argument("--smoke-log", default=None)
    args, _ = parser.parse_known_args()

    exe_dir, bundle_dir = _resolve_paths()
    if args.smoke_check or os.environ.get("DK_DESKTOP_SMOKE") == "1":
        return _run_smoke_check(exe_dir, bundle_dir, args.smoke_log)

    mutex_handle, is_primary = _acquire_single_instance_mutex()
    if not is_primary:
        _bring_window_to_front(APP_TITLE)
        return 0

    data_dir = _resolve_data_dir(exe_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    port = _pick_free_port(18686)
    _configure_env(exe_dir, bundle_dir, data_dir, port)
    os.environ["DK_INITIAL_PAUSED"] = "1"

    server, thread = _start_uvicorn(port)
    url = f"http://127.0.0.1:{port}"
    tray: _TrayController | None = None
    try:
        if not _wait_health(url, timeout=25.0):
            raise RuntimeError("本地服务启动超时")

        try:
            import webview

            icon_path = _find_icon(exe_dir, bundle_dir)
            bridge = DesktopBridge()
            window = webview.create_window(
                APP_TITLE,
                url,
                width=1380,
                height=880,
                min_size=(960, 640),
                background_color="#0b0f17",
                js_api=bridge,
            )
            bridge.bind_window(window)
            tray = _TrayController(window, data_dir, icon_path)
            tray.start()

            def _safe_hide() -> None:
                if tray is not None and tray.quitting.is_set():
                    return
                try:
                    window.hide()
                except Exception:
                    pass

            def _on_closing() -> bool:
                if tray is None or tray.quitting.is_set() or not tray.active:
                    return True
                threading.Timer(0.03, _safe_hide).start()
                tray.notify_minimized_once()
                return False

            window.events.closing += _on_closing
            webview.start(
                gui="edgechromium",
                icon=str(icon_path) if icon_path else None,
            )
        except Exception:
            if tray is not None:
                tray.stop()
            _run_browser_fallback(url)
    finally:
        if tray is not None:
            tray.stop()
        server.should_exit = True
        thread.join(timeout=8.0)
        if mutex_handle and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
