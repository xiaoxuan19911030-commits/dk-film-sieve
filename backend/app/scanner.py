"""影片扫描引擎。

职责：
- 遍历 ``directories`` 表中配置的影片目录，递归识别 ``config.VIDEO_EXTENSIONS``；
- 增量维护 ``movies``（新增/文件变更/缺失恢复），绝不重置已有分类；
- 文件变更时清理该片截图记录与截图缓存，并把截图任务重新入队；
- 进度持久化到 ``scan_runs``，供 ``GET /api/scan/status`` 使用；
- 后台自动扫描（``scan_on_startup`` / ``auto_scan_enabled`` / ``scan_interval_minutes``）；
- 应用启动时把上次中断的 ``running`` 扫描标记为 ``interrupted``。

设计约束（见 docs/COMPONENT_CONTRACTS.md）：
- 文件遍历与数据库写都在 ``asyncio.to_thread`` 的工作线程中执行，``start_scan`` 立即返回；
- 每个线程通过 ``db.get_conn()`` 获取自己的连接；
- 只使用短事务，事务内不做文件系统遍历；每 100 个文件（且至少每 1 秒）提交一次进度；
- 同一时刻只允许一个扫描任务；``status()`` 只读状态且绝不抛异常。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config, db, settings_service, utils

logger = logging.getLogger(__name__)

# 每扫描多少个文件至少提交一次进度
PROGRESS_BATCH_SIZE = 100
# 即使文件数不足一批，也至少每秒刷新一次进度
PROGRESS_MIN_INTERVAL = 1.0
# 自动扫描循环轮询设置的最长间隔（秒）
AUTO_POLL_SECONDS = 10.0
# 自动扫描关闭时的轮询间隔（秒），保证设置打开后无需重启即可生效
AUTO_DISABLED_POLL_SECONDS = 20.0
# 自动扫描循环异常后的退避时间（秒）
AUTO_ERROR_BACKOFF_SECONDS = 30.0
# 扫描新入队截图任务的默认优先级（数值越小越优先，与 screenshot_jobs 契约一致）
SCAN_ENQUEUE_PRIORITY = 100
# 只有这两种状态代表“截图待生成/待补齐”
PENDING_SCREENSHOT_STATUSES = frozenset({"pending", "partial"})

SCAN_MODES = ("incremental", "full")

# scan_runs.status（数据库持久化状态）
RUN_STATUS_RUNNING = "running"
RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_INTERRUPTED = "interrupted"

# ScanStatus.phase（API 返回；与前端 PHASE_LABELS 对齐）
PHASE_IDLE = "idle"
PHASE_SCANNING = "scanning"
PHASE_FINISHED = "finished"
PHASE_FAILED = "failed"
PHASE_INTERRUPTED = "interrupted"


class _ScanCancelled(Exception):
    """扫描被要求中止（应用 stop / 重启）。"""


# ---------------------------------------------------------------------------
# 扫描线程与数据库之间的批量数据
# ---------------------------------------------------------------------------


@dataclass
class _ScanBatch:
    """一个提交批次内累积的数据库变更。"""

    new_movies: list[tuple[str, int, str, int, float]] = field(default_factory=list)
    changed_movies: dict[int, tuple[int, str, int, float]] = field(default_factory=dict)
    touched_movies: dict[int, tuple[int, str]] = field(default_factory=dict)
    missing_ids: set[int] = field(default_factory=set)
    screenshot_clear_ids: set[int] = field(default_factory=set)
    enqueue_ids: set[int] = field(default_factory=set)

    def has_data(self) -> bool:
        return bool(
            self.new_movies
            or self.changed_movies
            or self.touched_movies
            or self.missing_ids
            or self.screenshot_clear_ids
            or self.enqueue_ids
        )

    def reset(self) -> None:
        self.new_movies = []
        self.changed_movies = {}
        self.touched_movies = {}
        self.missing_ids = set()
        self.screenshot_clear_ids = set()
        self.enqueue_ids = set()


@dataclass
class _ScanContext:
    """一次扫描任务的内存状态（工作线程私有）。"""

    batch: _ScanBatch = field(default_factory=_ScanBatch)
    scanned: int = 0
    added: int = 0
    updated: int = 0
    missing: int = 0
    current_path: str | None = None
    last_progress: float = field(default_factory=time.monotonic)


# ---------------------------------------------------------------------------
# 文件遍历
# ---------------------------------------------------------------------------


def _is_junction(path: str) -> bool:
    """Windows 目录联接（junction/reparse point）识别。

    ``DirEntry.is_symlink()`` 对 junction 通常返回 False，而 ``os.walk`` 的
    ``followlinks=False`` 也可能继续进入 junction，因此需要显式检查。
    Python 3.12 提供 ``os.path.isjunction``；其他平台安全降级为 False。
    """
    checker = getattr(os.path, "isjunction", None)
    if checker is None:
        return False
    try:
        return bool(checker(path))
    except OSError:
        return False


def _skip_directory_name(name: str) -> bool:
    """跳过隐藏目录与系统/回收站目录（不跟随符号链接）。"""
    lowered = name.strip().lower()
    if not lowered:
        return True
    if lowered in config.SKIP_DIR_NAMES:
        return True
    # 隐藏目录（.git/.snapshot/.thumbnails 等）、群晖/Synology 元数据目录
    return lowered.startswith(".")


def _skip_file_name(name: str) -> bool:
    """跳过隐藏文件（例如 macOS 的 ._xxx.mkv 资源叉）。"""
    return name.startswith(".")


def _is_video_file_name(name: str) -> bool:
    base, ext = os.path.splitext(name)
    if not base or not ext:
        return False
    return ext.lower() in config.VIDEO_EXTENSIONS


def _norm_relpath(rel: str) -> str:
    cleaned = rel.replace("\\", "/").strip("/")
    return cleaned.lower() if os.name == "nt" else cleaned


def _is_excluded_relpath(rel: str, skip_relpaths: set[str]) -> bool:
    if not skip_relpaths:
        return False
    norm = _norm_relpath(rel)
    if norm in skip_relpaths:
        return True
    parts = norm.split("/")
    prefix = ""
    for part in parts[:-1]:
        prefix = f"{prefix}/{part}" if prefix else part
        if prefix in skip_relpaths:
            return True
    return False


def iter_video_files(
    root: Path | str,
    cancel_event: threading.Event | None = None,
    exclude_names: Iterable[str] | None = None,
    exclude_relpaths: Iterable[str] | None = None,
) -> Iterator[tuple[str, int, float]]:
    """递归遍历 ``root``，产出 (绝对路径, size, mtime)。

    - 使用 ``os.scandir`` + ``follow_symlinks=False``，绝不跟随符号链接；
    - 跳过 ``config.SKIP_DIR_NAMES``、隐藏目录、隐藏文件与配置排除的目录；
    - 目录读取失败时抛出 OSError（调用方据此放弃该目录的 missing 标记）。
    """
    extra_skip_names = {
        str(item or "").strip().lower()
        for item in (exclude_names or ())
        if str(item or "").strip()
    }
    skip_relpaths: set[str] = set()
    for raw_rel in exclude_relpaths or ():
        norm = _norm_relpath(str(raw_rel or ""))
        if not norm:
            continue
        skip_relpaths.add(norm)
        # 单段相对路径（如 "手机相册"）同时按子目录名排除，兼顾便捷配置。
        if "/" not in norm:
            extra_skip_names.add(norm.lower())

    root_path = Path(os.fspath(root))
    stack: list[str] = [os.fspath(root)]
    while stack:
        if cancel_event is not None and cancel_event.is_set():
            raise _ScanCancelled()
        current = stack.pop()
        try:
            with os.scandir(current) as scanner:
                children = list(scanner)
        except (FileNotFoundError, NotADirectoryError):
            # 目录在遍历过程中消失：静默跳过该子树。
            continue
        for entry in children:
            if cancel_event is not None and cancel_event.is_set():
                raise _ScanCancelled()
            try:
                # 符号链接和 Windows 目录联接（junction）都不能跟随。
                if entry.is_symlink() or _is_junction(entry.path):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    lowered_name = entry.name.strip().lower()
                    if _skip_directory_name(entry.name) or lowered_name in extra_skip_names:
                        continue
                    if skip_relpaths:
                        try:
                            rel = Path(entry.path).relative_to(root_path).as_posix()
                        except ValueError:
                            rel = entry.name
                        if _is_excluded_relpath(rel, skip_relpaths):
                            continue
                    # 每个目录只在入栈时做一次 realpath 边界校验；比逐文件 realpath
                    # 快得多，同时能兜住 junction/reparse point 等特殊挂载。
                    entry_real = utils.realpath(entry.path)
                    if config.DESKTOP_MODE:
                        in_bounds = utils.is_within_or_equal(
                            entry_real, root_path
                        ) and utils.is_allowed_media_path(Path(entry_real))
                    else:
                        in_bounds = utils.is_within_or_equal(entry_real, config.MEDIA_ROOT)
                    if not in_bounds:
                        logger.warning(
                            "跳过媒体范围之外的链接/联接目录：%s", entry.path
                        )
                        continue
                    stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if _skip_file_name(entry.name) or not _is_video_file_name(entry.name):
                    continue
                stat_result = entry.stat(follow_symlinks=False)
                yield (
                    os.path.normpath(entry.path),
                    int(stat_result.st_size),
                    float(stat_result.st_mtime),
                )
            except FileNotFoundError:
                # 文件在 scandir 与 stat 之间被删除，按不存在处理。
                continue


# ---------------------------------------------------------------------------
# 路径 / 时间工具
# ---------------------------------------------------------------------------


def _path_key(path: str) -> str:
    """用于去重的路径键：realpath + normcase（Windows 不区分大小写）。"""
    try:
        return os.path.normcase(utils.realpath(path))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(path))


def _iso_from_ts(timestamp: float) -> str:
    try:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return utils.now_iso()


def _parse_iso_ts(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _truncate(value: str | None, limit: int = 1000) -> str | None:
    if not value:
        return None
    return utils.safe_text(value, limit) or None


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_INSERT_MOVIE_SQL = """
INSERT INTO movies(
    path, directory_id, filename, size, mtime, category, missing,
    screenshot_status, screenshot_count, screenshot_sig, created_at, updated_at
) VALUES (?, ?, ?, ?, ?, 'unclassified', 0, 'pending', 0, NULL, ?, ?)
ON CONFLICT(path) DO NOTHING
"""

# 兜底：极少数情况下新片插入与未预加载的旧记录冲突（例如目录配置被外部修改），
# 这里只补路径绑定，绝不改动分类/截图状态。
_ADOPT_MOVIE_SQL = """
UPDATE movies SET directory_id=?, filename=?, missing=0 WHERE path=?
"""

_UPDATE_CHANGED_SQL = """
UPDATE movies
SET directory_id=?, filename=?, size=?, mtime=?, missing=0, updated_at=?,
    screenshot_status='pending', screenshot_count=0, screenshot_error=NULL, screenshot_sig=NULL
WHERE id=?
"""

_UPDATE_TOUCHED_SQL = """
UPDATE movies SET directory_id=?, filename=?, missing=0, updated_at=? WHERE id=?
"""

_UPDATE_MISSING_SQL = "UPDATE movies SET missing=1, updated_at=? WHERE id=?"

_DELETE_QUEUED_JOB_SQL = "DELETE FROM screenshot_jobs WHERE movie_id=? AND status='queued'"

_INSERT_JOB_SQL = """
INSERT INTO screenshot_jobs(movie_id, priority, status, attempts, not_before, created_at, updated_at)
VALUES (?, ?, 'queued', 0, 0, ?, ?)
ON CONFLICT(movie_id) DO NOTHING
"""

_UPDATE_PROGRESS_SQL = """
UPDATE scan_runs SET scanned=?, added=?, updated=?, missing=?, current_path=? WHERE id=?
"""


class ScanManager:
    """扫描任务与自动扫描循环的唯一入口。"""

    def __init__(self) -> None:
        self._started = False
        self._stopping = False
        self._start_lock = asyncio.Lock()
        self._job_task: asyncio.Task[None] | None = None
        self._active_job_id: int | None = None
        self._active_mode: str = "incremental"
        self._cancel_event: threading.Event | None = None
        self._auto_task: asyncio.Task[None] | None = None
        self._wake_event: asyncio.Event | None = None
        self._next_scan_ts: float | None = None
        self._next_scan_at: str | None = None
        self._last_scan_finish_ts: float | None = None
        self._auto_interval_used: float | None = None
        self._settings_cache: dict[str, Any] = dict(settings_service.DEFAULT_SETTINGS)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """恢复上次运行状态并启动自动扫描循环。"""
        if self._started:
            return
        self._started = True
        self._stopping = False
        self._wake_event = asyncio.Event()

        last_run: dict[str, Any] | None = None
        try:
            last_run = await asyncio.to_thread(self._recover_interrupted_sync)
        except Exception:
            logger.exception("恢复上次扫描状态失败")

        settings = await self._load_settings()
        if last_run is not None:
            finished_ts = _parse_iso_ts(last_run.get("finished_at"))
            if finished_ts is not None:
                self._last_scan_finish_ts = finished_ts

        if settings.get("auto_scan_enabled") and not settings.get("screenshots_paused"):
            # 让 status() 在自动循环首次 tick 之前就能返回 next_scan_at。
            interval = self._interval_seconds(settings)
            self._auto_interval_used = interval
            base = (
                self._last_scan_finish_ts
                if self._last_scan_finish_ts is not None
                else time.time()
            )
            self._next_scan_ts = base + interval
            self._next_scan_at = _iso_from_ts(self._next_scan_ts)

        if (
            settings.get("scan_on_startup")
            and not settings.get("screenshots_paused")
            and not self._job_active()
        ):
            try:
                await self.start_scan("incremental")
            except Exception:
                logger.exception("启动时自动扫描失败")

        self._auto_task = asyncio.create_task(self._auto_loop(), name="dk-scan-auto")
        logger.info(
            "扫描管理器已启动（scan_on_startup=%s, auto_scan_enabled=%s, interval=%s 分钟）",
            settings.get("scan_on_startup"),
            settings.get("auto_scan_enabled"),
            settings.get("scan_interval_minutes"),
        )

    async def stop(self) -> None:
        """取消自动扫描循环与当前扫描任务。"""
        self._stopping = True
        self._started = False
        if self._wake_event is not None:
            self._wake_event.set()

        auto_task = self._auto_task
        self._auto_task = None
        if auto_task is not None and not auto_task.done():
            auto_task.cancel()
            with suppress(asyncio.CancelledError):
                await auto_task

        cancel_event = self._cancel_event
        if cancel_event is not None:
            cancel_event.set()
        job_task = self._job_task
        if job_task is not None and not job_task.done():
            job_task.cancel()
            with suppress(asyncio.CancelledError):
                await job_task
        self._job_task = None
        self._cancel_event = None
        logger.info("扫描管理器已停止")

    # ------------------------------------------------------------------
    # 手动 / 自动扫描
    # ------------------------------------------------------------------

    async def start_scan(self, mode: str = "incremental") -> dict:
        """立即开始扫描并返回 {"job_id", "status"}；已有任务时返回 already_running。"""
        normalized = mode if mode in SCAN_MODES else "incremental"
        async with self._start_lock:
            current = self._job_task
            if current is not None and not current.done():
                return {"job_id": self._active_job_id, "status": "already_running"}
            self._job_task = None

            job_id = await asyncio.to_thread(self._create_run_sync, normalized)
            self._active_job_id = job_id
            self._active_mode = normalized
            self._cancel_event = threading.Event()
            if self._wake_event is None:
                self._wake_event = asyncio.Event()
            self._job_task = asyncio.create_task(
                self._scan_worker(job_id, normalized, self._cancel_event),
                name=f"dk-scan-{job_id}",
            )
            logger.info("扫描任务已创建 job_id=%s mode=%s", job_id, normalized)
            return {"job_id": job_id, "status": "started"}

    def status(self) -> dict:
        """返回 ScanStatus（字段见 docs/API_CONTRACT.md），绝不抛异常。"""
        try:
            return self._status_impl()
        except Exception:
            logger.exception("读取扫描状态失败")
            return self._status_fallback("扫描状态暂不可用")

    # ------------------------------------------------------------------
    # 内部：状态
    # ------------------------------------------------------------------

    def _status_fallback(self, error: str) -> dict[str, Any]:
        interval = 30
        try:
            interval = int(self._settings_cache.get("scan_interval_minutes", 30))
        except (TypeError, ValueError):
            interval = 30
        return {
            "running": False,
            "phase": PHASE_IDLE,
            "job_id": None,
            "mode": None,
            "started_at": None,
            "finished_at": None,
            "scanned": 0,
            "added": 0,
            "updated": 0,
            "missing": 0,
            "current_path": None,
            "error": error,
            "auto_enabled": bool(self._settings_cache.get("auto_scan_enabled", False)),
            "scan_interval_minutes": interval,
            "next_scan_at": None,
        }

    def _status_impl(self) -> dict[str, Any]:
        settings = self._settings_cache
        try:
            settings = settings_service.load_settings()
            self._settings_cache = settings
        except Exception:
            logger.exception("读取设置失败，扫描状态使用上次缓存")
        auto_enabled = bool(settings.get("auto_scan_enabled"))
        try:
            interval = int(settings.get("scan_interval_minutes", 30))
        except (TypeError, ValueError):
            interval = 30

        running = self._job_active()
        row = None
        db_error: str | None = None
        try:
            row = db.get_conn().execute(
                """
                SELECT id, mode, status, started_at, finished_at, scanned, added,
                       updated, missing, current_path, error
                FROM scan_runs ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        except Exception:
            logger.exception("读取 scan_runs 失败")
            db_error = "无法读取扫描状态数据库"

        result: dict[str, Any] = {
            "running": running,
            "phase": PHASE_IDLE,
            "job_id": None,
            "mode": None,
            "started_at": None,
            "finished_at": None,
            "scanned": 0,
            "added": 0,
            "updated": 0,
            "missing": 0,
            "current_path": None,
            "error": db_error,
            "auto_enabled": auto_enabled,
            "scan_interval_minutes": interval,
            "next_scan_at": self._next_scan_at if auto_enabled else None,
        }

        if row is not None:
            data = dict(row)
            result.update(
                job_id=int(data["id"]),
                mode=data.get("mode"),
                started_at=data.get("started_at"),
                finished_at=data.get("finished_at"),
                scanned=int(data.get("scanned") or 0),
                added=int(data.get("added") or 0),
                updated=int(data.get("updated") or 0),
                missing=int(data.get("missing") or 0),
                current_path=data.get("current_path"),
                error=data.get("error") or db_error,
            )
            if not running:
                result["phase"] = {
                    RUN_STATUS_RUNNING: PHASE_INTERRUPTED,
                    RUN_STATUS_COMPLETED: PHASE_FINISHED,
                    RUN_STATUS_FAILED: PHASE_FAILED,
                    RUN_STATUS_INTERRUPTED: PHASE_INTERRUPTED,
                }.get(str(data.get("status") or ""), PHASE_IDLE)

        if running:
            result["phase"] = PHASE_SCANNING
        result["next_scan_at"] = self._next_scan_at if auto_enabled else None
        return result

    def _job_active(self) -> bool:
        task = self._job_task
        return task is not None and not task.done()

    # ------------------------------------------------------------------
    # 内部：自动扫描循环
    # ------------------------------------------------------------------

    async def _auto_loop(self) -> None:
        logger.info("自动扫描循环启动")
        try:
            while not self._stopping:
                try:
                    await self._auto_tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("自动扫描循环异常，稍后重试")
                    await self._sleep_or_wake(AUTO_ERROR_BACKOFF_SECONDS)
        finally:
            self._next_scan_ts = None
            self._next_scan_at = None
            logger.info("自动扫描循环停止")

    async def _auto_tick(self) -> None:
        settings = await self._load_settings()
        if not settings.get("auto_scan_enabled") or settings.get("screenshots_paused"):
            self._next_scan_ts = None
            self._next_scan_at = None
            await self._sleep_or_wake(AUTO_DISABLED_POLL_SECONDS)
            return

        interval = self._interval_seconds(settings)
        interval_changed = (
            self._auto_interval_used is not None
            and abs(interval - self._auto_interval_used) > 0.001
        )
        self._auto_interval_used = interval
        now = time.time()
        if self._next_scan_ts is None or interval_changed:
            base = self._last_scan_finish_ts if self._last_scan_finish_ts is not None else now
            self._next_scan_ts = base + interval
            self._next_scan_at = _iso_from_ts(self._next_scan_ts)
            if self._next_scan_ts > now:
                await self._sleep_or_wake(min(self._next_scan_ts - now, AUTO_POLL_SECONDS))
                return

        remaining = self._next_scan_ts - time.time()
        if remaining > 0:
            await self._sleep_or_wake(min(remaining, AUTO_POLL_SECONDS))
            return

        # 已到计划时间
        if self._job_active():
            # 手动扫描正在进行，等它结束后重新计算，避免并发。
            await self._sleep_or_wake(1.0)
            return

        if (
            self._last_scan_finish_ts is not None
            and (time.time() - self._last_scan_finish_ts) < min(5.0, interval)
        ):
            # 刚有扫描结束（通常是手动扫描），从结束时刻重新计时。
            self._next_scan_ts = self._last_scan_finish_ts + interval
            self._next_scan_at = _iso_from_ts(self._next_scan_ts)
            await self._sleep_or_wake(
                min(max(self._next_scan_ts - time.time(), 0.05), AUTO_POLL_SECONDS)
            )
            return

        try:
            result = await self.start_scan("incremental")
        except Exception:
            logger.exception("自动扫描启动失败")
            await self._sleep_or_wake(AUTO_ERROR_BACKOFF_SECONDS)
            return
        if result.get("status") == "started":
            logger.info("自动扫描开始 job_id=%s", result.get("job_id"))
            task = self._job_task
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("自动扫描任务异常")
        # 无论成功失败，下一次从本次扫描结束时刻起算。
        base = self._last_scan_finish_ts if self._last_scan_finish_ts is not None else time.time()
        self._next_scan_ts = base + interval
        self._next_scan_at = _iso_from_ts(self._next_scan_ts)

    def _interval_seconds(self, settings: dict[str, Any]) -> float:
        try:
            minutes = float(settings.get("scan_interval_minutes") or 30)
        except (TypeError, ValueError):
            minutes = 30.0
        # 生产设置最小 1 分钟；测试可 monkeypatch 该方法加速验证。
        return max(1.0, minutes * 60.0)

    async def _sleep_or_wake(self, seconds: float) -> None:
        seconds = max(0.01, float(seconds))
        event = self._wake_event
        if event is None:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        finally:
            event.clear()

    async def _load_settings(self) -> dict[str, Any]:
        try:
            settings = await asyncio.to_thread(settings_service.load_settings)
        except Exception:
            logger.exception("读取设置失败，使用默认设置")
            settings = dict(settings_service.DEFAULT_SETTINGS)
        self._settings_cache = settings
        return settings

    # ------------------------------------------------------------------
    # 内部：扫描任务（事件循环侧）
    # ------------------------------------------------------------------

    def _create_run_sync(self, mode: str) -> int:
        stamp = utils.now_iso()
        with db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scan_runs(mode, status, started_at, scanned, added, updated, missing)
                VALUES (?, 'running', ?, 0, 0, 0, 0)
                """,
                (mode, stamp),
            )
            return int(cursor.lastrowid)

    def _recover_interrupted_sync(self) -> dict[str, Any] | None:
        """启动时把上次中断的 running 扫描改为 interrupted。"""
        stamp = utils.now_iso()
        with db.transaction() as conn:
            conn.execute(
                """
                UPDATE scan_runs
                SET status='interrupted', finished_at=?,
                    error=COALESCE(error, '应用重启，扫描被中断')
                WHERE status='running'
                """,
                (stamp,),
            )
        conn = db.get_conn()
        row = conn.execute(
            "SELECT id, status, started_at, finished_at FROM scan_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row is not None else None

    async def _scan_worker(
        self,
        job_id: int,
        mode: str,
        cancel_event: threading.Event,
    ) -> None:
        try:
            await asyncio.to_thread(self._scan_thread, job_id, mode, cancel_event)
        except asyncio.CancelledError:
            logger.info("扫描任务被取消 job_id=%s", job_id)
            raise
        except Exception as exc:  # 兜底：工作线程自身意外崩溃时也要标记 failed
            logger.exception("扫描任务异常 job_id=%s", job_id)
            try:
                await asyncio.to_thread(self._mark_failed_sync, job_id, utils.human_error(exc))
            except Exception:
                logger.exception("写入扫描失败状态失败 job_id=%s", job_id)
        finally:
            self._last_scan_finish_ts = time.time()
            if self._job_task is asyncio.current_task():
                self._job_task = None
            if self._active_job_id == job_id:
                self._active_job_id = None
            self._cancel_event = None

    def _mark_failed_sync(self, job_id: int, error: str) -> None:
        with db.transaction() as conn:
            conn.execute(
                """
                UPDATE scan_runs
                SET status='failed', finished_at=?, error=?
                WHERE id=? AND status='running'
                """,
                (utils.now_iso(), utils.safe_text(error, 500) or "扫描失败", job_id),
            )

    # ------------------------------------------------------------------
    # 内部：扫描任务（工作线程侧）
    # ------------------------------------------------------------------

    def _scan_thread(self, job_id: int, mode: str, cancel_event: threading.Event) -> None:
        ctx = _ScanContext()
        started = time.monotonic()
        started_note = utils.now_iso()
        logger.info("开始扫描 job_id=%s mode=%s at %s", job_id, mode, started_note)
        status = RUN_STATUS_COMPLETED
        error: str | None = None
        try:
            self._run_scan(job_id, cancel_event, ctx)
        except _ScanCancelled:
            status = RUN_STATUS_INTERRUPTED
            error = "扫描被中断"
            logger.info("扫描被中断 job_id=%s", job_id)
        except Exception as exc:
            status = RUN_STATUS_FAILED
            error = utils.human_error(exc)
            logger.exception("扫描失败 job_id=%s mode=%s", job_id, mode)
        # 无论成功失败，尽量把已发现的数据落库（短事务）。
        self._safe_flush(job_id, ctx)
        self._finish_run(job_id, status, ctx, error)
        elapsed = time.monotonic() - started
        log = logger.info if status == RUN_STATUS_COMPLETED else logger.warning
        log(
            "扫描结束 job_id=%s status=%s scanned=%s added=%s updated=%s missing=%s 耗时=%.2fs",
            job_id,
            status,
            ctx.scanned,
            ctx.added,
            ctx.updated,
            ctx.missing,
            elapsed,
        )

    def _run_scan(
        self,
        job_id: int,
        cancel_event: threading.Event,
        ctx: _ScanContext,
    ) -> None:
        conn = db.get_conn()
        directories = self._load_scan_directories(conn)
        try:
            global_excludes = list(settings_service.load_settings().get("exclude_dir_names") or [])
        except Exception:
            global_excludes = []
        directory_ids = [dir_id for dir_id, _root, _excludes in directories]
        existing_by_dir, existing_by_path = self._load_existing_movies(conn, directory_ids)
        seen: set[str] = set()
        walk_complete: dict[int, bool] = {dir_id: False for dir_id in directory_ids}

        for dir_id, root, dir_excludes in directories:
            self._check_cancel(cancel_event)
            try:
                if global_excludes or dir_excludes:
                    walker = iter_video_files(
                        root,
                        cancel_event,
                        exclude_names=global_excludes,
                        exclude_relpaths=dir_excludes,
                    )
                else:
                    walker = iter_video_files(root, cancel_event)
                for path, size, mtime in walker:
                    self._check_cancel(cancel_event)
                    key = _path_key(path)
                    if key in seen:
                        # 目录互相包含/重复配置时只处理一次。
                        continue
                    seen.add(key)
                    ctx.scanned += 1
                    ctx.current_path = path
                    filename = os.path.basename(path)
                    existing = existing_by_path.get(key)
                    if existing is None:
                        self._record_new_movie(ctx, dir_id, path, filename, size, mtime)
                    else:
                        self._record_existing_movie(
                            ctx, existing, dir_id, filename, size, mtime
                        )
                    if (
                        ctx.scanned % PROGRESS_BATCH_SIZE == 0
                        or time.monotonic() - ctx.last_progress >= PROGRESS_MIN_INTERVAL
                    ):
                        self._flush_batch(job_id, ctx)
                        ctx.last_progress = time.monotonic()
                walk_complete[dir_id] = True
            except _ScanCancelled:
                raise
            except OSError as exc:
                # 目录不可读/中途消失：跳过该目录的 missing 标记，避免误伤影片。
                logger.warning(
                    "扫描目录失败，跳过该目录的缺失标记 id=%s path=%s: %s",
                    dir_id,
                    root,
                    utils.human_error(exc),
                )

        # 只有完整遍历成功的目录才做 missing 标记。
        for dir_id, root, _excludes in directories:
            if not walk_complete.get(dir_id):
                continue
            for key, row in existing_by_dir.get(dir_id, {}).items():
                if key in seen:
                    continue
                if int(row.get("missing") or 0):
                    continue
                ctx.batch.missing_ids.add(int(row["id"]))
                ctx.missing += 1
            # 目录扫描完成后刷新一次进度（含缺失计数）。
            if ctx.batch.missing_ids:
                self._flush_batch(job_id, ctx)

    @staticmethod
    def _check_cancel(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise _ScanCancelled()

    def _record_new_movie(
        self,
        ctx: _ScanContext,
        dir_id: int,
        path: str,
        filename: str,
        size: int,
        mtime: float,
    ) -> None:
        ctx.batch.new_movies.append((path, int(dir_id), filename, int(size), float(mtime)))
        ctx.added += 1

    def _record_existing_movie(
        self,
        ctx: _ScanContext,
        row: dict[str, Any],
        dir_id: int,
        filename: str,
        size: int,
        mtime: float,
    ) -> None:
        movie_id = int(row["id"])
        changed = int(row.get("size") or 0) != int(size) or (
            abs(float(row.get("mtime") or 0.0) - float(mtime)) > 1e-6
        )
        if changed:
            ctx.batch.changed_movies[movie_id] = (int(dir_id), filename, int(size), float(mtime))
            ctx.batch.screenshot_clear_ids.add(movie_id)
            ctx.batch.enqueue_ids.add(movie_id)
            ctx.updated += 1
            return

        needs_touch = (
            bool(int(row.get("missing") or 0))
            or int(row.get("directory_id") or 0) != int(dir_id)
            or str(row.get("filename") or "") != filename
        )
        if needs_touch:
            ctx.batch.touched_movies[movie_id] = (int(dir_id), filename)
        if str(row.get("screenshot_status") or "") in PENDING_SCREENSHOT_STATUSES:
            ctx.batch.enqueue_ids.add(movie_id)

    def _load_scan_directories(self, conn) -> list[tuple[int, Path, list[str]]]:
        result: list[tuple[int, Path, list[str]]] = []
        rows = conn.execute("SELECT id, path, exclude_paths FROM directories ORDER BY id").fetchall()
        for row in rows:
            dir_id = int(row["id"])
            raw_path = str(row["path"] or "")
            root = utils.validate_directory_db_path(raw_path)
            if root is None:
                logger.warning("跳过不可用的扫描目录 id=%s path=%s", dir_id, raw_path)
                continue
            loaded_excludes = db.json_load(row["exclude_paths"], [])
            excludes = (
                [str(item) for item in loaded_excludes if str(item or "").strip()]
                if isinstance(loaded_excludes, list)
                else []
            )
            result.append((dir_id, root, excludes))
        return result

    def _load_existing_movies(
        self,
        conn,
        directory_ids: list[int],
    ) -> tuple[dict[int, dict[str, dict[str, Any]]], dict[str, dict[str, Any]]]:
        """一次性按目录读出现有影片，建立 path_key -> row 的字典，避免逐文件 SELECT。"""
        columns = (
            "id, path, directory_id, filename, size, mtime, missing, screenshot_status"
        )
        by_dir: dict[int, dict[str, dict[str, Any]]] = {dir_id: {} for dir_id in directory_ids}
        by_path: dict[str, dict[str, Any]] = {}
        if directory_ids:
            for start in range(0, len(directory_ids), 400):
                part = directory_ids[start : start + 400]
                placeholders = ",".join("?" for _ in part)
                rows = conn.execute(
                    f"SELECT {columns} FROM movies WHERE directory_id IN ({placeholders})",
                    tuple(part),
                ).fetchall()
                for raw in rows:
                    data = dict(raw)
                    key = _path_key(str(data["path"]))
                    dir_id = int(data.get("directory_id") or 0)
                    if dir_id in by_dir:
                        by_dir[dir_id][key] = data
                    by_path.setdefault(key, data)
        # 目录被删除后重新添加：旧记录 directory_id 为 NULL，按路径恢复绑定与分类。
        for raw in conn.execute(
            f"SELECT {columns} FROM movies WHERE directory_id IS NULL"
        ).fetchall():
            data = dict(raw)
            key = _path_key(str(data["path"]))
            by_path.setdefault(key, data)
        return by_dir, by_path

    # ------------------------------------------------------------------
    # 内部：批量提交
    # ------------------------------------------------------------------

    def _flush_batch(self, job_id: int, ctx: _ScanContext) -> None:
        batch = ctx.batch
        if not batch.has_data():
            self._write_progress(job_id, ctx)
            return
        stamp = utils.now_iso()
        new_movies = list(batch.new_movies)
        changed = list(batch.changed_movies.items())
        touched = list(batch.touched_movies.items())
        missing_ids = sorted(batch.missing_ids)
        clear_ids = sorted(batch.screenshot_clear_ids)
        enqueue_ids = set(batch.enqueue_ids)
        cache_cleanup: list[int] = []

        with db.transaction() as conn:
            if new_movies:
                before = conn.total_changes
                conn.executemany(
                    _INSERT_MOVIE_SQL,
                    [
                        (path, dir_id, filename, size, mtime, stamp, stamp)
                        for path, dir_id, filename, size, mtime in new_movies
                    ],
                )
                inserted = conn.total_changes - before
                if inserted < len(new_movies):
                    conflicts = len(new_movies) - inserted
                    logger.warning(
                        "扫描发现 %s 个路径已存在但未被预加载，按路径补绑定", conflicts
                    )
                    # 冲突路径没有真正新增影片，修正计数避免进度/统计虚高。
                    ctx.added = max(0, ctx.added - conflicts)
                paths = [item[0] for item in new_movies]
                id_map: dict[str, int] = {}
                status_map: dict[str, str] = {}
                for start in range(0, len(paths), 400):
                    part = paths[start : start + 400]
                    placeholders = ",".join("?" for _ in part)
                    for raw in conn.execute(
                        f"SELECT id, path, screenshot_status FROM movies WHERE path IN ({placeholders})",
                        tuple(part),
                    ).fetchall():
                        id_map[str(raw["path"])] = int(raw["id"])
                        status_map[str(raw["path"])] = str(raw["screenshot_status"] or "")
                # 冲突记录只补绑定，不改分类/截图字段。
                conn.executemany(
                    _ADOPT_MOVIE_SQL,
                    [(dir_id, filename, path) for path, dir_id, filename, _s, _m in new_movies],
                )
                for path, _dir_id, _filename, _size, _mtime in new_movies:
                    movie_id = id_map.get(path)
                    if movie_id is None:
                        logger.warning("新片写入后未能取回 id：%s", path)
                        continue
                    if status_map.get(path) in PENDING_SCREENSHOT_STATUSES:
                        enqueue_ids.add(movie_id)

            if changed:
                conn.executemany(
                    _UPDATE_CHANGED_SQL,
                    [
                        (dir_id, filename, size, mtime, stamp, movie_id)
                        for movie_id, (dir_id, filename, size, mtime) in changed
                    ],
                )
                conn.executemany(
                    "DELETE FROM screenshots WHERE movie_id=?",
                    [(movie_id,) for movie_id, _item in changed],
                )

            if touched:
                conn.executemany(
                    _UPDATE_TOUCHED_SQL,
                    [
                        (dir_id, filename, stamp, movie_id)
                        for movie_id, (dir_id, filename) in touched
                    ],
                )

            if missing_ids:
                conn.executemany(
                    _UPDATE_MISSING_SQL,
                    [(stamp, movie_id) for movie_id in missing_ids],
                )
                # 缺失影片不再排队截图（runner 会跳过，但清掉 queued 更干净）。
                conn.executemany(
                    _DELETE_QUEUED_JOB_SQL,
                    [(movie_id,) for movie_id in missing_ids],
                )

            if enqueue_ids:
                conn.executemany(
                    _INSERT_JOB_SQL,
                    [
                        (movie_id, SCAN_ENQUEUE_PRIORITY, stamp, stamp)
                        for movie_id in sorted(enqueue_ids)
                    ],
                )

            conn.execute(
                _UPDATE_PROGRESS_SQL,
                (
                    ctx.scanned,
                    ctx.added,
                    ctx.updated,
                    ctx.missing,
                    _truncate(ctx.current_path),
                    job_id,
                ),
            )

        batch.reset()
        cache_cleanup = clear_ids
        # 文件删除放在事务外，避免长时间持有写锁。
        for movie_id in cache_cleanup:
            self._clear_screenshot_cache(movie_id)

    def _write_progress(self, job_id: int, ctx: _ScanContext) -> None:
        try:
            with db.transaction() as conn:
                conn.execute(
                    _UPDATE_PROGRESS_SQL,
                    (
                        ctx.scanned,
                        ctx.added,
                        ctx.updated,
                        ctx.missing,
                        _truncate(ctx.current_path),
                        job_id,
                    ),
                )
        except Exception:
            logger.exception("写入扫描进度失败 job_id=%s", job_id)

    def _safe_flush(self, job_id: int, ctx: _ScanContext) -> None:
        try:
            self._flush_batch(job_id, ctx)
        except Exception:
            logger.exception("扫描进度落库失败 job_id=%s", job_id)

    def _finish_run(
        self,
        job_id: int,
        status: str,
        ctx: _ScanContext,
        error: str | None,
    ) -> None:
        try:
            with db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE scan_runs
                    SET status=?, finished_at=?, scanned=?, added=?, updated=?,
                        missing=?, current_path=NULL, error=?
                    WHERE id=?
                    """,
                    (
                        status,
                        utils.now_iso(),
                        ctx.scanned,
                        ctx.added,
                        ctx.updated,
                        ctx.missing,
                        utils.safe_text(error, 500) if error else None,
                        job_id,
                    ),
                )
        except Exception:
            logger.exception("写入扫描完成状态失败 job_id=%s", job_id)

    # ------------------------------------------------------------------
    # 内部：截图缓存安全清理
    # ------------------------------------------------------------------

    def _clear_screenshot_cache(self, movie_id: int) -> None:
        """只清理 SCREENSHOT_DIR/{movie_id} 内的缓存文件，绝不越界删除。"""
        try:
            cache_root = Path(config.SCREENSHOT_DIR)
            target = cache_root / str(int(movie_id))
            if not target.exists() or target.is_symlink():
                return
            if not utils.is_within(target, cache_root):
                logger.warning("拒绝清理截图目录之外的路径：%s", target)
                return
            try:
                entries = list(os.scandir(target))
            except OSError:
                logger.warning("读取截图缓存目录失败：%s", target, exc_info=True)
                return
            for entry in entries:
                try:
                    if entry.is_symlink():
                        os.unlink(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        utils.unlink_regular_file(Path(entry.path), cache_root)
                except (OSError, PermissionError):
                    logger.warning("删除截图缓存文件失败：%s", entry.path)
            with suppress(OSError):
                os.rmdir(target)
        except Exception:
            logger.warning("清理影片截图缓存失败 movie_id=%s", movie_id, exc_info=True)
