from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import shutil
import stat as stat_module
from contextlib import suppress
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from .. import api_helpers, auth, config, db, settings_service, utils
from ..schemas import (
    CategoryRequest,
    FolderCategoryRequest,
    QueueRequest,
    RestoreCategoriesRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api",
    tags=["movies"],
    dependencies=[Depends(auth.require_auth)],
)

_SORT_SQL: dict[str, str] = {
    "ready_first": """
        CASE screenshot_status
          WHEN 'ready' THEN 0
          WHEN 'partial' THEN 1
          WHEN 'running' THEN 2
          WHEN 'failed' THEN 3
          ELSE 4
        END ASC, id ASC
    """,
    "size_desc": "size DESC, id ASC",
    "size_asc": "size ASC, id ASC",
    "duration_desc": "COALESCE(duration, -1) DESC, id ASC",
    "duration_asc": "CASE WHEN duration IS NULL THEN 1 ELSE 0 END ASC, duration ASC, id ASC",
    "folder_asc": "path ASC, id ASC",
    "newest": "mtime DESC, id DESC",
    "id_desc": "id DESC",
}

_VIDEO_MIME_OVERRIDES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv",
    ".ts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".mts": "video/mp2t",
    ".ogv": "video/ogg",
    ".3gp": "video/3gpp",
}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _settings() -> dict:
    return settings_service.load_settings()


def _order_by(sort: str, default: str = "ready_first") -> str:
    return _SORT_SQL.get(sort) or _SORT_SQL[default]


def _append_search_filter(where: list[str], args: list, q: str) -> None:
    term = (q or "").strip()
    if term:
        pattern = f"%{_escape_like(term)}%"
        where.append("(filename LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\')")
        args.extend([pattern, pattern])


def _direct_folder_movies(conn, movie_id: int):
    """返回影片所在目录的“直接子文件”影片行和目录路径。

    文件名相同但在不同目录的影片绝对不会混在一起；子文件夹中的影片也不计入。
    """
    movie = api_helpers.fetch_movie(conn, movie_id)
    if movie is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    folder = os.path.dirname(os.path.normpath(movie["path"]))
    prefix = folder.rstrip("\\/") + os.sep
    like = _escape_like(prefix) + "%"
    rows = conn.execute(
        "SELECT * FROM movies WHERE missing=0 AND path LIKE ? ESCAPE '\\'",
        (like,),
    ).fetchall()
    direct = [
        row
        for row in rows
        if os.path.dirname(os.path.normpath(row["path"])) == folder
    ]
    direct.sort(key=lambda row: (str(row["filename"]).lower(), int(row["id"])))
    return folder, direct


def _folder_payload(conn, movie_id: int, settings: dict | None = None) -> dict:
    folder, rows = _direct_folder_movies(conn, movie_id)
    s = settings or _settings()
    shots = api_helpers.load_screenshots(conn, [int(row["id"]) for row in rows])
    return {
        "folder": folder,
        "items": [
            api_helpers.serialize_movie(
                row,
                s,
                shots.get(int(row["id"]), []),
                include_screenshots=True,
            )
            for row in rows
        ],
        "total": len(rows),
    }


def _needs_screenshot(row) -> bool:
    if row["missing"]:
        return False
    status = row["screenshot_status"]
    if status in {"pending", "partial", "running"}:
        return True
    return False


def _ensure_viewed_screenshots(request: Request, rows, settings: dict) -> None:
    """提升当前/后续影片截图优先级；只排队，不等待。

    已有截图的影片即使生成参数变化也不再重建，因此这里只处理真正缺图的
    pending / partial / running 影片。
    """
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is None or not rows:
        return
    try:
        candidates: list[tuple[int, int]] = []
        for index, row in enumerate(rows[:4]):
            priority = 0 if index == 0 else 1
            if _needs_screenshot(row):
                candidates.append((int(row["id"]), priority))
            else:
                manager.bump_priorities([int(row["id"])], priority)
        if candidates:
            for priority in sorted({p for _, p in candidates}):
                ids = [mid for mid, p in candidates if p == priority]
                manager.enqueue(ids, priority=priority)
                manager.bump_priorities(ids, priority=priority)
        manager.wake()
    except Exception:
        logger.exception("提升截图优先级失败（不影响筛选）")


@router.post("/movies/queue")
async def movie_queue(payload: QueueRequest, request: Request):
    settings = _settings()
    conn = db.get_conn()
    where = ["missing=0", "category=?"]
    args: list = [payload.category]
    if payload.directory_id is not None:
        where.append("directory_id=?")
        args.append(payload.directory_id)
    if payload.screenshot_filter == "ready":
        where.append("screenshot_status='ready'")
    elif payload.screenshot_filter == "incomplete":
        where.append("screenshot_status IN ('pending','running','partial')")
    elif payload.screenshot_filter == "failed":
        where.append("screenshot_status='failed'")
    _append_search_filter(where, args, payload.q)

    exclude_ids = list(dict.fromkeys(int(i) for i in payload.exclude_ids if int(i) > 0))
    use_legacy_after = (
        payload.after_id is not None
        and payload.sort == "ready_first"
        and payload.offset == 0
        and not exclude_ids
    )
    if use_legacy_after:
        where.append("id>?")
        args.append(payload.after_id)
    elif exclude_ids:
        placeholders = ",".join("?" for _ in exclude_ids)
        where.append(f"id NOT IN ({placeholders})")
        args.extend(exclude_ids)

    where_sql = " AND ".join(where)
    order_sql = _order_by(payload.sort, default="ready_first")
    if use_legacy_after:
        sql = f"SELECT * FROM movies WHERE {where_sql} ORDER BY {order_sql} LIMIT ?"
        args.append(payload.limit + 1)
    else:
        sql = f"SELECT * FROM movies WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?"
        args.extend([payload.limit + 1, payload.offset])

    rows = conn.execute(sql, tuple(args)).fetchall()
    has_more = len(rows) > payload.limit
    rows = rows[: payload.limit]
    ids = [int(row["id"]) for row in rows]
    shots = api_helpers.load_screenshots(conn, ids) if ids else {}
    items = [
        api_helpers.serialize_movie(row, settings, shots.get(int(row["id"]), []), include_screenshots=True)
        for row in rows
    ]
    if payload.prioritize and rows:
        _ensure_viewed_screenshots(request, rows, settings)
        try:
            with db.transaction() as tx:
                tx.execute(
                    "UPDATE movies SET last_viewed_at=? WHERE id=?",
                    (utils.now_iso(), int(rows[0]["id"])),
                )
        except Exception:
            logger.exception("记录影片最近访问时间失败")
    next_cursor = int(rows[-1]["id"]) if rows else payload.after_id
    return {
        "items": items,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "counts": api_helpers.get_counts(conn),
        "category": payload.category,
    }


@router.get("/movies")
def list_movies(
    category: str = Query(..., pattern="^(unclassified|keep|trash)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=100),
    q: str = Query("", max_length=200),
    directory_id: int | None = Query(None, ge=1),
    sort: str = Query("id_desc", pattern="^(id_desc|newest|size_desc|size_asc|duration_desc|duration_asc|folder_asc|ready_first)$"),
):
    settings = _settings()
    conn = db.get_conn()
    where = ["missing=0", "category=?"]
    args: list = [category]
    if directory_id is not None:
        where.append("directory_id=?")
        args.append(directory_id)
    _append_search_filter(where, args, q)
    where_sql = " AND ".join(where)
    agg = conn.execute(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total_bytes FROM movies WHERE {where_sql}",
        tuple(args),
    ).fetchone()
    total = int(agg["n"])
    total_bytes = int(agg["total_bytes"])
    offset = (page - 1) * page_size
    order_sql = _order_by(sort, default="id_desc")
    rows = conn.execute(
        f"SELECT * FROM movies WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
        tuple(args) + (page_size, offset),
    ).fetchall()
    ids = [int(row["id"]) for row in rows]
    shots = api_helpers.load_screenshots(conn, ids) if ids else {}
    items = [
        api_helpers.serialize_movie(row, settings, shots.get(int(row["id"]), []))
        for row in rows
    ]
    total_pages = (total + page_size - 1) // page_size if total else 0
    return {
        "items": items,
        "total": total,
        "total_bytes": total_bytes,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "counts": api_helpers.get_counts(conn),
    }


@router.get("/movies/ids")
def movie_ids(
    category: str = Query(..., pattern="^(unclassified|keep|trash)$"),
    q: str = Query("", max_length=200),
    directory_id: int | None = Query(None, ge=1),
    sort: str = Query("id_desc", pattern="^(id_desc|newest|size_desc|size_asc|duration_desc|duration_asc|folder_asc|ready_first)$"),
):
    conn = db.get_conn()
    where = ["missing=0", "category=?"]
    args: list = [category]
    if directory_id is not None:
        where.append("directory_id=?")
        args.append(directory_id)
    _append_search_filter(where, args, q)
    where_sql = " AND ".join(where)
    order_sql = "id ASC" if sort == "id_desc" else _order_by(sort, default="id_desc")
    rows = conn.execute(
        f"SELECT id, size FROM movies WHERE {where_sql} ORDER BY {order_sql}", tuple(args)
    ).fetchall()
    ids = [int(row["id"]) for row in rows]
    total_bytes = sum(int(row["size"] or 0) for row in rows)
    return {"ids": ids, "total": len(ids), "total_bytes": total_bytes}


@router.post("/movies/restore-categories")
async def restore_categories(payload: RestoreCategoriesRequest):
    """批量恢复影片分类，用于前端一键撤回（单部或整文件夹批量操作）。"""
    conn = db.get_conn()
    stamp = utils.now_iso()
    restored = 0
    try:
        with db.transaction() as tx:
            for item in payload.items:
                classified_at = None if item.category == "unclassified" else stamp
                changed = tx.execute(
                    """
                    UPDATE movies
                       SET category=?, classified_at=?, updated_at=?
                     WHERE id=? AND missing=0
                    """,
                    (item.category, classified_at, stamp, int(item.movie_id)),
                ).rowcount
                restored += int(changed or 0)
    except Exception:
        logger.exception("批量恢复分类失败")
        raise HTTPException(status_code=500, detail="撤回分类失败，请重试")
    return {
        "restored": restored,
        "counts": api_helpers.get_counts(conn),
    }


@router.get("/movies/{movie_id}")
def movie_detail(movie_id: int):
    detail = api_helpers.fetch_movie_detail(db.get_conn(), movie_id, _settings())
    if detail is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    return detail


@router.post("/movies/{movie_id}/category")
async def classify_movie(movie_id: int, payload: CategoryRequest):
    conn = db.get_conn()
    row = conn.execute(
        "SELECT id, category, missing FROM movies WHERE id=?", (movie_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    if row["missing"]:
        raise HTTPException(status_code=409, detail="影片文件已缺失，无法分类")
    now = utils.now_iso()
    if row["category"] == payload.category:
        return {
            "movie_id": movie_id,
            "category": payload.category,
            "updated_at": now,
            "counts": api_helpers.get_counts(conn),
            "unchanged": True,
        }
    classified_at = None if payload.category == "unclassified" else now
    try:
        with db.transaction() as tx:
            updated = tx.execute(
                """
                UPDATE movies
                   SET category=?, classified_at=?, updated_at=?
                 WHERE id=? AND missing=0
                """,
                (payload.category, classified_at, now, movie_id),
            ).rowcount
    except Exception:
        logger.exception("保存分类失败 movie_id=%s", movie_id)
        raise HTTPException(status_code=500, detail="分类保存失败，请重试")
    if not updated:
        raise HTTPException(status_code=409, detail="影片状态已变化，请刷新后重试")
    return {
        "movie_id": movie_id,
        "category": payload.category,
        "updated_at": now,
        "counts": api_helpers.get_counts(conn),
    }


def _ensure_screenshot_job(
    request: Request,
    row,
    status: str,
    generated: int,
    expected: int,
) -> None:
    if row["missing"] or status == "failed":
        return
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is None:
        return
    try:
        active = db.get_conn().execute(
            "SELECT 1 FROM screenshot_jobs WHERE movie_id=?", (int(row["id"]),)
        ).fetchone()
        incomplete = generated < expected
        if active:
            manager.bump_priorities([int(row["id"])], 2)
        elif incomplete and status in {"pending", "partial", "running"}:
            manager.enqueue([int(row["id"])], priority=2)
            manager.wake()
    except Exception:
        logger.exception("确保截图任务失败（不影响浏览）")


@router.get("/movies/{movie_id}/folder")
def movie_folder(movie_id: int):
    """当前影片所在文件夹的直接包含影片（不含子文件夹），用于整文件夹批量筛选。"""
    return _folder_payload(db.get_conn(), movie_id, _settings())


@router.post("/movies/{movie_id}/folder-category")
async def classify_folder(
    movie_id: int,
    payload: FolderCategoryRequest,
    confirm: str | None = Header(default=None, alias="X-Confirm-Folder"),
):
    """整文件夹批量分类（只操作当前目录直接包含的影片，不递归子目录）。"""
    if (confirm or "").strip().lower() != "true":
        raise HTTPException(status_code=400, detail="整文件夹操作需要二次确认")
    conn = db.get_conn()
    folder, rows = _direct_folder_movies(conn, movie_id)
    if not rows:
        raise HTTPException(status_code=404, detail="当前文件夹没有可用影片")
    folder_ids = {int(row["id"]) for row in rows}
    keep_ids = {int(value) for value in payload.keep_ids if int(value) in folder_ids}
    previous = [
        {"movie_id": int(row["id"]), "category": str(row["category"])}
        for row in rows
    ]
    stamp = utils.now_iso()
    updated = 0
    kept = 0
    try:
        with db.transaction() as tx:
            for row in rows:
                target = "keep" if int(row["id"]) in keep_ids else payload.category
                classified_at = stamp
                tx.execute(
                    """
                    UPDATE movies
                       SET category=?, classified_at=?, updated_at=?
                     WHERE id=? AND missing=0
                    """,
                    (target, classified_at, stamp, int(row["id"])),
                )
                updated += 1
                if target == "keep":
                    kept += 1
    except Exception:
        logger.exception("整文件夹分类失败 folder=%s", folder)
        raise HTTPException(status_code=500, detail="整文件夹分类保存失败")
    return {
        "folder": folder,
        "affected": updated,
        "kept": kept,
        "category": payload.category,
        "previous": previous,
        "counts": api_helpers.get_counts(conn),
    }


@router.get("/movies/{movie_id}/screenshots")
def movie_screenshots(movie_id: int, request: Request):
    settings = _settings()
    conn = db.get_conn()
    row = api_helpers.fetch_movie(conn, movie_id)
    if row is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    shots = api_helpers.load_screenshots(conn, [movie_id]).get(movie_id, [])
    generated = len(shots)
    expected = int(settings["screenshot_count"])
    status = row["screenshot_status"]
    if generated == 0 and status in {"ready", "partial"}:
        status = "pending"
    elif generated >= expected and status != "failed":
        status = "ready"
    _ensure_screenshot_job(request, row, status, generated, expected)
    return {
        "movie_id": movie_id,
        "filename": row["filename"],
        "status": status,
        "error": row["screenshot_error"],
        "expected": expected,
        "generated": generated,
        "duration": row["duration"],
        "screenshots": shots,
    }


@router.post("/movies/{movie_id}/screenshots/retry")
async def retry_screenshots(movie_id: int, request: Request):
    if api_helpers.fetch_movie(db.get_conn(), movie_id) is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="截图服务尚未就绪")
    try:
        queued = manager.retry(movie_id)
        manager.wake()
    except Exception:
        logger.exception("重试截图失败 movie_id=%s", movie_id)
        raise HTTPException(status_code=500, detail="截图重试排队失败")
    return {"queued": bool(queued)}


@router.post("/movies/{movie_id}/screenshots/regenerate")
async def regenerate_screenshots(movie_id: int, request: Request):
    if api_helpers.fetch_movie(db.get_conn(), movie_id) is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="截图服务尚未就绪")
    try:
        result = manager.clear_movie(movie_id, queue_again=True)
        manager.wake()
    except Exception:
        logger.exception("重建截图失败 movie_id=%s", movie_id)
        raise HTTPException(status_code=500, detail="重建截图失败")
    return {"queued": True, "deleted_images": (result or {}).get("deleted_images", 0)}


@router.get("/media/screenshots/{movie_id}/{index}.{ext}")
def serve_screenshot(movie_id: int, index: int, ext: str):
    if ext.lower() not in {"jpg", "webp"} or index < 0 or index > 999:
        raise HTTPException(status_code=404, detail="截图不存在")
    conn = db.get_conn()
    row = conn.execute(
        "SELECT path FROM screenshots WHERE movie_id=? AND idx=?", (movie_id, index)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="截图不存在")
    path = Path(row["path"])
    try:
        resolved = path.resolve(strict=True)
        if not utils.is_within(resolved, config.SCREENSHOT_DIR):
            raise HTTPException(status_code=404, detail="截图路径非法")
        stat = resolved.stat()
        if not resolved.is_file() or stat.st_size < 1:
            raise HTTPException(status_code=404, detail="截图文件不存在")
    except (OSError, RuntimeError):
        raise HTTPException(status_code=404, detail="截图文件不存在")
    media_type = "image/webp" if resolved.suffix.lower() == ".webp" else "image/jpeg"
    response = FileResponse(
        str(resolved),
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=86400",
            "ETag": f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
    return response


def _resolve_authorized_video(conn, movie_id: int) -> Path:
    row = api_helpers.fetch_movie(conn, movie_id)
    if row is None:
        raise HTTPException(status_code=404, detail="影片不存在")
    if row["missing"]:
        raise HTTPException(status_code=404, detail="影片文件已缺失")
    raw_path = str(row["path"] or "")
    if not raw_path or "\x00" in raw_path:
        raise HTTPException(status_code=404, detail="影片路径非法")
    p = Path(raw_path)
    if not p.is_absolute():
        raise HTTPException(status_code=403, detail="影片路径非法")
    try:
        if p.is_symlink() or os.path.islink(raw_path):
            raise HTTPException(status_code=403, detail="拒绝访问符号链接文件")
        st = p.lstat()
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="源影片文件不存在")
    except OSError as exc:
        raise HTTPException(status_code=403, detail=f"无法读取源文件：{utils.human_error(exc)}")
    if not stat_module.S_ISREG(st.st_mode):
        raise HTTPException(status_code=403, detail="目标不是常规文件")
    try:
        resolved = Path(utils.realpath(p))
    except OSError:
        raise HTTPException(status_code=404, detail="源影片文件不存在")
    if not utils.is_allowed_media_path(resolved):
        raise HTTPException(status_code=403, detail="影片超出授权媒体目录范围")
    configured = [
        str(r["path"]) for r in conn.execute("SELECT path FROM directories").fetchall()
    ]
    allowed = False
    for raw_dir in configured:
        try:
            d = Path(raw_dir)
            if not d.is_absolute():
                continue
            if utils.is_within_or_equal(resolved, utils.realpath(d)):
                allowed = True
                break
        except (OSError, ValueError):
            continue
    if not allowed:
        raise HTTPException(status_code=403, detail="影片不在已配置的媒体目录内")
    return resolved


@router.get("/media/video/{movie_id}")
async def serve_video(
    movie_id: int,
    transcode: bool = Query(default=False),
    start: float = Query(default=0.0, ge=0.0, le=86400.0),
):
    """流式预览原片（默认直接走 Range 直出；不兼容格式可传 transcode=true 转码流放）。"""
    resolved = _resolve_authorized_video(db.get_conn(), movie_id)
    if not transcode:
        ext = resolved.suffix.lower()
        mime = _VIDEO_MIME_OVERRIDES.get(ext) or mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
        return FileResponse(
            str(resolved),
            media_type=mime,
            headers={
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    ffmpeg_bin = shutil.which(config.FFMPEG_BIN) or config.FFMPEG_BIN
    if not shutil.which(ffmpeg_bin) and not Path(ffmpeg_bin).is_file():
        raise HTTPException(status_code=503, detail="FFmpeg 不可用，无法进行兼容转码预览")

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(resolved),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "26",
        "-vf",
        "scale='min(1280,iw)':-2,format=yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **utils.subprocess_kwargs(),
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"启动转码预览失败：{utils.human_error(exc)}")

    async def stream_chunks():
        try:
            assert process.stdout is not None
            while True:
                chunk = await process.stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError, OSError):
                    process.kill()
            with suppress(Exception):
                await asyncio.wait_for(process.wait(), timeout=5.0)

    return StreamingResponse(
        stream_chunks(),
        media_type="video/mp4",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
