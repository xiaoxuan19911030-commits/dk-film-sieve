"""持久化设置（SQLite key/value）。"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from . import config, db, hardware, utils
from .utils import now_iso

logger = logging.getLogger(__name__)
SCREENSHOT_DIR_SETTING_KEY = "screenshot_dir"

DEFAULT_SETTINGS: dict[str, Any] = {
    "display_size": 520,
    "screenshot_count": 9,
    "screenshot_quality": 8,
    "screenshot_concurrency": 2,
    "prefetch_count": 4,
    "auto_scan_enabled": True,
    "scan_interval_minutes": 30,
    "scan_on_startup": True,
    "screenshots_paused": False,
    "cache_limit_gb": 20,
    "exclude_dir_names": [],
}

# 静态范围（screenshot_concurrency 上限由硬件配置动态决定）
INT_RANGES: dict[str, tuple[int, int]] = {
    "display_size": (160, 720),
    "screenshot_count": (3, 50),
    "screenshot_quality": (1, 10),
    "prefetch_count": (1, 12),
    "scan_interval_minutes": (1, 1440),
    "cache_limit_gb": (0, 10000),
}
BOOL_SETTINGS = {"auto_scan_enabled", "scan_on_startup", "screenshots_paused"}
LIST_STR_SETTINGS = {"exclude_dir_names"}
IGNORED_LEGACY_KEYS = {"screenshot_width"}
SETTING_KEYS = set(DEFAULT_SETTINGS)


def _int_ranges() -> dict[str, tuple[int, int]]:
    ranges = dict(INT_RANGES)
    ranges["screenshot_concurrency"] = (1, max(1, hardware.get_max_concurrency()))
    return ranges


def normalize_exclude_dir_names(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError("exclude_dir_names 必须是字符串数组")
    if len(raw) > 200:
        raise ValueError("全局排除目录名最多 200 项")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").replace("\x00", "").strip().strip("/\\")
        if not text:
            continue
        if "/" in text or "\\" in text:
            raise ValueError("全局排除目录名不能包含路径分隔符")
        text = text[:100]
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def validate_settings_patch(patch: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    ranges = _int_ranges()
    for key, value in patch.items():
        if key in IGNORED_LEGACY_KEYS:
            continue
        if key not in SETTING_KEYS:
            raise ValueError(f"未知设置项：{key}")
        if value is None:
            continue
        if key in BOOL_SETTINGS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} 必须是布尔值")
            clean[key] = value
            continue
        if key in LIST_STR_SETTINGS:
            clean[key] = normalize_exclude_dir_names(value)
            continue
        if key in ranges:
            if isinstance(value, bool):
                raise ValueError(f"{key} 必须是整数")
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是整数") from exc
            low, high = ranges[key]
            if number < low or number > high:
                if key == "screenshot_concurrency":
                    profile = hardware.get_hardware_profile()
                    mem = (
                        f"{profile['memory_gb']} GB 内存"
                        if profile.get("memory_gb") is not None
                        else "当前内存"
                    )
                    raise ValueError(
                        f"截图并发数必须在 {low}～{high} 之间（按当前设备 {profile['effective_cpus']} 核 CPU / {mem} 计算上限为 {high}）"
                    )
                raise ValueError(f"{key} 必须在 {low}～{high} 之间")
            clean[key] = number
            continue
        clean[key] = value
    return clean


def load_settings() -> dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    result["exclude_dir_names"] = []
    ranges = _int_ranges()
    rows = db.get_conn().execute("SELECT key, value FROM settings").fetchall()
    for row in rows:
        key = row["key"]
        if key not in DEFAULT_SETTINGS:
            continue
        value = db.json_load(row["value"], DEFAULT_SETTINGS[key])
        if key in BOOL_SETTINGS:
            result[key] = bool(value)
        elif key in LIST_STR_SETTINGS:
            try:
                result[key] = normalize_exclude_dir_names(value)
            except ValueError:
                result[key] = []
        elif key in ranges:
            try:
                result[key] = int(value)
            except (TypeError, ValueError):
                result[key] = DEFAULT_SETTINGS[key]
        else:
            result[key] = value
    for key, (low, high) in ranges.items():
        result[key] = max(low, min(high, int(result[key])))
    return result


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    clean = validate_settings_patch(patch)
    if clean:
        stamp = now_iso()
        with db.transaction() as conn:
            for key, value in clean.items():
                conn.execute(
                    """
                    INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, db.json_dump(value), stamp),
                )
    return load_settings()


def ensure_default_settings() -> None:
    conn = db.get_conn()
    existing = {
        row["key"]
        for row in conn.execute("SELECT key FROM settings").fetchall()
    }
    missing = {k: v for k, v in DEFAULT_SETTINGS.items() if k not in existing}
    if (
        "screenshots_paused" in missing
        and os.environ.get("DK_INITIAL_PAUSED", "").strip().lower() in {"1", "true", "yes"}
    ):
        movie_count = int(conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0])
        if movie_count == 0:
            missing["screenshots_paused"] = True
    if missing:
        save_settings(missing)


def screenshot_signature(settings: dict[str, Any] | None = None, fmt: str = "webp") -> str:
    s = settings or load_settings()
    return f"v2:{s['screenshot_count']}:orig:{s['screenshot_quality']}:{fmt}"


def get_saved_screenshot_dir() -> str:
    row = (
        db.get_conn()
        .execute("SELECT value FROM settings WHERE key=?", (SCREENSHOT_DIR_SETTING_KEY,))
        .fetchone()
    )
    if row is None:
        return ""
    value = db.json_load(row["value"], "")
    return str(value or "").strip()


def save_screenshot_dir(path_str: str) -> None:
    clean = str(path_str or "").strip()
    stamp = now_iso()
    with db.transaction() as tx:
        tx.execute(
            """
            INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (SCREENSHOT_DIR_SETTING_KEY, db.json_dump(clean), stamp),
        )


def apply_saved_screenshot_dir() -> Path:
    """启动时加载已保存的自定义截图保存目录；若未设置则保持当前配置。"""
    saved = get_saved_screenshot_dir()
    if not saved:
        return Path(config.SCREENSHOT_DIR)
    configured = [
        str(row["path"])
        for row in db.get_conn().execute("SELECT path FROM directories").fetchall()
        if row["path"]
    ]
    try:
        validated = utils.validate_screenshot_cache_dir(saved, configured)
        config.SCREENSHOT_DIR = validated
        return validated
    except ValueError as exc:
        fallback = config.default_screenshot_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        config.SCREENSHOT_DIR = fallback
        logger.warning("自定义截图目录不可用（%s）：%s，已回退默认目录 %s", saved, exc, fallback)
        return fallback
