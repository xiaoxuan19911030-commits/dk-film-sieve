from __future__ import annotations

import ctypes
import logging
import os
import string
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .. import auth, config, db, utils
from ..schemas import DirectoryBatchCreate, DirectoryCreate, DirectoryUpdate

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/directories",
    tags=["directories"],
    dependencies=[Depends(auth.require_auth)],
)


def _access(path: Path) -> bool:
    return os.access(path, os.R_OK | os.X_OK)


def _is_writable(path: Path) -> bool:
    if not os.access(path, os.W_OK):
        return False
    statvfs = getattr(os, "statvfs", None)
    rdonly_flag = getattr(os, "ST_RDONLY", None)
    if statvfs is not None and rdonly_flag is not None:
        try:
            if statvfs(path).f_flag & rdonly_flag:
                return False
        except OSError:
            return False
    return True


def _permission_hint(exists: bool, readable: bool, writable: bool) -> str | None:
    if not exists:
        return "目录不存在或未挂载到容器，请检查 Docker 卷映射"
    if not readable:
        return "目录不可读，请检查宿主机文件夹权限（ACL）或调整容器 PUID/PGID"
    if not writable:
        return "只读挂载（:ro 或无写权限）：可正常扫描与筛选，但无法执行物理删除源文件"
    return None


def _normalize_exclude_paths(raw: list[str] | None) -> list[str]:
    if raw is None:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").replace("\x00", "").replace("\\", "/").strip().strip("/")
        if not text:
            continue
        parts = [part for part in text.split("/") if part]
        if not parts or any(part in {".", ".."} for part in parts):
            raise ValueError("排除子目录路径不合法")
        normalized = "/".join(parts)[:300]
        key = normalized.lower() if os.name == "nt" else normalized
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
        if len(result) >= 200:
            break
    return result


def _parse_exclude_paths(raw: object) -> list[str]:
    loaded = db.json_load(raw if isinstance(raw, str) else None, [])
    if not isinstance(loaded, list):
        return []
    try:
        return _normalize_exclude_paths([str(item) for item in loaded])
    except ValueError:
        return []


def _serialize_directory(row, file_counts: dict[int, int], media_root: str) -> dict:
    data = dict(row)
    path = data["path"]
    exists = False
    readable = False
    writable = False
    try:
        p = Path(path)
        exists = p.is_dir()
        readable = exists and _access(p)
        writable = readable and _is_writable(p)
    except (OSError, ValueError):
        pass
    return {
        "id": int(data["id"]),
        "name": data["name"],
        "path": path,
        "exists": exists,
        "readable": readable,
        "writable": writable,
        "permission_hint": _permission_hint(exists, readable, writable),
        "exclude_paths": _parse_exclude_paths(data.get("exclude_paths")),
        "file_count": int(file_counts.get(int(data["id"]), 0)),
        "created_at": data["created_at"],
        "media_root": media_root,
    }


def _assert_not_scanning(request: Request) -> None:
    manager = getattr(request.app.state, "scan_manager", None)
    try:
        if manager and manager.status().get("running"):
            raise HTTPException(status_code=409, detail="扫描正在进行中，请等待完成后再修改目录")
    except HTTPException:
        raise
    except Exception:
        logger.exception("读取扫描状态失败")


def _overlap_error(new_path: str, exclude_id: int | None = None) -> str | None:
    for row in db.get_conn().execute("SELECT id, name, path FROM directories").fetchall():
        if exclude_id is not None and int(row["id"]) == exclude_id:
            continue
        try:
            if utils.paths_overlap(new_path, row["path"]):
                return f"与已添加目录「{row['name']}」重复或相互包含"
        except (OSError, ValueError):
            continue
    return None


def _is_junction(path: str) -> bool:
    checker = getattr(os.path, "isjunction", None)
    if checker is None:
        return False
    try:
        return bool(checker(path))
    except OSError:
        return False


def _skip_browse_name(name: str) -> bool:
    lowered = name.strip().lower()
    if not lowered or lowered.startswith("."):
        return True
    return lowered in config.SKIP_DIR_NAMES


def _has_child_dirs(folder: Path) -> bool:
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_symlink() or _is_junction(entry.path):
                        continue
                    if entry.is_dir(follow_symlinks=False) and not _skip_browse_name(entry.name):
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _existing_directories_norm() -> list[tuple[str, str]]:
    rows = db.get_conn().execute("SELECT id, name, path FROM directories").fetchall()
    result: list[tuple[str, str]] = []
    for row in rows:
        try:
            result.append((str(row["name"]), utils.realpath(row["path"])))
        except (OSError, ValueError):
            continue
    return result


def _overlap_status(target_real: str, existing_norm: list[tuple[str, str]]) -> tuple[bool, str | None]:
    target_key = os.path.normcase(target_real) if os.name == "nt" else target_real
    already_added = False
    overlap_with: str | None = None
    for existing_name, existing_real in existing_norm:
        existing_key = os.path.normcase(existing_real) if os.name == "nt" else existing_real
        if target_key == existing_key:
            return True, existing_name
        if utils.paths_overlap(target_real, existing_real):
            overlap_with = existing_name
    return already_added, overlap_with


def _list_desktop_drives(existing_norm: list[tuple[str, str]]) -> list[dict]:
    roots: list[tuple[str, Path]] = []
    if os.name == "nt":
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is not None:
            k32 = kernel32.kernel32
            prev_mode = k32.SetErrorMode(0x0001)
            try:
                mask = k32.GetLogicalDrives()
                for idx, letter in enumerate(string.ascii_uppercase):
                    if not (mask & (1 << idx)):
                        continue
                    drive_str = f"{letter}:\\"
                    drive_type = k32.GetDriveTypeW(drive_str)
                    if drive_type in (0, 1, 5):  # unknown / invalid / CD-ROM
                        continue
                    p = Path(drive_str)
                    try:
                        if p.exists() and _access(p):
                            roots.append((f"本地磁盘 ({letter}:)", p))
                    except OSError:
                        continue
            finally:
                k32.SetErrorMode(prev_mode)
    else:
        roots.append(("根目录 /", Path("/")))

    items: list[dict] = []
    for label, drive_path in roots:
        try:
            drive_real = utils.realpath(drive_path)
            already_added, overlap_with = _overlap_status(drive_real, existing_norm)
            writable = utils.is_allowed_media_path(drive_path.resolve(strict=False)) and _is_writable(drive_path)
            items.append(
                {
                    "name": label,
                    "path": str(drive_path),
                    "readable": True,
                    "writable": writable,
                    "already_added": already_added,
                    "overlap_with": overlap_with,
                    "has_children": True,
                }
            )
        except OSError:
            continue
    return items


@router.get("/browse")
def browse_directories(path: str | None = Query(default=None)):
    """浏览媒体目录树：NAS/Docker 模式限 MEDIA_ROOT 内，桌面模式支持浏览本机磁盘与任意文件夹。"""
    target_raw = (path or "").strip()
    existing_norm = _existing_directories_norm()

    if config.DESKTOP_MODE:
        if not target_raw:
            return {
                "media_root": "此电脑",
                "current_path": "",
                "parent_path": None,
                "readable": True,
                "writable": False,
                "permission_hint": None,
                "direct_video_count": 0,
                "current_already_added": True,
                "current_overlap_with": None,
                "breadcrumbs": [{"name": "此电脑", "path": ""}],
                "items": _list_desktop_drives(existing_norm),
            }
        candidate = Path(target_raw)
        if not candidate.is_absolute():
            raise HTTPException(status_code=400, detail="目录路径必须是绝对路径")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            raise HTTPException(status_code=400, detail="目录不存在或无法访问")
        if utils.is_within_or_equal(resolved, config.DATA_DIR):
            raise HTTPException(status_code=400, detail="不能浏览应用数据目录")
        media_root = Path(resolved.anchor) if resolved.anchor else resolved
    else:
        media_root = config.MEDIA_ROOT.resolve(strict=False)
        if not target_raw:
            resolved = media_root
        else:
            candidate = Path(target_raw)
            if not candidate.is_absolute():
                raise HTTPException(status_code=400, detail="目录路径必须是绝对路径")
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                raise HTTPException(status_code=400, detail="目录不存在或无法访问")
        if not utils.is_within_or_equal(resolved, media_root):
            raise HTTPException(status_code=400, detail=f"只能浏览媒体根目录 {media_root} 内的目录")

    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(status_code=400, detail="目标不是有效目录")
    if not _access(resolved):
        raise HTTPException(status_code=403, detail="目录不可读，请检查文件夹权限")

    items: list[dict] = []
    direct_video_count = 0
    video_exts = config.VIDEO_EXTENSIONS
    try:
        with os.scandir(resolved) as scanner:
            children = list(scanner)
    except OSError as exc:
        raise HTTPException(status_code=403, detail=f"无法读取目录内容：{utils.human_error(exc)}")

    for entry in children:
        try:
            if entry.is_symlink() or _is_junction(entry.path):
                continue
            if entry.is_file(follow_symlinks=False):
                if not entry.name.startswith(".") and Path(entry.name).suffix.lower() in video_exts:
                    direct_video_count += 1
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if _skip_browse_name(entry.name):
                continue
            child_path = Path(entry.path).resolve(strict=False)
            if not utils.is_allowed_media_path(child_path):
                continue
            child_real = utils.realpath(child_path)
            already_added, overlap_with = _overlap_status(child_real, existing_norm)
            readable = _access(child_path)
            writable = readable and _is_writable(child_path)
            items.append(
                {
                    "name": entry.name,
                    "path": str(child_path),
                    "readable": readable,
                    "writable": writable,
                    "already_added": already_added,
                    "overlap_with": overlap_with,
                    "has_children": _has_child_dirs(child_path) if readable else False,
                }
            )
        except OSError:
            continue

    items.sort(key=lambda item: item["name"].lower())

    cur_real = utils.realpath(resolved)
    current_already_added, current_overlap_with = _overlap_status(cur_real, existing_norm)
    if config.DESKTOP_MODE and not utils.is_allowed_media_path(resolved):
        current_already_added = True

    if config.DESKTOP_MODE:
        anchor_path = Path(resolved.anchor) if resolved.anchor else resolved
        anchor_label = resolved.drive.rstrip("\\") if resolved.drive else (str(anchor_path) or "/")
        breadcrumbs: list[dict[str, str]] = [
            {"name": "此电脑", "path": ""},
            {"name": anchor_label, "path": str(anchor_path)},
        ]
        if resolved != anchor_path:
            try:
                rel = resolved.relative_to(anchor_path)
                acc = anchor_path
                for part in rel.parts:
                    acc = acc / part
                    breadcrumbs.append({"name": part, "path": str(acc)})
            except ValueError:
                pass
        parent_path = "" if resolved == anchor_path else str(resolved.parent)
        media_root_label = "此电脑"
    else:
        breadcrumbs = [{"name": media_root.name or str(media_root), "path": str(media_root)}]
        if resolved != media_root:
            try:
                rel = resolved.relative_to(media_root)
                acc = media_root
                for part in rel.parts:
                    acc = acc / part
                    breadcrumbs.append({"name": part, "path": str(acc)})
            except ValueError:
                pass
        parent_path = (
            str(resolved.parent)
            if resolved != media_root and utils.is_within_or_equal(resolved.parent, media_root)
            else None
        )
        media_root_label = str(media_root)

    cur_readable = _access(resolved)
    cur_writable = cur_readable and _is_writable(resolved)
    return {
        "media_root": media_root_label,
        "current_path": str(resolved),
        "parent_path": parent_path,
        "readable": cur_readable,
        "writable": cur_writable,
        "permission_hint": _permission_hint(True, cur_readable, cur_writable),
        "direct_video_count": direct_video_count,
        "current_already_added": current_already_added,
        "current_overlap_with": current_overlap_with,
        "breadcrumbs": breadcrumbs,
        "items": items,
    }


@router.get("")
def list_directories():
    conn = db.get_conn()
    counts = {
        int(row["directory_id"]): int(row["n"])
        for row in conn.execute(
            "SELECT directory_id, COUNT(*) AS n FROM movies WHERE missing=0 AND directory_id IS NOT NULL GROUP BY directory_id"
        ).fetchall()
    }
    rows = conn.execute("SELECT * FROM directories ORDER BY id ASC").fetchall()
    return {
        "items": [_serialize_directory(row, counts, str(config.MEDIA_ROOT)) for row in rows],
        "media_root": str(config.MEDIA_ROOT),
    }


@router.post("", status_code=201)
def add_directory(payload: DirectoryCreate, request: Request):
    _assert_not_scanning(request)
    try:
        path = utils.normalize_media_dir(payload.path)
        exclude_paths = _normalize_exclude_paths(payload.exclude_paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    path_str = str(path)
    name = (payload.name or path.name or path_str).strip()[:100]
    if not name:
        name = path_str
    duplicate = db.get_conn().execute(
        "SELECT id FROM directories WHERE path=?", (path_str,)
    ).fetchone()
    if duplicate:
        raise HTTPException(status_code=409, detail="该目录已添加，不能重复添加")
    overlap = _overlap_error(path_str)
    if overlap:
        raise HTTPException(status_code=409, detail=overlap)
    stamp = utils.now_iso()
    try:
        with db.transaction() as tx:
            cursor = tx.execute(
                "INSERT INTO directories(name, path, exclude_paths, created_at, updated_at) VALUES(?,?,?,?,?)",
                (name, path_str, db.json_dump(exclude_paths), stamp, stamp),
            )
            directory_id = int(cursor.lastrowid)
    except Exception as exc:
        logger.exception("添加影片目录失败 %s", path_str)
        raise HTTPException(status_code=400, detail=f"添加目录失败：{utils.human_error(exc)}")
    row = db.get_conn().execute("SELECT * FROM directories WHERE id=?", (directory_id,)).fetchone()
    return _serialize_directory(row, {}, str(config.MEDIA_ROOT))


@router.post("/batch")
async def add_directories_batch(payload: DirectoryBatchCreate, request: Request):
    """一次勾选多个媒体目录批量授权添加，并按需触发增量扫描。"""
    _assert_not_scanning(request)
    conn = db.get_conn()
    existing_rows = [
        (str(row["name"]), str(row["path"]))
        for row in conn.execute("SELECT id, name, path FROM directories ORDER BY id").fetchall()
    ]
    accepted: list[tuple[str, str, list[str]]] = []
    skipped: list[dict[str, str]] = []

    for item in payload.items:
        raw_path = str(item.path or "").strip()
        try:
            normalized = utils.normalize_media_dir(raw_path)
            exclude_paths = _normalize_exclude_paths(item.exclude_paths)
        except ValueError as exc:
            skipped.append({"path": raw_path, "reason": str(exc)})
            continue

        path_str = str(normalized)
        name = (item.name or normalized.name or path_str).strip()[:100] or path_str

        conflict_reason: str | None = None
        for existing_name, existing_path in existing_rows:
            try:
                if utils.paths_overlap(path_str, existing_path):
                    conflict_reason = f"与已添加目录「{existing_name}」重复或相互包含"
                    break
            except (OSError, ValueError):
                continue
        if conflict_reason is None:
            for acc_name, acc_path, _ in accepted:
                try:
                    if utils.paths_overlap(path_str, acc_path):
                        conflict_reason = f"与同批选中的目录「{acc_name}」重复或相互包含"
                        break
                except (OSError, ValueError):
                    continue
        if conflict_reason is not None:
            skipped.append({"path": path_str, "reason": conflict_reason})
            continue
        accepted.append((name, path_str, exclude_paths))

    created_ids: list[int] = []
    if accepted:
        stamp = utils.now_iso()
        try:
            with db.transaction() as tx:
                for name, path_str, exclude_paths in accepted:
                    cursor = tx.execute(
                        "INSERT INTO directories(name, path, exclude_paths, created_at, updated_at) VALUES(?,?,?,?,?)",
                        (name, path_str, db.json_dump(exclude_paths), stamp, stamp),
                    )
                    created_ids.append(int(cursor.lastrowid))
        except Exception as exc:
            logger.exception("批量添加媒体目录失败")
            raise HTTPException(status_code=400, detail=f"批量添加目录失败：{utils.human_error(exc)}")

    created_items: list[dict] = []
    if created_ids:
        placeholders = ",".join("?" for _ in created_ids)
        rows = conn.execute(
            f"SELECT * FROM directories WHERE id IN ({placeholders}) ORDER BY id ASC",
            tuple(created_ids),
        ).fetchall()
        media_root_str = str(config.MEDIA_ROOT)
        created_items = [_serialize_directory(row, {}, media_root_str) for row in rows]

    scan_started = False
    if payload.auto_scan and created_items:
        manager = getattr(request.app.state, "scan_manager", None)
        if manager is not None:
            try:
                await manager.start_scan("incremental")
                scan_started = True
            except Exception:
                logger.exception("批量添加目录后自动启动扫描失败")

    return {
        "created": created_items,
        "skipped": skipped,
        "scan_started": scan_started,
    }


@router.patch("/{directory_id}")
def update_directory(directory_id: int, payload: DirectoryUpdate, request: Request):
    _assert_not_scanning(request)
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM directories WHERE id=?", (directory_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="目录不存在")
    new_name = (payload.name.strip() if payload.name is not None else row["name"])[:100]
    if not new_name:
        raise HTTPException(status_code=400, detail="目录名称不能为空")
    new_path = row["path"]
    path_changed = False
    if payload.path is not None:
        try:
            normalized = utils.normalize_media_dir(payload.path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if str(normalized) != row["path"]:
            overlap = _overlap_error(str(normalized), exclude_id=directory_id)
            if overlap:
                raise HTTPException(status_code=409, detail=overlap)
            new_path = str(normalized)
            path_changed = True
    if payload.exclude_paths is not None:
        try:
            exclude_paths = _normalize_exclude_paths(payload.exclude_paths)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    else:
        exclude_paths = _parse_exclude_paths(dict(row).get("exclude_paths"))
    stamp = utils.now_iso()
    try:
        with db.transaction() as tx:
            old_movie_ids = []
            if path_changed:
                old_movie_ids = [
                    int(r["id"])
                    for r in tx.execute(
                        "SELECT id FROM movies WHERE directory_id=?", (directory_id,)
                    ).fetchall()
                ]
            tx.execute(
                "UPDATE directories SET name=?, path=?, exclude_paths=?, updated_at=? WHERE id=?",
                (new_name, new_path, db.json_dump(exclude_paths), stamp, directory_id),
            )
            if path_changed:
                # 路径配置变化后，旧路径下的记录隐藏但保留分类；不移动、不删除源文件。
                tx.execute(
                    "UPDATE movies SET missing=1, directory_id=NULL, updated_at=? WHERE directory_id=?",
                    (stamp, directory_id),
                )
                for start in range(0, len(old_movie_ids), 500):
                    part = old_movie_ids[start : start + 500]
                    placeholders = ",".join("?" for _ in part)
                    tx.execute(
                        f"DELETE FROM screenshot_jobs WHERE movie_id IN ({placeholders})",
                        tuple(part),
                    )
    except Exception as exc:
        logger.exception("修改影片目录失败 id=%s", directory_id)
        raise HTTPException(status_code=400, detail=f"修改目录失败：{utils.human_error(exc)}")
    updated = conn.execute("SELECT * FROM directories WHERE id=?", (directory_id,)).fetchone()
    counts = {
        int(directory_id): int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM movies WHERE missing=0 AND directory_id=?",
                (directory_id,),
            ).fetchone()["n"]
        )
    }
    return _serialize_directory(updated, counts, str(config.MEDIA_ROOT))


@router.delete("/{directory_id}")
def remove_directory(directory_id: int, request: Request):
    _assert_not_scanning(request)
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM directories WHERE id=?", (directory_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="目录不存在")
    stamp = utils.now_iso()
    with db.transaction() as tx:
        active = tx.execute(
            "SELECT COUNT(*) AS n FROM movies WHERE directory_id=? AND missing=0",
            (directory_id,),
        ).fetchone()["n"]
        ids = [
            int(r["id"])
            for r in tx.execute("SELECT id FROM movies WHERE directory_id=?", (directory_id,)).fetchall()
        ]
        tx.execute(
            "UPDATE movies SET missing=1, directory_id=NULL, updated_at=? WHERE directory_id=?",
            (stamp, directory_id),
        )
        if ids:
            # 参数分块，避免 SQLite 变量上限。
            for start in range(0, len(ids), 500):
                part = ids[start : start + 500]
                placeholders = ",".join("?" for _ in part)
                tx.execute(
                    f"DELETE FROM screenshot_jobs WHERE movie_id IN ({placeholders})", tuple(part)
                )
        tx.execute("DELETE FROM directories WHERE id=?", (directory_id,))
    return {
        "ok": True,
        "removed_movies": int(active),
        "message": "目录配置已移除；源影片与分类记录保留，源文件不会被删除。",
    }
