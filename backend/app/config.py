"""应用配置。全部通过环境变量控制，容器内使用 /data 与 /media。"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = BASE_DIR / "backend"


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser().resolve() if raw else default.resolve()


def _read_version() -> str:
    env = os.environ.get("APP_VERSION", "").strip()
    if env:
        return env
    candidates = [BASE_DIR / "VERSION", BACKEND_DIR.parent / "VERSION", Path("/app/VERSION")]
    for candidate in candidates:
        try:
            value = candidate.read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            continue
    return "1.0.0"


APP_NAME = "DK 影片快筛"
APP_VERSION = _read_version()

# 数据、媒体、静态资源路径
DATA_DIR = _env_path("DATA_DIR", BASE_DIR / ".dev-data")
MEDIA_ROOT = _env_path("MEDIA_ROOT", BASE_DIR / ".dev-media")
STATIC_DIR = _env_path("STATIC_DIR", BASE_DIR / "frontend" / "dist")
SCREENSHOT_DIR = DATA_DIR / "screenshots"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "app.db"


def default_screenshot_dir() -> Path:
    return (DATA_DIR / "screenshots").resolve(strict=False)

# 运行参数
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8080"))
DESKTOP_MODE = os.environ.get("DESKTOP_MODE", "false").lower() in {"1", "true", "yes"}
FFMPEG_BIN = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = os.environ.get("FFPROBE_BIN", "ffprobe")
TZ = os.environ.get("TZ", "Asia/Shanghai")

# 登录与会话
APP_PASSWORD = os.environ.get("APP_PASSWORD") or "admin123"
SESSION_SECRET_ENV = os.environ.get("SESSION_SECRET", "").strip()
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "7"))
COOKIE_NAME = "dk_session"
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() in {"1", "true", "yes"}
LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "8"))
LOGIN_WINDOW_SECONDS = 300

# 影片识别
VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".avi",
        ".wmv",
        ".mov",
        ".ts",
        ".flv",
        ".webm",
        ".m4v",
        ".mpg",
        ".mpeg",
        ".m2ts",
        ".mts",
        ".vob",
        ".3gp",
        ".ogv",
        ".rmvb",
        ".rm",
        ".divx",
        ".f4v",
        ".mxf",
    }
)
SKIP_DIR_NAMES = frozenset(
    {
        "@eadir",
        "#recycle",
        "$recycle.bin",
        "system volume information",
        "lost+found",
        ".git",
        ".svn",
        ".snapshot",
        "@recycle",
        "thumbnails",
    }
)

# 截图（新截图默认使用原片分辨率 WebP，旧 .jpg 缓存原样兼容展示）
SCREENSHOT_SUFFIX = ".webp"
SCREENSHOT_FALLBACK_SUFFIX = ".jpg"
SCREENSHOT_MIN_BYTES = 512
SCREENSHOT_CHUNK_SIZE = 3
SCREENSHOT_TIMEOUT_SECONDS = int(os.environ.get("SCREENSHOT_TIMEOUT_SECONDS", "90"))
SCREENSHOT_MAX_ATTEMPTS = 3

# 其他限制
QUEUE_MAX_LIMIT = 50
PAGE_MAX_SIZE = 100
LOGIN_COOKIE_MAX_AGE = SESSION_DAYS * 86400
