"""API 共用的查询、序列化与统计辅助。"""

from __future__ import annotations

import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import config, db, hardware, settings_service, utils

logger = logging.getLogger(__name__)

CATEGORY_LABELS = {
    "unclassified": "未分类",
    "keep": "保留",
    "trash": "不保留",
}


def chunks(items: Sequence[Any], size: int = 500) -> Iterable[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def get_counts(conn=None) -> dict[str, int]:
    c = conn or db.get_conn()
    row = c.execute(
        """
        SELECT
          COALESCE(SUM(CASE WHEN missing=0 THEN 1 ELSE 0 END), 0) AS total,
          COALESCE(SUM(CASE WHEN missing=0 AND category='unclassified' THEN 1 ELSE 0 END), 0) AS unclassified,
          COALESCE(SUM(CASE WHEN missing=0 AND category='keep' THEN 1 ELSE 0 END), 0) AS keep_count,
          COALESCE(SUM(CASE WHEN missing=0 AND category='trash' THEN 1 ELSE 0 END), 0) AS trash_count,
          COALESCE(SUM(CASE WHEN missing=1 THEN 1 ELSE 0 END), 0) AS missing
        FROM movies
        """
    ).fetchone()
    return {
        "total": int(row["total"]),
        "unclassified": int(row["unclassified"]),
        "keep": int(row["keep_count"]),
        "trash": int(row["trash_count"]),
        "missing": int(row["missing"]),
    }


def get_trash_bytes(conn=None) -> int:
    c = conn or db.get_conn()
    row = c.execute(
        "SELECT COALESCE(SUM(size), 0) AS trash_bytes FROM movies WHERE missing=0 AND category='trash'"
    ).fetchone()
    return int(row["trash_bytes"])


def get_screenshot_status_counts(settings: dict[str, Any] | None = None) -> dict[str, int]:
    """按数据库真实状态统计截图任务。

    修改截图数量/宽度/质量不会重建旧截图，所以已有 ready 缓存始终算完成，
    不会因为当前参数不同而被算进“待生成”。
    """
    conn = db.get_conn()
    result = {"pending": 0, "running": 0, "partial": 0, "ready": 0, "failed": 0}
    rows = conn.execute(
        "SELECT screenshot_status, COUNT(*) AS n FROM movies WHERE missing=0 GROUP BY screenshot_status"
    ).fetchall()
    for row in rows:
        key = row["screenshot_status"]
        if key in result:
            result[key] = int(row["n"])
    return result


def get_cache_stats(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    s = settings or settings_service.load_settings()
    row = db.get_conn().execute(
        "SELECT COUNT(*) AS images, COUNT(DISTINCT movie_id) AS movies, COALESCE(SUM(bytes),0) AS bytes FROM screenshots"
    ).fetchone()
    limit_gb = int(s.get("cache_limit_gb", 20))
    default_dir = config.default_screenshot_dir()
    current_dir = Path(config.SCREENSHOT_DIR).resolve(strict=False)
    return {
        "images": int(row["images"]),
        "movies": int(row["movies"]),
        "bytes": int(row["bytes"]),
        "limit_bytes": limit_gb * 1024 * 1024 * 1024,
        "screenshot_dir": str(current_dir),
        "default_screenshot_dir": str(default_dir),
        "is_custom_dir": utils.realpath(current_dir) != utils.realpath(default_dir),
    }


def ffmpeg_ok() -> bool:
    return bool(shutil.which(config.FFMPEG_BIN)) and bool(shutil.which(config.FFPROBE_BIN))


def media_root_info() -> dict[str, Any]:
    ok, message = utils.media_root_ok()
    return {"root": str(config.MEDIA_ROOT), "ok": ok, "message": message}


def _version(row: dict[str, Any]) -> int:
    raw = row.get("created_at")
    try:
        return int(datetime.fromisoformat(str(raw)).timestamp())
    except (TypeError, ValueError):
        return 0


def screenshot_url(movie_id: int, index: int, row: dict[str, Any] | None = None) -> str:
    version = _version(row) if row else 0
    ext = ".jpg"
    if row and row.get("path"):
        suffix = Path(str(row["path"])).suffix.lower()
        if suffix in {".webp", ".jpg"}:
            ext = suffix
    return f"/api/media/screenshots/{movie_id}/{index}{ext}?v={version}"


def load_screenshots(conn, movie_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    """批量读取截图元数据。返回 {movie_id: [shot...]}，按 index 排序。

    只返回磁盘上仍存在的截图，避免缓存被外部清空后前端加载坏链。
    """
    result: dict[int, list[dict[str, Any]]] = {mid: [] for mid in movie_ids}
    ids = list(dict.fromkeys(int(i) for i in movie_ids if i))
    for part in chunks(ids):
        placeholders = ",".join("?" for _ in part)
        rows = conn.execute(
            f"""
            SELECT movie_id, idx, path, width, height, bytes, created_at
            FROM screenshots WHERE movie_id IN ({placeholders})
            ORDER BY movie_id, idx
            """,
            tuple(part),
        ).fetchall()
        for raw in rows:
            row = dict(raw)
            path = row.get("path") or ""
            try:
                if not path or not os.path.isfile(path):
                    continue
            except OSError:
                continue
            item = {
                "index": int(row["idx"]),
                "url": screenshot_url(int(row["movie_id"]), int(row["idx"]), row),
                "width": int(row["width"] or 0),
                "height": int(row["height"] or 0),
            }
            result.setdefault(int(row["movie_id"]), []).append(item)
    return result


def serialize_movie(
    row,
    settings: dict[str, Any],
    screenshots: list[dict[str, Any]] | None = None,
    include_screenshots: bool = False,
) -> dict[str, Any]:
    data = dict(row)
    shots = screenshots or []
    expected = int(settings.get("screenshot_count", 9))
    generated = len(shots) if shots else int(data.get("screenshot_count") or 0)
    status = data.get("screenshot_status") or "pending"
    if generated == 0 and status in {"partial", "ready"}:
        # 缓存被外部删除等情况：下次打开时会重新排队，先显示待生成。
        status = "pending"
    elif generated >= expected and data.get("screenshot_sig"):
        status = "ready"
    result = {
        "id": int(data["id"]),
        "filename": data.get("filename") or Path(data.get("path") or "").name,
        "path": data.get("path") or "",
        "size": int(data.get("size") or 0),
        "duration": data.get("duration"),
        "category": data.get("category") or "unclassified",
        "missing": bool(data.get("missing")),
        "screenshot_status": status,
        "screenshot_count": generated,
        "screenshot_expected": expected,
        "screenshot_error": data.get("screenshot_error"),
        "thumb_url": shots[0]["url"] if shots else None,
        "created_at": data.get("created_at"),
        "classified_at": data.get("classified_at"),
    }
    if include_screenshots:
        result["screenshots"] = shots
    return result


def fetch_movie(conn, movie_id: int):
    return conn.execute("SELECT * FROM movies WHERE id=?", (movie_id,)).fetchone()


def fetch_movie_detail(conn, movie_id: int, settings: dict[str, Any] | None = None):
    s = settings or settings_service.load_settings()
    row = fetch_movie(conn, movie_id)
    if row is None:
        return None
    shots = load_screenshots(conn, [movie_id]).get(movie_id, [])
    return serialize_movie(row, s, shots, include_screenshots=True)


def serialize_job(row) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": int(data["id"]),
        "status": data["status"],
        "total": int(data.get("total") or 0),
        "processed": int(data.get("processed") or 0),
        "succeeded": int(data.get("succeeded") or 0),
        "failed": int(data.get("failed") or 0),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "error": data.get("error"),
    }


def get_delete_active_job_id() -> int | None:
    row = db.get_conn().execute(
        "SELECT id FROM delete_jobs WHERE status IN ('queued','running') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return int(row["id"]) if row else None


def _screenshot_engine_status(request) -> dict[str, Any]:
    if request is None:
        return {}
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is None:
        return {}
    try:
        status = manager.status()
    except Exception:
        logger.exception("读取截图引擎状态失败")
        return {}
    # Stats 只暴露适合轮询的轻量字段；缓存由 DB 统计，避免每次请求扫盘。
    return {
        "running": bool(status.get("running")),
        "paused": bool(status.get("paused", False)),
        "ffmpeg_ok": bool(status.get("ffmpeg_ok")),
        "webp_supported": bool(status.get("webp_supported", True)),
        "concurrency": int(status.get("concurrency") or 0),
        "max_concurrency": int(status.get("max_concurrency") or hardware.get_max_concurrency()),
        "queued": int(status.get("queued") or 0),
        "running_jobs": int(status.get("running_jobs") or 0),
        "active": int(status.get("active") or 0),
        "last_job_seconds": status.get("last_job_seconds"),
        "last_error": status.get("last_error"),
    }


def build_stats(request=None) -> dict[str, Any]:
    settings = settings_service.load_settings()
    counts = get_counts()
    cache = get_cache_stats(settings)
    cache.pop("screenshot_dir", None)
    scan = {}
    if request is not None:
        manager = getattr(request.app.state, "scan_manager", None)
        if manager is not None:
            try:
                scan = manager.status()
            except Exception:  # 状态接口绝不能因后台异常 500
                logger.exception("读取扫描状态失败")
                scan = {"running": False, "phase": "idle", "error": "扫描状态暂不可用"}
    dirs_count = int(db.get_conn().execute("SELECT COUNT(*) FROM directories").fetchone()[0])
    return {
        "version": config.APP_VERSION,
        "counts": counts,
        "directories_count": dirs_count,
        "screenshots_paused": bool(settings.get("screenshots_paused", False)),
        "trash_bytes": get_trash_bytes(),
        "screenshots": get_screenshot_status_counts(settings),
        "cache": cache,
        "scan": scan,
        "screenshot_engine": _screenshot_engine_status(request),
        "delete": {"active_job_id": get_delete_active_job_id()},
        "media_root": str(config.MEDIA_ROOT),
        "media": media_root_info(),
        "ffmpeg_ok": ffmpeg_ok(),
        "hardware": hardware.get_hardware_profile(),
    }
