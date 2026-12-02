"""截图缓存清理与容量控制。所有删除都限制在 DATA_DIR/screenshots 内。"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from . import config, db, settings_service, utils

logger = logging.getLogger(__name__)


def _safe_screenshot_path(path_str: str) -> Path | None:
    try:
        path = Path(path_str)
        resolved = path.resolve(strict=False)
        if not utils.is_within(resolved, config.SCREENSHOT_DIR):
            return None
        return resolved
    except (OSError, ValueError):
        return None


def delete_movie_cache_files(movie_id: int) -> int:
    """删除某影片截图目录内的常规文件并移除空目录。只处理数字 movie_id 目录。"""
    root = (config.SCREENSHOT_DIR / str(int(movie_id))).resolve()
    if not utils.is_within(root, config.SCREENSHOT_DIR):
        return 0
    if not root.exists() or not root.is_dir():
        return 0
    deleted = 0
    try:
        for entry in os.scandir(root):
            try:
                if entry.is_symlink():
                    continue
                if entry.is_file(follow_symlinks=False):
                    Path(entry.path).unlink()
                    deleted += 1
            except OSError:
                logger.exception("删除截图缓存文件失败 %s", entry.path)
        try:
            root.rmdir()
        except OSError:
            pass
    except OSError:
        logger.exception("读取截图缓存目录失败 %s", root)
    return deleted


def clear_all() -> dict:
    """清空全部截图缓存、重置截图状态并清除排队任务。源影片与分类永不触碰。"""
    conn = db.get_conn()
    rows = conn.execute("SELECT movie_id, path FROM screenshots").fetchall()
    deleted_files = 0
    for row in rows:
        path = _safe_screenshot_path(row["path"])
        if path is not None:
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    deleted_files += 1
            except OSError:
                logger.exception("清理截图文件失败 %s", path)
    timestamp = utils.now_iso()
    with db.transaction() as tx:
        movie_ids = [int(r["movie_id"]) for r in rows]
        tx.execute("DELETE FROM screenshots")
        tx.execute("DELETE FROM screenshot_jobs")
        tx.execute(
            """
            UPDATE movies
               SET screenshot_status='pending', screenshot_count=0,
                   screenshot_sig=NULL, screenshot_error=NULL, updated_at=?
            """,
            (timestamp,),
        )
    # 每个影片目录单独删除，避免 rmtree 越界。
    if movie_ids:
        for movie_id in dict.fromkeys(movie_ids):
            delete_movie_cache_files(movie_id)
    # 清理可能遗留的无主目录（只处理纯数字目录名）。
    try:
        for entry in os.scandir(config.SCREENSHOT_DIR):
            if entry.is_dir(follow_symlinks=False) and entry.name.isdigit():
                try:
                    for f in os.scandir(entry.path):
                        if f.is_file(follow_symlinks=False) and not f.is_symlink():
                            Path(f.path).unlink()
                    os.rmdir(entry.path)
                except OSError:
                    pass
    except OSError:
        pass
    return {"deleted_images": deleted_files, "deleted_movies": len(set(movie_ids))}


def clear_movie(movie_id: int) -> dict:
    conn = db.get_conn()
    row = conn.execute("SELECT COUNT(*) AS n FROM screenshots WHERE movie_id=?", (movie_id,)).fetchone()
    count = int(row["n"])
    deleted = delete_movie_cache_files(movie_id)
    with db.transaction() as tx:
        tx.execute("DELETE FROM screenshots WHERE movie_id=?", (movie_id,))
        tx.execute("DELETE FROM screenshot_jobs WHERE movie_id=?", (movie_id,))
        tx.execute(
            """
            UPDATE movies SET screenshot_status='pending', screenshot_count=0,
                screenshot_sig=NULL, screenshot_error=NULL, updated_at=?
            WHERE id=?
            """,
            (utils.now_iso(), movie_id),
        )
    return {"deleted_images": max(count, deleted), "deleted_movies": 1}


def cleanup_to_limit() -> dict:
    settings = settings_service.load_settings()
    limit_bytes = int(settings["cache_limit_gb"]) * 1024 * 1024 * 1024
    if limit_bytes <= 0:
        return {"deleted_images": 0, "deleted_movies": 0, "freed_bytes": 0, "skipped": True}
    conn = db.get_conn()
    total = int(conn.execute("SELECT COALESCE(SUM(bytes),0) AS b FROM screenshots").fetchone()["b"])
    if total <= limit_bytes:
        return {"deleted_images": 0, "deleted_movies": 0, "freed_bytes": 0}
    target = int(limit_bytes * 0.9)
    movies = conn.execute(
        """
        SELECT s.movie_id,
               SUM(s.bytes) AS bytes,
               COALESCE(m.last_viewed_at, '') AS last_viewed
          FROM screenshots s
          JOIN movies m ON m.id = s.movie_id
         GROUP BY s.movie_id
         ORDER BY last_viewed ASC, s.movie_id ASC
        """
    ).fetchall()
    freed = 0
    deleted_images = 0
    deleted_movies = 0
    selected: list[int] = []
    for row in movies:
        if total - freed <= target:
            break
        movie_id = int(row["movie_id"])
        paths = conn.execute(
            "SELECT path, bytes FROM screenshots WHERE movie_id=?", (movie_id,)
        ).fetchall()
        image_count = 0
        for item in paths:
            path = _safe_screenshot_path(item["path"])
            if path is None:
                continue
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    freed += int(item["bytes"] or 0)
                    image_count += 1
            except OSError:
                logger.exception("容量清理删除截图失败 %s", path)
        with db.transaction() as tx:
            tx.execute("DELETE FROM screenshots WHERE movie_id=?", (movie_id,))
            tx.execute("DELETE FROM screenshot_jobs WHERE movie_id=? AND status='queued'", (movie_id,))
            tx.execute(
                """
                UPDATE movies SET screenshot_status='pending', screenshot_count=0,
                    screenshot_sig=NULL, screenshot_error=NULL, updated_at=?
                WHERE id=?
                """,
                (utils.now_iso(), movie_id),
            )
        delete_movie_cache_files(movie_id)
        selected.append(movie_id)
        deleted_movies += 1
        deleted_images += image_count
    return {
        "deleted_images": deleted_images,
        "deleted_movies": deleted_movies,
        "freed_bytes": freed,
    }


def _move_file_replace_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        tmp = dst.with_name(f"{dst.name}.tmp.{os.getpid()}")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            src.unlink(missing_ok=True)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


def migrate_screenshot_dir(old_dir: Path, new_dir: Path, migrate: bool = True) -> dict:
    """切换截图保存目录，并按需迁移已有截图文件与数据库路径。"""
    old_resolved = Path(old_dir).resolve(strict=False)
    new_resolved = Path(new_dir).resolve(strict=False)
    new_resolved.mkdir(parents=True, exist_ok=True)

    default_dir = config.default_screenshot_dir()
    is_custom = utils.realpath(new_resolved) != utils.realpath(default_dir)
    setting_value = str(new_resolved) if is_custom else ""

    if utils.realpath(old_resolved) == utils.realpath(new_resolved):
        config.SCREENSHOT_DIR = new_resolved
        settings_service.save_screenshot_dir(setting_value)
        return {
            "screenshot_dir": str(new_resolved),
            "default_screenshot_dir": str(default_dir),
            "is_custom_dir": is_custom,
            "migrated_images": 0,
            "migrated_movies": 0,
            "unchanged": True,
        }

    if not migrate:
        stamp = utils.now_iso()
        with db.transaction() as tx:
            tx.execute("DELETE FROM screenshots")
            tx.execute("DELETE FROM screenshot_jobs")
            tx.execute(
                """
                UPDATE movies
                   SET screenshot_status='pending', screenshot_count=0,
                       screenshot_sig=NULL, screenshot_error=NULL, updated_at=?
                """,
                (stamp,),
            )
        config.SCREENSHOT_DIR = new_resolved
        settings_service.save_screenshot_dir(setting_value)
        return {
            "screenshot_dir": str(new_resolved),
            "default_screenshot_dir": str(default_dir),
            "is_custom_dir": is_custom,
            "migrated_images": 0,
            "migrated_movies": 0,
            "unchanged": False,
        }

    conn = db.get_conn()
    rows = conn.execute("SELECT movie_id, idx, path FROM screenshots ORDER BY movie_id, idx").fetchall()
    updates: list[tuple[str, int, int]] = []
    stale_keys: list[tuple[int, int]] = []
    migrated_movies: set[int] = set()
    touched_movies: set[int] = set()

    for row in rows:
        movie_id = int(row["movie_id"])
        idx = int(row["idx"])
        src = Path(str(row["path"] or ""))
        try:
            src_resolved = src.resolve(strict=False)
        except (OSError, ValueError):
            stale_keys.append((movie_id, idx))
            touched_movies.add(movie_id)
            continue
        if not utils.is_within(src_resolved, old_resolved):
            # 若原路径已在目标目录内则保留并规整；否则按缺失处理
            if utils.is_within(src_resolved, new_resolved) and src_resolved.is_file():
                migrated_movies.add(movie_id)
                updates.append((str(src_resolved), movie_id, idx))
            else:
                stale_keys.append((movie_id, idx))
                touched_movies.add(movie_id)
            continue
        if not src_resolved.is_file() or src_resolved.is_symlink():
            stale_keys.append((movie_id, idx))
            touched_movies.add(movie_id)
            continue
        dst = (new_resolved / str(movie_id) / src_resolved.name).resolve(strict=False)
        if not utils.is_within(dst, new_resolved):
            raise ValueError("目标截图路径非法")
        _move_file_replace_or_copy(src_resolved, dst)
        updates.append((str(dst), movie_id, idx))
        migrated_movies.add(movie_id)

    stamp = utils.now_iso()
    with db.transaction() as tx:
        if updates:
            tx.executemany("UPDATE screenshots SET path=? WHERE movie_id=? AND idx=?", updates)
        if stale_keys:
            tx.executemany("DELETE FROM screenshots WHERE movie_id=? AND idx=?", stale_keys)
            for movie_id in touched_movies:
                rem = int(
                    tx.execute(
                        "SELECT COUNT(*) FROM screenshots WHERE movie_id=?", (movie_id,)
                    ).fetchone()[0]
                )
                if rem == 0:
                    tx.execute(
                        """
                        UPDATE movies
                           SET screenshot_status='pending', screenshot_count=0,
                               screenshot_sig=NULL, screenshot_error=NULL, updated_at=?
                         WHERE id=?
                        """,
                        (stamp, movie_id),
                    )
                else:
                    tx.execute(
                        "UPDATE movies SET screenshot_count=?, updated_at=? WHERE id=?",
                        (rem, stamp, movie_id),
                    )

    # 仅清理迁移后已空的纯数字 movie_id 子目录
    try:
        if old_resolved.is_dir():
            for entry in os.scandir(old_resolved):
                if entry.is_dir(follow_symlinks=False) and entry.name.isdigit():
                    try:
                        os.rmdir(entry.path)
                    except OSError:
                        pass
    except OSError:
        pass

    config.SCREENSHOT_DIR = new_resolved
    settings_service.save_screenshot_dir(setting_value)
    return {
        "screenshot_dir": str(new_resolved),
        "default_screenshot_dir": str(default_dir),
        "is_custom_dir": is_custom,
        "migrated_images": len(updates),
        "migrated_movies": len(migrated_movies),
        "unchanged": False,
    }
