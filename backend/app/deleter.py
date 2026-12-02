"""安全删除引擎。

最高安全要求（与 docs/COMPONENT_CONTRACTS.md 的 DeleteManager 契约一致）：

- “不保留”只是分类标记，分类时绝不删除任何文件；只有用户在前端删除列表二次确认、
  路由创建删除任务后，后台 worker 才会删除源文件。
- 每个文件删除前都重新读取数据库记录，并用 ``utils.validate_movie_for_delete``
  校验路径、符号链接、目录配置、大小、mtime；任一项不通过只让该影片失败，
  保留影片记录和分类，可重试，不影响同批其他影片。
- 只对单个常规文件调用 ``os.unlink``，绝不递归删除源目录；截图缓存清理只允许
  ``config.SCREENSHOT_DIR`` 下的数值目录，逐文件 unlink 后再 rmdir。
- 所有数据库写操作都是短事务；文件 IO / unlink 在 ``asyncio.to_thread`` 中执行，
  不阻塞事件循环。后台 worker 可在 ``stop()`` 中安全取消，状态保存在数据库里。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import config, db
from .utils import (
    human_error,
    is_within,
    now_iso,
    realpath,
    validate_movie_for_delete,
)

logger = logging.getLogger(__name__)

# 单个 SQL IN 查询最多绑定的参数数量。SQLite 默认上限较大，但分块可兼容更老版本。
IN_CHUNK_SIZE = 500

# GET /api/delete/jobs/{id}/items 的 page_size 路由上限为 500，管理器按同值夹取。
ITEMS_MAX_PAGE_SIZE = 500

# 删除审计文件（LOG_DIR/delete.log），每行一条 JSON，换行符由 JSON 转义。
DELETE_LOG_FILE = "delete.log"

JOB_COLUMNS = (
    "id, status, total, processed, succeeded, failed, "
    "created_at, started_at, finished_at, error"
)
ITEM_COLUMNS = "id, movie_id, filename, path, status, error, finished_at"

ITEM_STATUSES = frozenset({"pending", "success", "failed"})

# worker 空转时的唤醒兜底间隔（秒）。正常情况下 create_job()/retry_failed() 会立即 wake()。
IDLE_WAIT_SECONDS = 5.0


class InvalidMovieIdsError(ValueError):
    """创建删除任务时部分影片不合法；``invalid_ids`` 供路由返回 400。"""

    def __init__(self, invalid_ids: list[Any], message: str) -> None:
        super().__init__(message)
        self.invalid_ids = list(invalid_ids)


class DeleteRejected(Exception):
    """删除前安全校验拒绝；``str(exc)`` 是可直接展示的中文原因。"""


def _iter_chunks(values: Sequence[int], size: int = IN_CHUNK_SIZE) -> Iterator[Sequence[int]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _invalid_ids_message(invalid_ids: list[Any]) -> str:
    preview = "、".join(str(value) for value in invalid_ids[:20])
    if len(invalid_ids) > 20:
        preview += f" 等 {len(invalid_ids)} 个"
    return f"以下影片不符合删除条件（必须为“不保留”且未标记丢失）：{preview}"


def _load_movies_for_delete(conn: sqlite3.Connection, movie_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """按 500 个一批查询影片记录，避免 SQLite 参数上限问题。"""
    found: dict[int, dict[str, Any]] = {}
    for chunk in _iter_chunks(list(movie_ids)):
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT id, path, filename, size, mtime, category, missing "
            f"FROM movies WHERE id IN ({placeholders})",
            tuple(chunk),
        ).fetchall()
        for row in rows:
            found[int(row["id"])] = dict(row)
    return found


def _validate_then_unlink(
    path: str,
    expected_size: int,
    expected_mtime: float,
    configured_dirs: tuple[str, ...],
) -> None:
    """在线程中执行：删除前最后一次校验，然后只 unlink 这一个常规文件。

    这里刻意把校验和 unlink 放在同一个线程调用里，尽量缩小检查与被替换之间的窗口；
    ``os.unlink`` 不会跟随符号链接（校验已拒绝符号链接，即使被瞬间替换也只会删掉链接本身）。
    """
    allowed, reason = validate_movie_for_delete(
        path, expected_size, expected_mtime, configured_dirs
    )
    if not allowed:
        raise DeleteRejected(reason)
    os.unlink(path)


def _cleanup_screenshot_cache(movie_id: int) -> dict[str, Any]:
    """删除 ``SCREENSHOT_DIR/{movie_id}`` 内的缓存文件，再尝试 rmdir。

    安全边界：
    - 只允许 ``SCREENSHOT_DIR`` 下名称等于该影片 ID 的数值目录；
    - realpath 后必须仍在 ``SCREENSHOT_DIR`` 内，符号链接目录直接跳过；
    - 逐文件 unlink，绝不 ``rmtree``；子目录/异常文件留在原处。
    """
    info: dict[str, Any] = {"deleted": 0, "errors": []}
    try:
        screenshot_root = Path(config.SCREENSHOT_DIR)
        root_real = Path(realpath(screenshot_root))
        name = str(int(movie_id))
        if not name.isdigit():
            info["errors"].append("截图缓存目录名不是数值")
            return info
        target = screenshot_root / name
        if target.name != name:
            info["errors"].append("截图缓存目录名不匹配")
            return info
        target_real = Path(realpath(target))
        if not is_within(target_real, root_real):
            info["errors"].append("截图缓存目录越界，已跳过清理")
            return info
        if target.is_symlink():
            info["errors"].append("截图缓存目录是符号链接，已跳过清理")
            return info
        try:
            with os.scandir(target) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if not is_within(realpath(entry.path), target_real):
                            info["errors"].append(f"跳过越界缓存文件：{entry.path}")
                            continue
                        os.unlink(entry.path)
                        info["deleted"] += 1
                    except OSError as exc:
                        info["errors"].append(f"{entry.name}: {human_error(exc)}")
        except FileNotFoundError:
            return info
        try:
            os.rmdir(target)
        except FileNotFoundError:
            pass
        except OSError as exc:
            # 目录非空或不可删：保留现场，绝不递归删除。
            info["errors"].append(f"截图缓存目录未删除：{human_error(exc)}")
        return info
    except (OSError, ValueError) as exc:
        info["errors"].append(human_error(exc))
        return info


def _append_delete_log(record: dict[str, Any]) -> None:
    """追加一行删除审计日志。JSON 序列化会自动转义换行，不写入任何凭据。"""
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    log_dir = Path(config.LOG_DIR)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / DELETE_LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as exc:
        logger.warning("写入删除日志失败：%s", human_error(exc))


class DeleteManager:
    """删除任务管理器：同步创建任务 + 单个异步后台 worker 顺序执行。"""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake_event = asyncio.Event()
        self._active_job_id: int | None = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """恢复数据库里中断的 queued/running 任务并启动后台 worker。"""
        if self._task is not None and not self._task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._recover_interrupted_jobs()
        self._task = asyncio.create_task(self._run(), name="delete-worker")
        self._wake_event.set()
        logger.info("删除引擎已启动")

    async def stop(self) -> None:
        """取消后台 worker，把执行中的任务改回 queued，不丢状态。"""
        task = self._task
        self._task = None
        self._loop = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # pragma: no cover - 防御性兜底
                logger.exception("删除 worker 退出时出现异常")
        try:
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE delete_jobs SET status='queued' WHERE status='running'"
                )
        except sqlite3.Error:
            logger.exception("停止删除引擎时恢复任务状态失败")
        self._active_job_id = None
        logger.info("删除引擎已停止")

    def wake(self) -> None:
        """立即唤醒后台 worker（线程安全）。"""
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(self._wake_event.set)
                return
            except RuntimeError:  # 事件循环已关闭
                pass
        self._wake_event.set()

    def _recover_interrupted_jobs(self) -> None:
        try:
            with db.transaction() as conn:
                cursor = conn.execute(
                    "UPDATE delete_jobs SET status='queued' WHERE status='running'"
                )
                recovered = cursor.rowcount
        except sqlite3.Error:
            logger.exception("恢复中断的删除任务失败")
            return
        if recovered:
            logger.warning("已恢复 %s 个中断的删除任务（running → queued）", recovered)

    def status(self) -> dict[str, Any]:
        """统计/路由使用：至少包含 active_job_id，不抛异常。"""
        return {"active_job_id": self._active_job_id}

    # ------------------------------------------------------------------
    # 任务创建 / 查询
    # ------------------------------------------------------------------
    def create_job(self, movie_ids: list[int]) -> dict[str, Any]:
        """创建删除任务并立即返回。

        仅接受去重后当前 ``category='trash' AND missing=0`` 的影片；任一 ID 不合法
        则抛 :class:`InvalidMovieIdsError`（ValueError 子类，带 ``invalid_ids``），
        不写入任何任务记录。
        """
        unique: list[int] = []
        seen: set[int] = set()
        invalid_input: list[Any] = []
        for raw in movie_ids or []:
            if isinstance(raw, bool) or not isinstance(raw, int):
                invalid_input.append(raw)
                continue
            if raw in seen:
                continue
            seen.add(raw)
            unique.append(raw)

        if invalid_input:
            raise InvalidMovieIdsError(invalid_input, "影片 ID 列表包含非法值")
        if not unique:
            raise InvalidMovieIdsError([], "没有选择要删除的影片")

        positive = [movie_id for movie_id in unique if movie_id > 0]
        movie_map: dict[int, dict[str, Any]]
        with db.transaction() as conn:
            movie_map = _load_movies_for_delete(conn, positive)
            invalid_ids = [
                movie_id
                for movie_id in unique
                if movie_id not in movie_map
                or movie_map[movie_id]["category"] != "trash"
                or int(movie_map[movie_id]["missing"]) != 0
            ]
            if invalid_ids:
                raise InvalidMovieIdsError(invalid_ids, _invalid_ids_message(invalid_ids))

            stamp = now_iso()
            cursor = conn.execute(
                """
                INSERT INTO delete_jobs(status, total, processed, succeeded, failed, created_at)
                VALUES('queued', ?, 0, 0, 0, ?)
                """,
                (len(unique), stamp),
            )
            job_id = int(cursor.lastrowid)
            conn.executemany(
                """
                INSERT INTO delete_items(job_id, movie_id, path, filename, status, created_at)
                VALUES(?, ?, ?, ?, 'pending', ?)
                """,
                [
                    (
                        job_id,
                        movie_id,
                        movie_map[movie_id]["path"],
                        movie_map[movie_id]["filename"],
                        stamp,
                    )
                    for movie_id in unique
                ],
            )

        self.wake()
        logger.info("已创建删除任务 job_id=%s total=%s", job_id, len(unique))
        job = self.get_job(job_id)
        if job is None:  # pragma: no cover - 插入后不可能查不到
            job = {
                "id": job_id,
                "status": "queued",
                "total": len(unique),
                "processed": 0,
                "succeeded": 0,
                "failed": 0,
                "created_at": stamp,
                "started_at": None,
                "finished_at": None,
                "error": None,
            }
        return job

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = db.get_conn().execute(
            f"SELECT {JOB_COLUMNS} FROM delete_jobs WHERE id=?", (int(job_id),)
        ).fetchone()
        return dict(row) if row is not None else None

    def get_items(
        self,
        job_id: int,
        status: str | None = None,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        """分页查询任务明细；status 非法时忽略过滤条件。"""
        try:
            page = max(1, int(page))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = int(page_size)
        except (TypeError, ValueError):
            page_size = 100
        page_size = max(1, min(page_size, ITEMS_MAX_PAGE_SIZE))

        where = "WHERE job_id=?"
        params: list[Any] = [int(job_id)]
        if status in ITEM_STATUSES:
            where += " AND status=?"
            params.append(status)

        conn = db.get_conn()
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM delete_items {where}", tuple(params)).fetchone()[0]
        )
        rows = conn.execute(
            f"SELECT {ITEM_COLUMNS} FROM delete_items {where} ORDER BY id LIMIT ? OFFSET ?",
            tuple(params + [page_size, (page - 1) * page_size]),
        ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def list_jobs(self, limit: int = 10) -> list[dict[str, Any]]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(limit, 100))
        rows = db.get_conn().execute(
            f"SELECT {JOB_COLUMNS} FROM delete_jobs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def retry_failed(self, job_id: int) -> dict[str, Any]:
        """用失败且仍满足删除条件的影片创建新任务，返回新任务对象（与 create_job 一致）。

        路由据此返回 ``{"job_id": <新任务 id>}``；没有可重试项时抛 ValueError。
        """
        job = self.get_job(job_id)
        if job is None:
            raise ValueError("删除任务不存在")

        rows = db.get_conn().execute(
            "SELECT movie_id FROM delete_items WHERE job_id=? AND status='failed' ORDER BY id",
            (int(job_id),),
        ).fetchall()
        failed_ids: list[int] = []
        seen: set[int] = set()
        for row in rows:
            movie_id = int(row["movie_id"])
            if movie_id not in seen:
                seen.add(movie_id)
                failed_ids.append(movie_id)
        if not failed_ids:
            raise ValueError("该删除任务没有失败项可重试")

        movies = _load_movies_for_delete(db.get_conn(), failed_ids)
        retry_ids = [
            movie_id
            for movie_id in failed_ids
            if movie_id in movies
            and movies[movie_id]["category"] == "trash"
            and int(movies[movie_id]["missing"]) == 0
        ]
        if not retry_ids:
            raise ValueError("失败的影片已不存在或已不满足删除条件，无法重试")

        new_job = self.create_job(retry_ids)
        logger.info(
            "删除任务 %s 重试失败项：新任务 %s，共 %s 项",
            job_id,
            new_job["id"],
            len(retry_ids),
        )
        return new_job

    # ------------------------------------------------------------------
    # 后台 worker
    # ------------------------------------------------------------------
    async def _run(self) -> None:
        while True:
            try:
                job_id = self._claim_next_job()
            except sqlite3.Error:
                logger.exception("查询待处理删除任务失败，稍后重试")
                await asyncio.sleep(1.0)
                continue

            if job_id is None:
                self._wake_event.clear()
                if self._has_queued_jobs():
                    continue
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=IDLE_WAIT_SECONDS)
                except asyncio.TimeoutError:
                    pass
                continue

            self._active_job_id = job_id
            try:
                await self._process_job(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - 防御性兜底
                logger.exception("删除任务 %s 处理异常中止", job_id)
                try:
                    self._finalize_job(job_id, error=f"删除任务异常中止：{human_error(exc)}")
                except Exception:  # pragma: no cover - 数据库不可用时的最后兜底
                    logger.exception("写入删除任务失败状态失败")
            finally:
                self._active_job_id = None

    def _has_queued_jobs(self) -> bool:
        try:
            row = db.get_conn().execute(
                "SELECT 1 FROM delete_jobs WHERE status='queued' LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            return False
        return row is not None

    def _claim_next_job(self) -> int | None:
        """认领最早排队的任务并改成 running；没有任务时返回 None。"""
        with db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM delete_jobs WHERE status='queued' ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            job_id = int(row["id"])
            cursor = conn.execute(
                """
                UPDATE delete_jobs
                SET status='running', started_at=COALESCE(started_at, ?)
                WHERE id=? AND status='queued'
                """,
                (now_iso(), job_id),
            )
            if cursor.rowcount != 1:
                return None
        logger.info("开始处理删除任务 %s", job_id)
        return job_id

    async def _process_job(self, job_id: int) -> None:
        items = self._load_pending_items(job_id)
        for item in items:
            await self._process_item(job_id, item)
        self._finalize_job(job_id)

    def _load_pending_items(self, job_id: int) -> list[dict[str, Any]]:
        rows = db.get_conn().execute(
            "SELECT id, movie_id, path, filename FROM delete_items "
            "WHERE job_id=? AND status='pending' ORDER BY id",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _load_movie(self, movie_id: int) -> dict[str, Any] | None:
        row = db.get_conn().execute(
            "SELECT id, path, filename, size, mtime, category, missing "
            "FROM movies WHERE id=?",
            (int(movie_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def _configured_dirs(self) -> tuple[str, ...]:
        rows = db.get_conn().execute(
            "SELECT path FROM directories ORDER BY id"
        ).fetchall()
        return tuple(str(row["path"]) for row in rows if row["path"])

    async def _process_item(self, job_id: int, item: dict[str, Any]) -> None:
        movie_id = int(item["movie_id"])
        movie = self._load_movie(movie_id)
        if movie is None:
            await self._finish_item_failure(
                job_id, item, None, "影片记录不存在（可能已被其他删除任务清理）"
            )
            return
        if movie["category"] != "trash":
            await self._finish_item_failure(
                job_id,
                item,
                movie,
                f"影片分类已不是“不保留”（当前：{movie['category']}），已取消删除",
            )
            return
        if int(movie["missing"]) != 0:
            await self._finish_item_failure(
                job_id, item, movie, "影片已被标记为丢失，已取消删除"
            )
            return

        configured_dirs = self._configured_dirs()
        try:
            await asyncio.to_thread(
                _validate_then_unlink,
                str(movie["path"]),
                int(movie["size"]),
                float(movie["mtime"]),
                configured_dirs,
            )
        except DeleteRejected as exc:
            await self._finish_item_failure(job_id, item, movie, str(exc))
            return
        except OSError as exc:
            await self._finish_item_failure(
                job_id, item, movie, f"删除源文件失败：{human_error(exc)}"
            )
            return
        except Exception as exc:  # pragma: no cover - 防御性兜底
            logger.exception("删除影片 %s 源文件时出现异常", movie_id)
            await self._finish_item_failure(
                job_id, item, movie, f"删除源文件失败：{human_error(exc)}"
            )
            return

        # 源文件已不可恢复地删除。截图缓存清理是尽力而为，失败不影响删除结果，
        # 数据库截图记录会随 movies 行级联删除。
        try:
            cache_info = await asyncio.to_thread(_cleanup_screenshot_cache, movie_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - 防御性兜底
            logger.exception("清理影片 %s 截图缓存异常", movie_id)
            cache_info = {"deleted": 0, "errors": ["截图缓存清理异常"]}
        if cache_info.get("errors"):
            logger.warning(
                "影片 %s 截图缓存清理告警：%s", movie_id, cache_info["errors"]
            )
        await self._finish_item_success(job_id, item, movie)

    async def _finish_item_failure(
        self,
        job_id: int,
        item: dict[str, Any],
        movie: dict[str, Any] | None,
        reason: str,
    ) -> None:
        """记录单项失败：保留影片记录/分类，进度 +1，写审计与日志。"""
        runtime = now_iso()
        movie_id = int(item["movie_id"])
        path = str(movie["path"]) if movie is not None else str(item["path"])
        filename = str(movie["filename"]) if movie is not None else str(item["filename"])
        recorded = False
        with db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE delete_items SET status='failed', error=?, finished_at=? "
                "WHERE id=? AND status='pending'",
                (reason, runtime, int(item["id"])),
            )
            if cursor.rowcount == 1:
                recorded = True
                conn.execute(
                    "UPDATE delete_jobs SET processed=processed+1, failed=failed+1 "
                    "WHERE id=?",
                    (job_id,),
                )
                conn.execute(
                    """
                    INSERT INTO deletion_audit(movie_id, path, filename, result, error, created_at)
                    VALUES(?, ?, ?, 'failed', ?, ?)
                    """,
                    (movie_id, path, filename, reason, runtime),
                )
        if recorded:
            await asyncio.to_thread(
                _append_delete_log,
                {
                    "time": runtime,
                    "movie_id": movie_id,
                    "path": path,
                    "filename": filename,
                    "result": "failed",
                    "reason": reason,
                },
            )
            logger.warning("删除失败 job=%s movie=%s：%s", job_id, movie_id, reason)

    async def _finish_item_success(
        self,
        job_id: int,
        item: dict[str, Any],
        movie: dict[str, Any],
    ) -> None:
        """记录单项成功：删除 movies 行（级联截图/截图任务）+ 进度 + 审计。"""
        runtime = now_iso()
        movie_id = int(movie["id"])
        path = str(movie["path"])
        filename = str(movie["filename"])
        recorded = False
        with db.transaction() as conn:
            conn.execute("DELETE FROM movies WHERE id=?", (movie_id,))
            cursor = conn.execute(
                "UPDATE delete_items SET status='success', error=NULL, finished_at=? "
                "WHERE id=? AND status='pending'",
                (runtime, int(item["id"])),
            )
            if cursor.rowcount == 1:
                recorded = True
                conn.execute(
                    "UPDATE delete_jobs SET processed=processed+1, succeeded=succeeded+1 "
                    "WHERE id=?",
                    (job_id,),
                )
                conn.execute(
                    """
                    INSERT INTO deletion_audit(movie_id, path, filename, result, error, created_at)
                    VALUES(?, ?, ?, 'success', NULL, ?)
                    """,
                    (movie_id, path, filename, runtime),
                )
        if recorded:
            await asyncio.to_thread(
                _append_delete_log,
                {
                    "time": runtime,
                    "movie_id": movie_id,
                    "path": path,
                    "filename": filename,
                    "result": "success",
                    "reason": None,
                },
            )
            logger.info("删除成功 job=%s movie=%s path=%s", job_id, movie_id, path)

    def _finalize_job(self, job_id: int, error: str | None = None) -> None:
        """按明细统计写入最终状态：全部成功 completed，部分失败 partial，全部失败 failed。

        若因异常中止仍有 pending 项，统一标记为 failed（原因可查、可重试），保证任务不会
        带着未处理项进入终态而无法重试。
        """
        runtime = now_iso()
        with db.transaction() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS amount FROM delete_items "
                "WHERE job_id=? GROUP BY status",
                (job_id,),
            ).fetchall()
            counts = {str(row["status"]): int(row["amount"]) for row in rows}
            succeeded = counts.get("success", 0)
            failed = counts.get("failed", 0)
            pending = counts.get("pending", 0)
            total = succeeded + failed + pending
            processed = succeeded + failed

            if pending:
                interrupted_reason = error or "删除任务异常中止，未处理项已标记失败"
                conn.execute(
                    "UPDATE delete_items SET status='failed', error=?, finished_at=? "
                    "WHERE job_id=? AND status='pending'",
                    (interrupted_reason, runtime, job_id),
                )
                failed += pending
                processed += pending
                pending = 0

            if failed == 0:
                status = "completed"
            elif succeeded == 0:
                status = "failed"
            else:
                status = "partial"
            conn.execute(
                """
                UPDATE delete_jobs
                SET status=?, total=?, processed=?, succeeded=?, failed=?,
                    finished_at=?, error=?
                WHERE id=?
                """,
                (status, total, processed, succeeded, failed, runtime, error, job_id),
            )
        logger.info(
            "删除任务 %s 结束：status=%s total=%s succeeded=%s failed=%s",
            job_id,
            status,
            total,
            succeeded,
            failed,
        )
