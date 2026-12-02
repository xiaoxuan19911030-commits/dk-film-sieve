"""FFmpeg 截图缓存引擎（性能重点）。

设计要点（对应 docs/COMPONENT_CONTRACTS.md 的 ScreenshotManager 契约）：

- 队列持久化在 ``screenshot_jobs``（priority 越小越优先、attempts、not_before），
  启动时把中断的 ``running`` 重置为 ``queued``，并为需要截图的影片补建任务。
- 常驻后台 worker 池（最多 6 个协程），按设置 ``screenshot_concurrency`` 动态放行，
  修改设置后无需重启即可生效（每个 worker 认领任务前读取一次设置）。
- 每部影片的截图合并为少量 FFmpeg 进程：默认每条命令用 3 个 ``-ss`` 输入一次输出 3 张，
  ``-ss`` 位于 ``-i`` 之前做快速定位，不整片解码；已有有效截图复用，只补缺失 index。
- 每完成一批立即写 ``screenshots`` 表并更新 ``movies.screenshot_count/status``，
  让前端轮询可以看到 ``running -> partial -> ready``。
- 缓存目录 ``config.SCREENSHOT_DIR/{movie_id}/{idx}.jpg``，只写应用数据目录。
- 修改截图数量/宽度/质量只影响之后新生成或补齐的截图，不会清理、重建已有截图；
  ``display_size`` 只影响前端展示，完全不参与截图生成。
- 失败保留已有部分结果，有界重试（``config.SCREENSHOT_MAX_ATTEMPTS``、指数退避），
  最终写 ``screenshot_status='failed'`` + ``screenshot_error``，不阻塞队列。
- 容量上限 ``cache_limit_gb``：每完成一部后若超出，按 ``movies.last_viewed_at``
  最旧优先删除截图到上限的 90%，不动影片记录与分类，跳过当前/高优先级任务影片。
- ``clear_movie`` / 容量清理的所有删除都限制在 ``config.SCREENSHOT_DIR`` 内。
- ``stop()`` 取消后台任务并把运行中 job 恢复为 ``queued``；异常边界不会让 worker 退出。

只使用标准库（asyncio / subprocess / sqlite3 / logging），不新增第三方依赖。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import stat as stat_module
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import config, db, hardware, settings_service, utils

logger = logging.getLogger(__name__)

#: 设置里 screenshot_concurrency 的默认上限（实际运行时由 hardware.get_max_concurrency() 动态决定）。
WORKER_POOL_SIZE = 6
#: 队列空/被并发数挡住时的轮询间隔（秒）。小一点让并发设置的调整更快生效。
IDLE_POLL_SECONDS = 0.5
#: 失败重试退避：base * 2^(attempt-1)，封顶。
RETRY_BASE_SECONDS = 2.0
RETRY_MAX_SECONDS = 120.0
#: ffprobe 单次探测超时。
FFPROBE_TIMEOUT_SECONDS = 30.0
#: 设置读取缓存（秒），避免 6 个 worker 每秒重复查库。
SETTINGS_CACHE_SECONDS = 0.5
#: status() 里 DB 缓存统计的缓存时间（秒），避免前端轮询打爆 SQLite。
CACHE_STATS_CACHE_SECONDS = 2.0
#: 排队/运行中任务优先级 <= 该值视为“高优先级”，容量清理时跳过。
PROTECTED_PRIORITY = 1
#: 截图任务默认优先级（契约默认 100）。
DEFAULT_PRIORITY = 100
#: 日志里错误信息最大长度。
MAX_ERROR_LENGTH = 500


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class ScreenshotError(RuntimeError):
    """可重试的截图失败（解码失败、超时、输出无效等）。"""


class ScreenshotPermanentError(ScreenshotError):
    """不可重试的截图失败（源文件丢失、没有视频流、时长无法解析等）。"""


# ---------------------------------------------------------------------------
# 纯函数 / 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProbeResult:
    """ffprobe 探测结果。"""

    duration: float
    width: int
    height: int


@dataclass(frozen=True)
class _ImageInfo:
    path: str
    width: int
    height: int
    size: int


@dataclass
class _Job:
    """一条已被认领（DB 中 status='running'）的截图任务。"""

    movie_id: int
    epoch: int
    attempts: int  # 本次认领前的 attempts（DB 里已 +1）
    priority: int
    filename: str
    path: str
    duration: float | None
    screenshot_status: str
    screenshot_count: int
    screenshot_sig: str | None


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        if isinstance(value, bool):
            raise TypeError
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _to_float(value: Any) -> float:
    try:
        if value in (None, "", "N/A"):
            return 0.0
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    if result != result or result in (float("inf"), float("-inf")):  # NaN / inf
        return 0.0
    return result


def _dedupe_ints(values: Iterable[Any]) -> list[int]:
    seen: set[int] = set()
    result: list[int] = []
    for raw in values or []:
        try:
            if isinstance(raw, bool):
                continue
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _screenshot_suffix(webp_ok: bool | None = None) -> str:
    if webp_ok is False:
        suffix = str(getattr(config, "SCREENSHOT_FALLBACK_SUFFIX", ".jpg") or ".jpg").strip()
    else:
        suffix = str(getattr(config, "SCREENSHOT_SUFFIX", ".webp") or ".webp").strip()
    if not suffix.startswith("."):
        suffix = "." + suffix
    return suffix


def quality_to_qscale(quality: int) -> int:
    """把设置里的 quality 1..10（10 最清晰）映射到 FFmpeg JPEG ``-q:v``（2..31，越小越好）。"""
    value = _clamp_int(quality, 1, 10, 8)
    return int(round(31 - (value - 1) * (29 / 9)))


def quality_to_webp_quality(quality: int) -> int:
    """把设置里的 quality 1..10 映射到 FFmpeg libwebp ``-quality``（35..92）。"""
    value = _clamp_int(quality, 1, 10, 8)
    return int(round(35 + (value - 1) * (57 / 9)))


def plan_timestamps(duration: float, count: int) -> list[float]:
    """在视频时长的 5%～95% 之间均匀取 ``count`` 个时间点（秒）。

    - 首尾分别落 5% / 95%，不会集中在开头；
    - 结果单调递增并限制在 ``[0, duration-0.05]`` 内，避免定位到片尾之外。
    """
    total = _clamp_int(count, 1, 1000, 9)
    length = max(0.0, float(duration or 0.0))
    if length <= 0:
        return [0.0 for _ in range(total)]
    start = length * 0.05
    end = length * 0.95
    if total == 1:
        return [round(start, 3)]
    step = (end - start) / (total - 1)
    last = max(0.0, length - 0.05)
    timestamps: list[float] = []
    for index in range(total):
        value = start + index * step
        timestamps.append(round(min(value, last), 3))
    return timestamps


_SOF_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)


def read_jpeg_size(path: str | os.PathLike[str]) -> tuple[int, int] | None:
    """从 JPEG SOF 头解析宽高，不依赖 Pillow；失败返回 None。"""
    try:
        with open(path, "rb") as handle:
            if handle.read(2) != b"\xff\xd8":
                return None
            while True:
                marker_prefix = handle.read(1)
                if not marker_prefix:
                    return None
                if marker_prefix != b"\xff":
                    continue
                marker_byte = handle.read(1)
                while marker_byte == b"\xff":  # 填充字节
                    marker_byte = handle.read(1)
                if not marker_byte:
                    return None
                marker = marker_byte[0]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    continue
                raw_length = handle.read(2)
                if len(raw_length) < 2:
                    return None
                segment_length = int.from_bytes(raw_length, "big")
                if segment_length < 2:
                    return None
                if marker in _SOF_MARKERS:
                    payload = handle.read(5)
                    if len(payload) < 5:
                        return None
                    height = int.from_bytes(payload[1:3], "big")
                    width = int.from_bytes(payload[3:5], "big")
                    if width <= 0 or height <= 0:
                        return None
                    return width, height
                handle.seek(segment_length - 2, os.SEEK_CUR)
    except (OSError, ValueError):
        return None


def _has_jpeg_header(path: str | os.PathLike[str]) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"\xff\xd8"
    except OSError:
        return False


def _has_webp_header(path: str | os.PathLike[str]) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(12)
            return len(head) == 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    except OSError:
        return False


def read_webp_size(path: str | os.PathLike[str]) -> tuple[int, int] | None:
    """从 WebP RIFF 头解析宽高（支持 VP8X / VP8 / VP8L），不依赖 Pillow。"""
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
        if len(head) < 20 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
            return None
        offset = 12
        while offset + 8 <= len(head):
            chunk_id = head[offset : offset + 4]
            chunk_size = int.from_bytes(head[offset + 4 : offset + 8], "little")
            payload = offset + 8
            if chunk_id == b"VP8X" and payload + 10 <= len(head):
                width = 1 + int.from_bytes(head[payload + 4 : payload + 7], "little")
                height = 1 + int.from_bytes(head[payload + 7 : payload + 10], "little")
                return (width, height) if width > 0 and height > 0 else None
            if chunk_id == b"VP8 " and payload + 10 <= len(head):
                if head[payload + 3 : payload + 6] != b"\x9d\x01\x2a":
                    return None
                width = int.from_bytes(head[payload + 6 : payload + 8], "little") & 0x3FFF
                height = int.from_bytes(head[payload + 8 : payload + 10], "little") & 0x3FFF
                return (width, height) if width > 0 and height > 0 else None
            if chunk_id == b"VP8L" and payload + 5 <= len(head):
                if head[payload] != 0x2F:
                    return None
                b0, b1, b2, b3 = head[payload + 1 : payload + 5]
                bits = b0 | (b1 << 8) | (b2 << 16) | (b3 << 24)
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return (width, height) if width > 0 and height > 0 else None
            # 若第一个 chunk 不是图像帧头（例如少见元数据块），跳过继续扫描
            step = chunk_size + (chunk_size & 1)
            offset = payload + step
        return None
    except (OSError, ValueError):
        return None


def read_image_size(path: str | os.PathLike[str]) -> tuple[int, int] | None:
    """读取 WebP 或 JPEG 截图宽高；不支持或损坏返回 None。"""
    if _has_webp_header(path):
        return read_webp_size(path)
    return read_jpeg_size(path)


def _has_valid_image_header(path: str | os.PathLike[str]) -> bool:
    return _has_jpeg_header(path) or _has_webp_header(path)


def _chunked(items: Sequence[int], size: int) -> Iterator[list[int]]:
    step = max(1, int(size))
    for start in range(0, len(items), step):
        yield list(items[start : start + step])


def _friendly_ffmpeg_error(stderr: bytes | str | None) -> str:
    """把 FFmpeg stderr 压缩成一句可读的中文错误。"""
    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", "replace")
    else:
        text = str(stderr or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "FFmpeg 执行失败（没有输出错误详情）"
    detail = lines[-1][:300]
    return f"FFmpeg 执行失败：{detail}"


# ---------------------------------------------------------------------------
# ScreenshotManager
# ---------------------------------------------------------------------------


class ScreenshotManager:
    """持久化队列 + FFmpeg 批量截图的后台管理器。"""

    def __init__(self) -> None:
        # 事件循环与线程信息（wake 可能从 FastAPI 线程池/同步路由调用）
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread_id: int | None = None
        self._running = False
        self._stopping = False
        self._workers: list[asyncio.Task[Any]] = []
        self._active_count = 0
        self._wake_event: asyncio.Event | None = None

        # 工具路径与可用性
        self._ffmpeg_bin = ""
        self._ffprobe_bin = ""
        self._ffmpeg_ok = False
        self._webp_ok = True
        self._next_tool_check = 0.0
        self._pool_size = max(1, hardware.get_max_concurrency())

        # 设置缓存
        self._settings_cache: dict[str, Any] | None = None
        self._settings_cache_at = 0.0

        # 缓存统计缓存（status 轮询用）
        self._stats_cache: dict[str, Any] | None = None
        self._stats_cache_at = 0.0
        self._cache_bytes_estimate = 0

        # 保护“同一影片同时只有一个任务”以及 clear/retry 与 worker 的竞态
        self._state_lock = threading.RLock()
        self._active_movie_ids: set[int] = set()
        self._epochs: dict[int, int] = {}

        # 可观测状态
        self._started_at: str | None = None
        self._last_error: str | None = None
        self._last_job_seconds: float | None = None

        # 重试参数做成实例属性，测试可调小
        self.retry_base_seconds = RETRY_BASE_SECONDS
        self.retry_max_seconds = RETRY_MAX_SECONDS

    # -- 生命周期 ---------------------------------------------------------

    async def start(self) -> None:
        """恢复上次运行状态并启动后台 worker。"""
        if self._running:
            logger.debug("截图引擎已在运行，忽略重复 start()")
            return
        self._loop = asyncio.get_running_loop()
        self._loop_thread_id = threading.get_ident()
        self._stopping = False
        self._wake_event = asyncio.Event()
        self._settings_cache = None
        self._stats_cache = None
        try:
            Path(config.SCREENSHOT_DIR).mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.exception("创建截图缓存目录失败：%s", config.SCREENSHOT_DIR)
        self._resolve_bins()
        self._ffmpeg_ok = await self._check_tools()
        if not self._ffmpeg_ok:
            self._next_tool_check = time.monotonic() + 5.0
            logger.error(
                "FFmpeg/FFprobe 不可用（%s / %s），截图任务会保持排队直到工具可用",
                self._ffmpeg_bin,
                self._ffprobe_bin,
            )
        try:
            # 短事务（大库也只做一次 INSERT..SELECT），直接执行避免把 DB 连接留在
            # 线程池线程里；启动阶段还没有对外服务，可以接受这几毫秒。
            self._recover_state()
        except Exception:  # 恢复失败不能阻止服务启动
            logger.exception("恢复截图队列失败（后台任务会继续尝试）")
        try:
            self._cache_bytes_estimate = int(
                (await asyncio.to_thread(self._scan_cache_usage)).get("bytes", 0)
            )
        except Exception:
            logger.exception("初始化截图缓存容量统计失败")
        self._pool_size = max(1, hardware.get_max_concurrency())
        self._running = True
        self._started_at = utils.now_iso()
        self._workers = [
            asyncio.create_task(self._worker_loop(slot), name=f"dk-shot-worker-{slot}")
            for slot in range(self._pool_size)
        ]
        logger.info(
            "截图引擎启动：worker=%s，ffmpeg=%s，webp=%s，缓存目录=%s",
            self._pool_size,
            "ok" if self._ffmpeg_ok else "unavailable",
            "ok" if self._webp_ok else "fallback-jpg",
            config.SCREENSHOT_DIR,
        )

    async def stop(self) -> None:
        """取消后台任务，把运行中的 job 恢复为 queued。"""
        if not self._running and not self._workers:
            return
        logger.info("正在停止截图引擎……")
        self._stopping = True
        self._signal_wake()
        tasks = self._workers
        self._workers = []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._running = False
        with self._state_lock:
            self._active_movie_ids.clear()
            self._active_count = 0
        try:
            self._reset_interrupted_jobs()
        except Exception:
            logger.exception("停止截图引擎时恢复 running 任务失败")
        logger.info("截图引擎已停止")

    def wake(self) -> None:
        """唤醒所有等待中的 worker（可从任意线程调用）。"""
        # 路由在设置变更/打开影片后会调用 wake()，顺便让 worker 立即读到新设置，
        # 避免截图参数变化后仍用 0.5 秒内的旧缓存决定是否重建。
        self._invalidate_settings_cache()
        self._signal_wake()

    def _invalidate_settings_cache(self) -> None:
        with self._state_lock:
            self._settings_cache = None
            self._settings_cache_at = 0.0

    # -- 公开队列操作 -----------------------------------------------------

    def enqueue(self, movie_ids: list[int], priority: int = 50) -> int:
        """把影片加入截图队列（已存在任务则提升优先级），返回接受的数量。"""
        ids = _dedupe_ints(movie_ids or [])
        if not ids:
            return 0
        priority_value = _clamp_int(priority, 0, 1_000_000, 50)
        stamp = utils.now_iso()
        queued = 0
        try:
            with self._state_lock:
                conn = db.get_conn()
                placeholders = ",".join("?" for _ in ids)
                existing = {
                    int(row["id"])
                    for row in conn.execute(
                        f"SELECT id FROM movies WHERE missing=0 AND id IN ({placeholders})",
                        ids,
                    ).fetchall()
                }
                if not existing:
                    return 0
                with db.transaction() as tx:
                    for movie_id in ids:
                        if movie_id not in existing:
                            continue
                        tx.execute(
                            """
                            INSERT INTO screenshot_jobs
                                (movie_id, priority, status, attempts, not_before,
                                 created_at, updated_at, error)
                            VALUES (?, ?, 'queued', 0, 0, ?, ?, NULL)
                            ON CONFLICT(movie_id) DO UPDATE SET
                                priority = MIN(screenshot_jobs.priority, excluded.priority),
                                not_before = MIN(screenshot_jobs.not_before, excluded.not_before),
                                updated_at = excluded.updated_at
                            """,
                            (movie_id, priority_value, stamp, stamp),
                        )
                        queued += 1
        except Exception:
            logger.exception("截图任务入队失败：%s", ids[:20])
            return 0
        self._invalidate_stats_cache()
        self._invalidate_settings_cache()
        self._signal_wake()
        return queued

    def retry(self, movie_id: int) -> bool:
        """用户手动重试失败影片；返回是否成功入队。"""
        try:
            movie = int(movie_id)
        except (TypeError, ValueError):
            return False
        if movie <= 0:
            return False
        stamp = utils.now_iso()
        try:
            self._bump_epoch(movie)
            with self._state_lock:
                row = db.get_conn().execute(
                    "SELECT id FROM movies WHERE id=? AND missing=0", (movie,)
                ).fetchone()
                if row is None:
                    return False
                with db.transaction() as tx:
                    tx.execute(
                        "DELETE FROM screenshot_jobs WHERE movie_id=?", (movie,)
                    )
                    tx.execute(
                        """
                        INSERT INTO screenshot_jobs
                            (movie_id, priority, status, attempts, not_before,
                             created_at, updated_at, error)
                        VALUES (?, 0, 'queued', 0, 0, ?, ?, NULL)
                        """,
                        (movie, stamp, stamp),
                    )
                    tx.execute(
                        """
                        UPDATE movies SET
                            screenshot_status = CASE
                                WHEN screenshot_count > 0 THEN 'partial' ELSE 'pending' END,
                            screenshot_error = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (stamp, movie),
                    )
        except Exception:
            logger.exception("重试截图失败：movie_id=%s", movie_id)
            return False
        self._invalidate_stats_cache()
        self._invalidate_settings_cache()
        self._signal_wake()
        return True

    def bump_priorities(self, movie_ids: list[int], priority: int = 0) -> None:
        """提升影片截图优先级；对 pending/partial 且无任务的影片补建任务。"""
        ids = _dedupe_ints(movie_ids or [])
        if not ids:
            return
        priority_value = _clamp_int(priority, 0, 1_000_000, 0)
        stamp = utils.now_iso()
        try:
            with self._state_lock:
                with db.transaction() as tx:
                    for movie_id in ids:
                        updated = tx.execute(
                            """
                            UPDATE screenshot_jobs
                            SET priority = ?, updated_at = ?
                            WHERE movie_id = ? AND status = 'queued'
                            """,
                            (priority_value, stamp, movie_id),
                        ).rowcount
                        if updated:
                            continue
                        target = tx.execute(
                            """
                            SELECT m.id FROM movies m
                            WHERE m.id = ? AND m.missing = 0
                              AND m.screenshot_status IN ('pending', 'partial')
                              AND NOT EXISTS (
                                  SELECT 1 FROM screenshot_jobs j WHERE j.movie_id = m.id
                              )
                            """,
                            (movie_id,),
                        ).fetchone()
                        if target is not None:
                            tx.execute(
                                """
                                INSERT INTO screenshot_jobs
                                    (movie_id, priority, status, attempts, not_before,
                                     created_at, updated_at, error)
                                VALUES (?, ?, 'queued', 0, 0, ?, ?, NULL)
                                """,
                                (movie_id, priority_value, stamp, stamp),
                            )
        except Exception:
            logger.exception("提升截图优先级失败：%s", ids[:20])
            return
        self._invalidate_stats_cache()
        self._invalidate_settings_cache()
        self._signal_wake()

    def clear_movie(self, movie_id: int, queue_again: bool = False) -> dict[str, int]:
        """清理单部影片的截图缓存与 DB 记录，重置截图状态。

        返回 ``{"deleted_images": N, "deleted_movies": M}``（与 /api/cache/clear 一致）。
        删除范围严格限制在 ``config.SCREENSHOT_DIR/{movie_id}`` 内。
        """
        try:
            movie = int(movie_id)
        except (TypeError, ValueError):
            return {"deleted_images": 0, "deleted_movies": 0}
        if movie <= 0:
            return {"deleted_images": 0, "deleted_movies": 0}
        stamp = utils.now_iso()
        self._bump_epoch(movie)
        try:
            with self._state_lock:
                with db.transaction() as tx:
                    tx.execute(
                        "DELETE FROM screenshot_jobs WHERE movie_id=?", (movie,)
                    )
                    tx.execute(
                        """
                        UPDATE movies SET
                            screenshot_status = 'pending',
                            screenshot_count = 0,
                            screenshot_error = NULL,
                            screenshot_sig = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (stamp, movie),
                    )
                    exists = tx.execute(
                        "SELECT 1 FROM movies WHERE id = ?", (movie,)
                    ).fetchone()
                    if queue_again and exists is not None:
                        tx.execute(
                            """
                            INSERT INTO screenshot_jobs
                                (movie_id, priority, status, attempts, not_before,
                                 created_at, updated_at, error)
                            VALUES (?, 0, 'queued', 0, 0, ?, ?, NULL)
                            """,
                            (movie, stamp, stamp),
                        )
        finally:
            purged = self._purge_movie_cache(movie, reset_state=False)
        self._invalidate_stats_cache()
        self._invalidate_settings_cache()
        if queue_again:
            self._signal_wake()
        return {
            "deleted_images": int(purged.get("deleted_images", 0)),
            "deleted_movies": int(purged.get("deleted_movies", 0)),
        }

    # -- 缓存维护（供 /api/cache 路由使用） -------------------------------

    def cache_stats(self, include_dir: bool = False) -> dict[str, Any]:
        """实时统计截图缓存（扫描缓存目录，返回 Stats.cache 的 4 个字段）。"""
        try:
            usage = self._scan_cache_usage()
            limit = self._cache_limit_bytes()
            stats: dict[str, Any] = {
                "images": int(usage["images"]),
                "movies": int(usage["movies"]),
                "bytes": int(usage["bytes"]),
                "limit_bytes": int(limit),
            }
        except Exception:
            logger.exception("统计截图缓存失败")
            stats = {"images": 0, "movies": 0, "bytes": 0, "limit_bytes": 0}
        if include_dir:
            default_dir = config.default_screenshot_dir()
            current_dir = Path(config.SCREENSHOT_DIR).resolve(strict=False)
            stats["screenshot_dir"] = str(current_dir)
            stats["default_screenshot_dir"] = str(default_dir)
            stats["is_custom_dir"] = utils.realpath(current_dir) != utils.realpath(default_dir)
        return stats

    def cleanup_cache(self) -> dict[str, int]:
        """立即按容量上限清理截图缓存；返回删除数量。"""
        try:
            limit = self._cache_limit_bytes()
            if limit <= 0:
                return {"deleted_images": 0, "deleted_movies": 0}
            result = self._cleanup_over_limit(limit, set())
            return {
                "deleted_images": int(result.get("deleted_images", 0)),
                "deleted_movies": int(result.get("deleted_movies", 0)),
            }
        except Exception:
            logger.exception("立即清理截图缓存失败")
            return {"deleted_images": 0, "deleted_movies": 0}

    def clear_cache(self, movie_id: int | None = None) -> dict[str, int]:
        """清空全部缓存（movie_id=None）或指定影片的缓存。"""
        if movie_id is not None:
            try:
                return self.clear_movie(int(movie_id), queue_again=False)
            except (TypeError, ValueError):
                return {"deleted_images": 0, "deleted_movies": 0}
        deleted_images = 0
        deleted_movies = 0
        try:
            root = self._screenshot_root()
            ids: set[int] = set()
            try:
                for row in db.get_conn().execute(
                    "SELECT DISTINCT movie_id FROM screenshots"
                ).fetchall():
                    ids.add(int(row["movie_id"]))
            except Exception:
                logger.exception("读取截图记录失败")
            try:
                if root.is_dir():
                    for entry in os.scandir(root):
                        try:
                            if (
                                entry.is_dir(follow_symlinks=False)
                                and entry.name.isdigit()
                            ):
                                ids.add(int(entry.name))
                        except OSError:
                            continue
            except OSError:
                logger.exception("扫描截图缓存目录失败")
            ids.update(self._active_snapshot())
            for current in sorted(ids):
                self._bump_epoch(current)
                purged = self._purge_movie_cache(current, reset_state=True)
                deleted_images += int(purged.get("deleted_images", 0))
                deleted_movies += int(purged.get("deleted_movies", 0))
        except Exception:
            logger.exception("清空截图缓存失败")
        self._invalidate_stats_cache()
        return {"deleted_images": deleted_images, "deleted_movies": deleted_movies}

    # -- 状态 -------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """返回截图引擎状态，给路由/健康检查使用，绝不抛异常。"""
        max_concurrency = max(1, int(self._pool_size or hardware.get_max_concurrency()))
        try:
            settings = self._load_settings()
            concurrency = _clamp_int(
                settings.get("screenshot_concurrency"), 1, max_concurrency, 2
            )
            conn = db.get_conn()
            queued = int(
                conn.execute(
                    "SELECT COUNT(*) FROM screenshot_jobs WHERE status='queued'"
                ).fetchone()[0]
            )
            running_jobs = int(
                conn.execute(
                    "SELECT COUNT(*) FROM screenshot_jobs WHERE status='running'"
                ).fetchone()[0]
            )
            cache = self._db_cache_stats()
            cache["limit_bytes"] = self._cache_limit_bytes(settings)
            return {
                "running": bool(self._running),
                "paused": bool(settings.get("screenshots_paused", False)),
                "ffmpeg_ok": bool(self._ffmpeg_ok),
                "webp_supported": bool(self._webp_ok),
                "concurrency": concurrency,
                "max_concurrency": max_concurrency,
                "active": int(self._active_count),
                "active_movie_ids": self._active_snapshot(),
                "queued": queued,
                "running_jobs": running_jobs,
                "workers": len(self._workers),
                "screenshot_dir": str(config.SCREENSHOT_DIR),
                "cache": cache,
                "started_at": self._started_at,
                "last_error": self._last_error,
                "last_job_seconds": self._last_job_seconds,
            }
        except Exception:
            logger.exception("读取截图引擎状态失败")
            return {
                "running": bool(self._running),
                "paused": False,
                "ffmpeg_ok": bool(self._ffmpeg_ok),
                "webp_supported": bool(self._webp_ok),
                "concurrency": 1,
                "max_concurrency": max_concurrency,
                "active": int(self._active_count),
                "active_movie_ids": self._active_snapshot(),
                "queued": 0,
                "running_jobs": 0,
                "workers": len(self._workers),
                "screenshot_dir": str(config.SCREENSHOT_DIR),
                "cache": {"images": 0, "movies": 0, "bytes": 0, "limit_bytes": 0},
                "started_at": self._started_at,
                "last_error": self._last_error,
                "last_job_seconds": self._last_job_seconds,
            }

    # ------------------------------------------------------------------
    # 启动恢复
    # ------------------------------------------------------------------

    def _recover_state(self) -> None:
        """把中断的任务恢复为 queued，并为需要截图的影片补建任务。"""
        stamp = utils.now_iso()
        with self._state_lock:
            with db.transaction() as tx:
                # 影片已被外部删除/标记 missing 的任务没有意义
                tx.execute(
                    """
                    DELETE FROM screenshot_jobs WHERE movie_id IN
                        (SELECT id FROM movies WHERE missing = 1)
                    """
                )
                queued_reset = tx.execute(
                    """
                    UPDATE screenshot_jobs SET status = 'queued', updated_at = ?
                    WHERE status = 'running'
                    """,
                    (stamp,),
                ).rowcount
                status_reset = tx.execute(
                    """
                    UPDATE movies SET
                        screenshot_status = CASE
                            WHEN screenshot_count > 0 THEN 'partial' ELSE 'pending' END,
                        updated_at = ?
                    WHERE screenshot_status = 'running'
                    """,
                    (stamp,),
                ).rowcount
                added = tx.execute(
                    """
                    INSERT INTO screenshot_jobs
                        (movie_id, priority, status, attempts, not_before,
                         created_at, updated_at, error)
                    SELECT m.id, 100, 'queued', 0, 0, ?, ?, NULL
                    FROM movies m
                    WHERE m.missing = 0
                      AND m.screenshot_status IN ('pending', 'partial')
                      AND NOT EXISTS (
                          SELECT 1 FROM screenshot_jobs j WHERE j.movie_id = m.id
                      )
                    """,
                    (stamp, stamp),
                ).rowcount
        logger.info(
            "截图队列恢复：running->queued=%s，running 影片状态重置=%s，补建任务=%s",
            queued_reset,
            status_reset,
            added,
        )

    def _reset_interrupted_jobs(self) -> None:
        """stop() 兜底：确保没有遗留在 running 的 job/影片状态。"""
        stamp = utils.now_iso()
        with self._state_lock:
            with db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE screenshot_jobs SET status = 'queued', updated_at = ?
                    WHERE status = 'running'
                    """,
                    (stamp,),
                )
                tx.execute(
                    """
                    UPDATE movies SET
                        screenshot_status = CASE
                            WHEN screenshot_count > 0 THEN 'partial' ELSE 'pending' END,
                        updated_at = ?
                    WHERE screenshot_status = 'running'
                    """,
                    (stamp,),
                )

    # ------------------------------------------------------------------
    # worker 池
    # ------------------------------------------------------------------

    async def _worker_loop(self, slot: int) -> None:
        """常驻 worker：按当前并发设置决定是否认领任务；异常不退出。"""
        while True:
            try:
                settings = self._load_settings()
                if settings.get("screenshots_paused"):
                    await self._wait_for_work(IDLE_POLL_SECONDS)
                    continue
                if not await self._ensure_tools():
                    await self._wait_for_work(2.0)
                    continue
                max_pool = max(1, int(self._pool_size or WORKER_POOL_SIZE))
                limit = _clamp_int(
                    settings.get("screenshot_concurrency"),
                    1,
                    max_pool,
                    2,
                )
                if self._active_count >= limit:
                    await self._wait_for_work(IDLE_POLL_SECONDS)
                    continue
                job = self._claim_next_job()
                if job is None:
                    await self._wait_for_work(IDLE_POLL_SECONDS)
                    continue
                self._active_count += 1
                try:
                    await self._process_job(job)
                finally:
                    self._active_count = max(0, self._active_count - 1)
                    # 空出一个并发槽，尽量立刻唤醒其它等待的 worker
                    self._signal_wake()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("截图 worker(slot=%s) 异常，2 秒后继续", slot)
                try:
                    await asyncio.sleep(2.0)
                except asyncio.CancelledError:
                    raise

    async def _ensure_tools(self) -> bool:
        if self._ffmpeg_ok:
            return True
        now = time.monotonic()
        if now < self._next_tool_check:
            return False
        self._next_tool_check = now + 5.0
        self._ffmpeg_ok = await self._check_tools()
        if self._ffmpeg_ok:
            logger.info("FFmpeg/FFprobe 已可用，截图队列恢复处理")
        return self._ffmpeg_ok

    async def _wait_for_work(self, timeout: float) -> None:
        event = self._wake_event
        if event is None:
            await asyncio.sleep(timeout)
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=max(0.05, timeout))
        except asyncio.TimeoutError:
            pass
        finally:
            event.clear()

    def _signal_wake(self) -> None:
        event = self._wake_event
        if event is None:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            if self._loop_thread_id == threading.get_ident():
                event.set()
            else:
                loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # 事件循环已关闭（停机阶段），忽略
            pass

    def _claim_next_job(self) -> _Job | None:
        """原子认领一个到期任务；同一影片不会同时被两个 worker 处理。"""
        with self._state_lock:
            active = tuple(sorted(self._active_movie_ids))
            now = utils.now_ts()
            conn = db.get_conn()
            sql = """
                SELECT j.movie_id, j.priority, j.attempts
                FROM screenshot_jobs j
                JOIN movies m ON m.id = j.movie_id
                WHERE j.status = 'queued'
                  AND j.not_before <= ?
                  AND m.missing = 0
            """
            params: list[Any] = [now]
            if active:
                sql += " AND j.movie_id NOT IN (%s)" % ",".join("?" for _ in active)
                params.extend(active)
            sql += " ORDER BY j.priority ASC, j.movie_id ASC LIMIT 1"
            row = conn.execute(sql, params).fetchone()
            if row is None:
                return None
            movie_id = int(row["movie_id"])
            stamp = utils.now_iso()
            with db.transaction() as tx:
                changed = tx.execute(
                    """
                    UPDATE screenshot_jobs
                    SET status = 'running', attempts = attempts + 1, updated_at = ?
                    WHERE movie_id = ? AND status = 'queued'
                    """,
                    (stamp, movie_id),
                ).rowcount
                if changed != 1:
                    return None
                movie = tx.execute(
                    """
                    SELECT id, path, filename, duration, screenshot_status,
                           screenshot_count, screenshot_sig
                    FROM movies WHERE id = ? AND missing = 0
                    """,
                    (movie_id,),
                ).fetchone()
                if movie is None:
                    tx.execute(
                        "DELETE FROM screenshot_jobs WHERE movie_id = ?", (movie_id,)
                    )
                    return None
            self._active_movie_ids.add(movie_id)
            epoch = self._epochs.get(movie_id, 0)
            return _Job(
                movie_id=movie_id,
                epoch=epoch,
                attempts=int(row["attempts"]),
                priority=int(row["priority"]),
                filename=str(movie["filename"] or ""),
                path=str(movie["path"] or ""),
                duration=(
                    float(movie["duration"]) if movie["duration"] is not None else None
                ),
                screenshot_status=str(movie["screenshot_status"] or "pending"),
                screenshot_count=int(movie["screenshot_count"] or 0),
                screenshot_sig=(
                    str(movie["screenshot_sig"])
                    if movie["screenshot_sig"] is not None
                    else None
                ),
            )

    async def _process_job(self, job: _Job) -> None:
        started = time.perf_counter()
        try:
            await self._run_job(job)
        except asyncio.CancelledError:
            logger.info(
                "截图任务被取消，恢复排队：movie_id=%s（%s）",
                job.movie_id,
                job.filename,
            )
            self._handle_cancel(job)
            raise
        except ScreenshotPermanentError as exc:
            message = utils.human_error(exc)
            logger.error(
                "截图失败（不可重试）：movie_id=%s（%s）：%s",
                job.movie_id,
                job.filename,
                message,
            )
            self._handle_final_failure(job, message)
        except ScreenshotError as exc:
            message = utils.human_error(exc)
            self._handle_retryable_failure(job, message)
        except Exception as exc:  # 任何意外都不能让 worker 退出
            message = f"截图任务异常：{utils.human_error(exc)}"
            logger.exception(
                "截图任务异常：movie_id=%s（%s）", job.movie_id, job.filename
            )
            self._handle_retryable_failure(job, message)
        finally:
            self._last_job_seconds = round(time.perf_counter() - started, 3)
            try:
                self._cleanup_temp_files(job.movie_id)
            except Exception:
                logger.exception("清理截图临时文件失败：movie_id=%s", job.movie_id)
            with self._state_lock:
                self._active_movie_ids.discard(job.movie_id)

    # ------------------------------------------------------------------
    # 单部影片的截图流程
    # ------------------------------------------------------------------

    async def _run_job(self, job: _Job) -> bool:
        """执行一部影片的截图；返回 False 表示任务被清理/重试打断而主动放弃。"""
        movie_id = job.movie_id
        settings = self._load_settings()
        count = _clamp_int(settings.get("screenshot_count"), 3, 50, 9)
        quality = _clamp_int(settings.get("screenshot_quality"), 1, 10, 8)
        fmt = "webp" if self._webp_ok else "jpg"
        signature = settings_service.screenshot_signature(settings, fmt=fmt)

        # 1) 源文件安全校验：只允许读取 MEDIA_ROOT 内的常规文件
        source = Path(job.path)
        try:
            if not source.is_absolute():
                raise ScreenshotPermanentError("影片路径不是绝对路径")
            if source.is_symlink():
                raise ScreenshotPermanentError("拒绝读取符号链接影片")
            if not source.is_file():
                raise ScreenshotPermanentError(f"源文件不存在或不是常规文件：{job.path}")
            if not utils.is_allowed_media_path(Path(utils.realpath(source))):
                raise ScreenshotPermanentError("源文件超出允许的媒体目录范围")
        except OSError as exc:
            raise ScreenshotPermanentError(f"无法访问源文件：{exc}") from exc

        # 2) 旧截图始终复用；设置变化不会清理或重生成已有图片。
        #    只有仍缺图的影片才会在下面补齐缺失 index。

        # 3) ffprobe 探测 duration 与源尺寸，并写回 movies.duration
        try:
            probe = await self._probe_media(source)
            duration = probe.duration
        except ScreenshotPermanentError:
            raise
        except ScreenshotError as exc:
            fallback = float(job.duration or 0.0)
            if fallback > 0:
                logger.warning(
                    "ffprobe 探测失败，沿用数据库时长 %.1fs：movie_id=%s（%s）",
                    fallback,
                    movie_id,
                    exc,
                )
                duration = fallback
            else:
                raise ScreenshotPermanentError(
                    f"无法获取视频时长：{utils.human_error(exc)}"
                ) from exc
        if duration <= 0:
            raise ScreenshotPermanentError("视频时长无效，无法生成截图")
        if job.duration is None or abs(float(job.duration or 0.0) - duration) > 0.5:
            stamp = utils.now_iso()
            if not self._write_if_current(
                movie_id,
                job.epoch,
                lambda tx: tx.execute(
                    "UPDATE movies SET duration=?, updated_at=? WHERE id=?",
                    (round(duration, 3), stamp, movie_id),
                ),
            ):
                return self._abort_stale(movie_id)

        # 4) 复用已有有效截图（含旧 .jpg 和新 .webp），只补缺失 index
        existing = self._load_valid_screenshots(movie_id, count)
        self._cleanup_orphan_images(
            movie_id, {info.path for info in existing.values()}
        )
        missing = [index for index in range(count) if index not in existing]
        stamp = utils.now_iso()
        if not self._write_if_current(
            movie_id,
            job.epoch,
            lambda tx: tx.execute(
                """
                UPDATE movies SET
                    screenshot_status = 'running',
                    screenshot_count = ?,
                    screenshot_error = NULL,
                    screenshot_sig = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (len(existing), signature, stamp, movie_id),
            ),
        ):
            return self._abort_stale(movie_id)

        if not missing:
            logger.info(
                "复用全部有效截图：movie_id=%s（%s 张）", movie_id, len(existing)
            )
            # 旧截图超过当前设置数量也原样保留，实际张数按已有有效截图计。
            return await self._finish_ready(
                job, len(existing), signature, duration, reused=len(existing)
            )

        # 5) 批量生成缺失截图，每批立即落库（渐进显示）
        timestamps = plan_timestamps(duration, count)
        chunk_size = self._chunk_size()
        valid: dict[int, _ImageInfo] = dict(existing)
        errors: list[str] = []
        for chunk_indices in _chunked(missing, chunk_size):
            if self._epoch_stale(movie_id, job.epoch):
                return self._abort_stale(movie_id)
            generated, chunk_errors = await self._render_chunk(
                movie_id, source, chunk_indices, timestamps, 0, quality
            )
            if chunk_errors:
                errors.extend(chunk_errors)
            if self._epoch_stale(movie_id, job.epoch):
                return self._abort_stale(movie_id)
            total = len(valid) + len(generated)
            status = "ready" if total >= count else "partial"
            batch_stamp = utils.now_iso()

            def persist(
                tx: sqlite3.Connection,
                _generated: dict[int, _ImageInfo] = generated,
                _total: int = total,
                _status: str = status,
                _stamp: str = batch_stamp,
            ) -> None:
                for index, info in sorted(_generated.items()):
                    tx.execute(
                        """
                        INSERT INTO screenshots
                            (movie_id, idx, path, width, height, bytes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(movie_id, idx) DO UPDATE SET
                            path = excluded.path,
                            width = excluded.width,
                            height = excluded.height,
                            bytes = excluded.bytes,
                            created_at = excluded.created_at
                        """,
                        (
                            movie_id,
                            index,
                            info.path,
                            info.width,
                            info.height,
                            info.size,
                            _stamp,
                        ),
                    )
                tx.execute(
                    """
                    UPDATE movies SET
                        screenshot_count = ?,
                        screenshot_status = ?,
                        screenshot_error = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (_total, _status, _stamp, movie_id),
                )

            if not self._write_if_current(movie_id, job.epoch, persist):
                return self._abort_stale(movie_id)
            valid.update(generated)
            if generated:
                # 容量统计估算值随写盘增长；真正超限时再全盘扫描校正
                self._cache_bytes_estimate = int(self._cache_bytes_estimate) + sum(
                    info.size for info in generated.values()
                )
            logger.debug("截图进度：movie_id=%s %s/%s", movie_id, len(valid), count)

        remaining = [index for index in range(count) if index not in valid]
        if remaining:
            detail = errors[-1] if errors else "FFmpeg 未生成有效图片"
            raise ScreenshotError(
                f"截图生成失败：已有 {len(valid)}/{count} 张，"
                f"缺少 {len(remaining)} 张（{detail}）"
            )
        return await self._finish_ready(
            job, len(valid), signature, duration, reused=len(existing)
        )

    async def _finish_ready(
        self,
        job: _Job,
        count: int,
        signature: str,
        duration: float,
        reused: int,
    ) -> bool:
        movie_id = job.movie_id
        stamp = utils.now_iso()

        def finish(tx: sqlite3.Connection) -> None:
            tx.execute(
                """
                UPDATE movies SET
                    screenshot_status = 'ready',
                    screenshot_count = ?,
                    screenshot_error = NULL,
                    screenshot_sig = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (count, signature, stamp, movie_id),
            )
            tx.execute("DELETE FROM screenshot_jobs WHERE movie_id = ?", (movie_id,))

        if not self._write_if_current(movie_id, job.epoch, finish):
            return self._abort_stale(movie_id)
        self._last_error = None
        logger.info(
            "截图完成：movie_id=%s（%s）张数=%s 复用=%s 时长=%.1fs",
            movie_id,
            job.filename,
            count,
            reused,
            duration,
        )
        try:
            self._enforce_cache_limit(skip_movie_ids={movie_id})
        except Exception:
            logger.exception("截图缓存容量检查失败（不影响截图结果）")
        return True

    # ------------------------------------------------------------------
    # 失败处理
    # ------------------------------------------------------------------

    def _handle_cancel(self, job: _Job) -> None:
        """取消（进程退出/停止）时把任务恢复为 queued，保留已生成部分。"""
        stamp = utils.now_iso()
        try:
            with self._state_lock:
                if self._epochs.get(job.movie_id, 0) != job.epoch:
                    return
                with db.transaction() as tx:
                    tx.execute(
                        """
                        UPDATE screenshot_jobs
                        SET status = 'queued', attempts = ?, updated_at = ?
                        WHERE movie_id = ? AND status = 'running'
                        """,
                        (job.attempts, stamp, job.movie_id),
                    )
                    tx.execute(
                        """
                        UPDATE movies SET
                            screenshot_status = CASE
                                WHEN screenshot_count > 0 THEN 'partial'
                                ELSE 'pending' END,
                            updated_at = ?
                        WHERE id = ? AND screenshot_status = 'running'
                        """,
                        (stamp, job.movie_id),
                    )
        except Exception:
            logger.exception("恢复被取消的截图任务失败：movie_id=%s", job.movie_id)
        finally:
            self._invalidate_stats_cache()

    def _handle_retryable_failure(self, job: _Job, message: str) -> None:
        attempts_now = job.attempts + 1
        max_attempts = max(1, int(getattr(config, "SCREENSHOT_MAX_ATTEMPTS", 3) or 1))
        message = (message or "截图失败")[:MAX_ERROR_LENGTH]
        if attempts_now >= max_attempts:
            self._handle_final_failure(job, message)
            return
        delay = self._retry_delay(attempts_now)
        not_before = utils.now_ts() + delay
        stamp = utils.now_iso()
        try:
            with self._state_lock:
                if self._epochs.get(job.movie_id, 0) != job.epoch:
                    return
                with db.transaction() as tx:
                    changed = tx.execute(
                        """
                        UPDATE screenshot_jobs SET
                            status = 'queued',
                            attempts = ?,
                            not_before = ?,
                            error = ?,
                            updated_at = ?
                        WHERE movie_id = ? AND status = 'running'
                        """,
                        (attempts_now, not_before, message, stamp, job.movie_id),
                    ).rowcount
                    if changed:
                        tx.execute(
                            """
                            UPDATE movies SET
                                screenshot_status = CASE
                                    WHEN screenshot_count > 0 THEN 'partial'
                                    ELSE 'pending' END,
                                screenshot_error = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (message, stamp, job.movie_id),
                        )
        except Exception:
            logger.exception("记录截图重试失败：movie_id=%s", job.movie_id)
            return
        self._last_error = message
        self._invalidate_stats_cache()
        logger.warning(
            "截图第 %s/%s 次失败，%.2f 秒后重试：movie_id=%s（%s）：%s",
            attempts_now,
            max_attempts,
            delay,
            job.movie_id,
            job.filename,
            message,
        )

    def _handle_final_failure(self, job: _Job, message: str) -> None:
        message = (message or "截图失败")[:MAX_ERROR_LENGTH]
        stamp = utils.now_iso()
        try:
            with self._state_lock:
                if self._epochs.get(job.movie_id, 0) != job.epoch:
                    return
                with db.transaction() as tx:
                    tx.execute(
                        "DELETE FROM screenshot_jobs WHERE movie_id = ?", (job.movie_id,)
                    )
                    tx.execute(
                        """
                        UPDATE movies SET
                            screenshot_status = 'failed',
                            screenshot_error = ?,
                            screenshot_count = (
                                SELECT COUNT(*) FROM screenshots
                                WHERE movie_id = movies.id
                            ),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (message, stamp, job.movie_id),
                    )
        except Exception:
            logger.exception("记录截图最终失败失败：movie_id=%s", job.movie_id)
            return
        self._last_error = message
        self._invalidate_stats_cache()
        logger.error(
            "截图最终失败：movie_id=%s（%s）：%s",
            job.movie_id,
            job.filename,
            message,
        )

    def _retry_delay(self, attempts: int) -> float:
        base = max(0.05, float(self.retry_base_seconds))
        ceiling = max(base, float(self.retry_max_seconds))
        value = base * (2 ** max(0, int(attempts) - 1))
        return round(min(ceiling, value), 3)

    def _abort_stale(self, movie_id: int) -> bool:
        """任务执行期间被 clear/retry 打断：丢弃本次结果，不覆盖新状态。"""
        logger.info("截图任务已被清理或重新排队，放弃本次结果：movie_id=%s", movie_id)
        try:
            self._purge_movie_cache(movie_id, reset_state=False)
        except Exception:
            logger.exception("清理被放弃的截图失败：movie_id=%s", movie_id)
        return False

    # ------------------------------------------------------------------
    # FFmpeg / FFprobe
    # ------------------------------------------------------------------

    def _resolve_bins(self) -> None:
        self._ffmpeg_bin = self._resolve_bin(
            getattr(config, "FFMPEG_BIN", "ffmpeg"), "ffmpeg"
        )
        self._ffprobe_bin = self._resolve_bin(
            getattr(config, "FFPROBE_BIN", "ffprobe"), "ffprobe"
        )

    @staticmethod
    def _resolve_bin(configured: str, fallback: str) -> str:
        raw = str(configured or "").strip() or fallback
        path = Path(raw)
        if path.is_absolute():
            return raw
        found = shutil.which(raw)
        return found or raw

    async def _check_tools(self) -> bool:
        ok = True
        for binary, label in (
            (self._ffmpeg_bin, "ffmpeg"),
            (self._ffprobe_bin, "ffprobe"),
        ):
            try:
                code, _out, _err = await self._run_process(
                    [binary, "-version"], 10.0, f"{label} 检查"
                )
            except (FileNotFoundError, OSError) as exc:
                logger.error("未找到 %s：%s", label, exc)
                ok = False
                continue
            except ScreenshotError as exc:
                logger.error("%s 检查失败：%s", label, exc)
                ok = False
                continue
            if code != 0:
                logger.error("%s 检查失败（退出码 %s）", label, code)
                ok = False
        if ok:
            self._webp_ok = await self._detect_webp_support()
        else:
            self._webp_ok = False
        return ok

    async def _detect_webp_support(self) -> bool:
        try:
            code, stdout, _stderr = await self._run_process(
                [self._ffmpeg_bin, "-hide_banner", "-encoders"],
                10.0,
                "ffmpeg 编码器检查",
            )
            if code == 0 and b"libwebp" in stdout:
                return True
        except (FileNotFoundError, OSError, ScreenshotError):
            pass
        logger.warning("当前 FFmpeg 不含 libwebp 编码器，新截图将回退为原片分辨率 JPEG")
        return False

    async def _probe_media(self, source: Path) -> ProbeResult:
        args = [
            self._ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-select_streams",
            "v:0",
            str(source),
        ]
        try:
            code, stdout, stderr = await self._run_process(
                args, FFPROBE_TIMEOUT_SECONDS, "ffprobe 探测"
            )
        except FileNotFoundError as exc:
            raise ScreenshotPermanentError("未找到 ffprobe，请检查 FFmpeg 安装") from exc
        if code != 0:
            raise ScreenshotError(f"ffprobe 读取失败：{_friendly_ffmpeg_error(stderr)}")
        try:
            payload = json.loads(stdout.decode("utf-8", "replace") or "{}")
        except ValueError as exc:
            raise ScreenshotError("ffprobe 输出无法解析") from exc
        streams = payload.get("streams") or []
        if not streams:
            raise ScreenshotPermanentError("文件中没有可用的视频流")
        stream = streams[0] or {}
        container = payload.get("format") or {}
        duration = _to_float(container.get("duration")) or _to_float(
            stream.get("duration")
        )
        width = _clamp_int(stream.get("width"), 0, 100000, 0)
        height = _clamp_int(stream.get("height"), 0, 100000, 0)
        if duration <= 0:
            raise ScreenshotPermanentError("无法解析视频时长")
        if width <= 0 or height <= 0:
            raise ScreenshotPermanentError("无法解析视频分辨率")
        return ProbeResult(duration=round(duration, 3), width=width, height=height)

    async def _render_chunk(
        self,
        movie_id: int,
        source: Path,
        indices: Sequence[int],
        timestamps: Sequence[float],
        width: int,
        quality: int,
    ) -> tuple[dict[int, _ImageInfo], list[str]]:
        """生成一批截图：优先单进程批量输出，失败/缺图时逐张补救。"""
        results: dict[int, _ImageInfo] = {}
        errors: list[str] = []
        batch = list(indices)
        if not batch:
            return results, errors
        if len(batch) > 1:
            try:
                results.update(
                    await self._render_command(
                        movie_id, source, batch, timestamps, width, quality
                    )
                )
            except ScreenshotError as exc:
                errors.append(str(exc))
        for index in [item for item in batch if item not in results]:
            # 某些容器（常见于短 MPEG-TS）在接近片尾、且 -ss 落在关键帧边界之后时，
            # 快速定位可能拿不到 packet。逐张补救时按小幅回退重试，避免整片因最后
            # 一张而 failed；正常时间点不会变化，只有失败项才回退。
            base_moment = max(0.0, float(timestamps[int(index)]))
            attempted: set[float] = set()
            last_error: ScreenshotError | None = None
            generated: dict[int, _ImageInfo] = {}
            for offset in (0.0, 0.10, 0.20, 0.35, 0.60, 1.0):
                moment = max(0.0, base_moment - offset)
                rounded = round(moment, 3)
                if rounded in attempted:
                    continue
                attempted.add(rounded)
                attempt_timestamps = list(timestamps)
                attempt_timestamps[int(index)] = rounded
                try:
                    generated = await self._render_command(
                        movie_id, source, [index], attempt_timestamps, width, quality
                    )
                except ScreenshotError as exc:
                    last_error = exc
                    continue
                if generated:
                    break
            if not generated:
                # 少数 MPEG-TS 文件的输入侧快速定位会完全失效（例如时间戳起点
                # 不是 0 或索引异常）。最后再尝试输出侧 seek：从文件头解码到目标
                # 时间点，速度慢，但只在单张失败时兜底，保证短视频/TS 不会整片失败。
                for offset in (0.0, 0.25, 0.75):
                    moment = round(max(0.0, base_moment - offset), 3)
                    attempt_timestamps = list(timestamps)
                    attempt_timestamps[int(index)] = moment
                    try:
                        generated = await self._render_command(
                            movie_id,
                            source,
                            [index],
                            attempt_timestamps,
                            width,
                            quality,
                            output_seek=True,
                        )
                    except ScreenshotError as exc:
                        last_error = exc
                        continue
                    if generated:
                        break
            if generated:
                results.update(generated)
            elif last_error is not None:
                errors.append(f"第 {index + 1} 张：{last_error}")
        return results, errors

    async def _render_command(
        self,
        movie_id: int,
        source: Path,
        indices: Sequence[int],
        timestamps: Sequence[float],
        width: int = 0,
        quality: int = 8,
        output_seek: bool = False,
    ) -> dict[int, _ImageInfo]:
        """一条 FFmpeg 命令生成 1~N 张原片分辨率截图（默认 WebP，不支持时回退 JPEG）。

        ``width`` 参数保留仅用于兼容既有回调签名，不再执行缩放。
        ``output_seek=True`` 仅用于单张失败兜底：``-ss`` 放在 ``-i`` 之后，
        从文件头解码到目标时间，兼容输入侧快速定位失效的 TS 文件。
        """
        _ = width
        if output_seek and len(indices) != 1:
            raise ScreenshotError("输出侧兜底截图只支持单张")
        movie_dir = self._movie_dir(movie_id)
        try:
            movie_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ScreenshotError(
                f"无法创建截图缓存目录：{utils.human_error(exc)}"
            ) from exc
        use_webp = bool(self._webp_ok)
        qscale = quality_to_qscale(quality)
        webp_quality = quality_to_webp_quality(quality)
        token = uuid.uuid4().hex[:10]
        suffix = _screenshot_suffix(webp_ok=use_webp)
        timeout = max(
            10.0, float(getattr(config, "SCREENSHOT_TIMEOUT_SECONDS", 90) or 90)
        )
        args: list[str] = [
            self._ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-filter_threads",
            "1",
        ]
        for index in indices:
            moment = max(0.0, float(timestamps[int(index)]))
            if output_seek:
                args += ["-threads", "1", "-i", str(source)]
            else:
                # -ss 放在 -i 之前：FFmpeg 直接按关键帧快速定位，不做整片解码
                args += [
                    "-threads",
                    "1",
                    "-ss",
                    f"{moment:.3f}",
                    "-i",
                    str(source),
                ]
        outputs: list[tuple[int, Path, Path]] = []
        for position, index in enumerate(indices):
            numeric = int(index)
            final = movie_dir / f"{numeric}{suffix}"
            temp = movie_dir / f".{numeric:04d}.{token}.part{suffix}"
            if output_seek:
                args += ["-ss", f"{max(0.0, float(timestamps[int(index)])):.3f}"]
            if use_webp:
                args += [
                    "-map",
                    f"{position}:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    "format=yuv420p",
                    "-c:v",
                    "libwebp",
                    "-quality",
                    str(webp_quality),
                    "-compression_level",
                    "4",
                    "-an",
                    "-sn",
                    "-threads",
                    "1",
                    "-y",
                    str(temp),
                ]
            else:
                args += [
                    "-map",
                    f"{position}:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    # 显式转成 JPEG 支持的 full-range 像素格式，避免部分 TS 报 non-standard 错误。
                    "format=yuvj420p",
                    "-q:v",
                    str(qscale),
                    "-an",
                    "-sn",
                    "-threads",
                    "1",
                    "-y",
                    str(temp),
                ]
            outputs.append((numeric, temp, final))
        try:
            code, _stdout, stderr = await self._run_process(args, timeout, "FFmpeg 截图")
        except FileNotFoundError as exc:
            raise ScreenshotPermanentError(
                "未找到 ffmpeg，请检查 Docker 镜像中的 FFmpeg 安装"
            ) from exc
        except OSError as exc:
            raise ScreenshotError(f"启动 FFmpeg 失败：{utils.human_error(exc)}") from exc
        results: dict[int, _ImageInfo] = {}
        for numeric, temp, final in outputs:
            info = self._finalize_tmp(temp, final)
            if info is not None:
                results[numeric] = info
        if not results:
            raise ScreenshotError(_friendly_ffmpeg_error(stderr))
        if code != 0:
            logger.warning(
                "FFmpeg 批量截图部分失败（退出码 %s）：movie_id=%s %s",
                code,
                movie_id,
                _friendly_ffmpeg_error(stderr),
            )
        return results

    def _finalize_tmp(self, temp: Path, final: Path) -> _ImageInfo | None:
        """校验临时输出（大小 + WebP/JPEG 头与尺寸）后原子替换为正式文件。"""
        try:
            stat_result = temp.stat()
        except OSError:
            return None
        min_bytes = max(1, int(getattr(config, "SCREENSHOT_MIN_BYTES", 512) or 1))
        if not stat_module.S_ISREG(stat_result.st_mode) or stat_result.st_size < min_bytes:
            self._safe_unlink(temp)
            return None
        dimensions = read_image_size(temp)
        if dimensions is None:
            self._safe_unlink(temp)
            return None
        try:
            os.replace(temp, final)
        except OSError:
            logger.exception("保存截图失败：%s", final)
            self._safe_unlink(temp)
            return None
        return _ImageInfo(
            path=str(final),
            width=dimensions[0],
            height=dimensions[1],
            size=int(stat_result.st_size),
        )

    # ------------------------------------------------------------------
    # DB / 缓存状态
    # ------------------------------------------------------------------

    def _write_if_current(
        self,
        movie_id: int,
        epoch: int,
        action: Callable[[sqlite3.Connection], Any],
    ) -> bool:
        """在“没有被 clear/retry 打断”的前提下执行一次短写事务。"""
        with self._state_lock:
            if self._epochs.get(movie_id, 0) != epoch:
                return False
            try:
                with db.transaction() as tx:
                    action(tx)
            except sqlite3.Error:
                logger.exception("截图状态写库失败：movie_id=%s", movie_id)
                raise
            self._stats_cache = None
            self._stats_cache_at = 0.0
            return True

    def _epoch_stale(self, movie_id: int, epoch: int) -> bool:
        with self._state_lock:
            return self._epochs.get(movie_id, 0) != epoch

    def _bump_epoch(self, movie_id: int) -> int:
        with self._state_lock:
            value = self._epochs.get(movie_id, 0) + 1
            self._epochs[movie_id] = value
            return value

    def _active_snapshot(self) -> list[int]:
        with self._state_lock:
            return sorted(self._active_movie_ids)

    def _load_settings(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._state_lock:
            cached = self._settings_cache
            if cached is not None and now - self._settings_cache_at < SETTINGS_CACHE_SECONDS:
                return dict(cached)
        try:
            settings = settings_service.load_settings()
        except Exception:
            logger.exception("读取设置失败，使用默认设置")
            settings = dict(settings_service.DEFAULT_SETTINGS)
        with self._state_lock:
            self._settings_cache = dict(settings)
            self._settings_cache_at = now
        return dict(settings)

    def _invalidate_stats_cache(self) -> None:
        with self._state_lock:
            self._stats_cache = None
            self._stats_cache_at = 0.0

    def _db_cache_stats(self) -> dict[str, Any]:
        """status() 用的轻量缓存统计（DB 聚合 + 2 秒缓存）。"""
        now = time.monotonic()
        with self._state_lock:
            cached = self._stats_cache
            if cached is not None and now - self._stats_cache_at < CACHE_STATS_CACHE_SECONDS:
                return dict(cached)
        row = db.get_conn().execute(
            """
            SELECT COUNT(*) AS images,
                   COUNT(DISTINCT movie_id) AS movies,
                   COALESCE(SUM(bytes), 0) AS bytes
            FROM screenshots
            """
        ).fetchone()
        stats = {
            "images": int(row["images"] or 0),
            "movies": int(row["movies"] or 0),
            "bytes": int(row["bytes"] or 0),
        }
        with self._state_lock:
            self._stats_cache = stats
            self._stats_cache_at = now
        return dict(stats)

    def _scan_cache_usage(self) -> dict[str, int]:
        """扫描截图目录，统计真实占用（文件数量 / 影片目录数 / 字节数）。"""
        root = self._screenshot_root()
        images = 0
        movies = 0
        total_bytes = 0
        try:
            if root.is_dir():
                with os.scandir(root) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink() or not entry.is_dir(
                                follow_symlinks=False
                            ):
                                continue
                            movie_images = 0
                            movie_bytes = 0
                            with os.scandir(entry.path) as files:
                                for item in files:
                                    try:
                                        if item.is_symlink() or not item.is_file(
                                            follow_symlinks=False
                                        ):
                                            continue
                                        movie_images += 1
                                        movie_bytes += int(
                                            item.stat(follow_symlinks=False).st_size
                                        )
                                    except OSError:
                                        continue
                            if movie_images:
                                movies += 1
                                images += movie_images
                                total_bytes += movie_bytes
                        except OSError:
                            continue
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            logger.warning("扫描截图缓存目录失败：%s", root, exc_info=True)
        stats = {"images": images, "movies": movies, "bytes": total_bytes}
        self._cache_bytes_estimate = total_bytes
        with self._state_lock:
            self._stats_cache = stats
            self._stats_cache_at = time.monotonic()
        return stats

    def _cache_limit_bytes(self, settings: dict[str, Any] | None = None) -> int:
        current = settings if settings is not None else self._load_settings()
        try:
            gb = float(current.get("cache_limit_gb") or 0)
        except (TypeError, ValueError):
            gb = 0.0
        if gb <= 0:
            return 0
        return int(gb * 1024 * 1024 * 1024)

    # ------------------------------------------------------------------
    # 文件与缓存清理
    # ------------------------------------------------------------------

    def _screenshot_root(self) -> Path:
        return Path(config.SCREENSHOT_DIR)

    def _chunk_size(self) -> int:
        """每条 FFmpeg 命令合并的截图数量（config.SCREENSHOT_CHUNK_SIZE，默认 3）。"""
        return _clamp_int(getattr(config, "SCREENSHOT_CHUNK_SIZE", 3), 1, 12, 3)

    def _movie_dir(self, movie_id: int) -> Path:
        if isinstance(movie_id, bool):
            raise ScreenshotError("非法的影片 ID")
        try:
            numeric = int(movie_id)
        except (TypeError, ValueError) as exc:
            raise ScreenshotError("非法的影片 ID") from exc
        if numeric <= 0:
            raise ScreenshotError("非法的影片 ID")
        root = self._screenshot_root()
        directory = root / str(numeric)
        if not utils.is_within(directory, root):
            raise ScreenshotError("截图缓存路径非法")
        return directory

    def _safe_unlink(self, path: Path | str) -> int:
        """只删除 SCREENSHOT_DIR 内的常规文件（拒绝符号链接/目录），返回释放字节数。"""
        root = self._screenshot_root()
        try:
            target = Path(path)
            if not target.is_absolute():
                return 0
            if not utils.is_within(target, root):
                logger.warning("拒绝删除截图目录之外的文件：%s", target)
                return 0
            if target.is_symlink():
                logger.warning("拒绝删除符号链接：%s", target)
                return 0
            stat_result = target.lstat()
            if not stat_module.S_ISREG(stat_result.st_mode):
                return 0
            target.unlink()
            return int(stat_result.st_size)
        except FileNotFoundError:
            return 0
        except OSError:
            logger.warning("删除截图文件失败：%s", path, exc_info=True)
            return 0

    def _load_valid_screenshots(
        self, movie_id: int, expected: int
    ) -> dict[int, _ImageInfo]:
        """读取 DB 记录并校验文件，返回有效截图；无效记录/文件顺手清理。"""
        root = self._screenshot_root()
        rows = db.get_conn().execute(
            """
            SELECT idx, path, width, height, bytes
            FROM screenshots WHERE movie_id = ? ORDER BY idx
            """,
            (movie_id,),
        ).fetchall()
        valid: dict[int, _ImageInfo] = {}
        invalid: list[tuple[int, str]] = []
        min_bytes = max(1, int(getattr(config, "SCREENSHOT_MIN_BYTES", 512) or 1))
        for row in rows:
            try:
                index = int(row["idx"])
            except (TypeError, ValueError):
                continue
            path_text = str(row["path"] or "")
            accepted = False
            # 不按当前 screenshot_count 截断：改小设置时已有旧截图继续保留展示。
            if index >= 0 and path_text:
                try:
                    candidate = Path(path_text)
                    if (
                        utils.is_within(candidate, root)
                        and not candidate.is_symlink()
                        and candidate.is_file()
                    ):
                        stat_result = candidate.stat()
                        if (
                            stat_module.S_ISREG(stat_result.st_mode)
                            and stat_result.st_size >= min_bytes
                            and _has_valid_image_header(candidate)
                        ):
                            recorded = int(row["bytes"] or 0)
                            if recorded <= 0 or recorded == stat_result.st_size:
                                valid[index] = _ImageInfo(
                                    path=str(candidate),
                                    width=int(row["width"] or 0),
                                    height=int(row["height"] or 0),
                                    size=int(stat_result.st_size),
                                )
                                accepted = True
                except (OSError, ValueError):
                    accepted = False
            if not accepted:
                invalid.append((index, path_text))
        if invalid:
            with self._state_lock:
                with db.transaction() as tx:
                    for index, _path_text in invalid:
                        tx.execute(
                            "DELETE FROM screenshots WHERE movie_id=? AND idx=?",
                            (movie_id, index),
                        )
            for _index, path_text in invalid:
                if path_text:
                    self._safe_unlink(path_text)
        return valid

    def _cleanup_orphan_images(self, movie_id: int, valid_paths: set[str]) -> None:
        """删除目录里没有有效 DB 记录的编号图片（崩溃/缩小截图数量后的残留）。"""
        try:
            movie_dir = self._movie_dir(movie_id)
        except ScreenshotError:
            return
        if not movie_dir.is_dir():
            return
        valid_resolved = {utils.realpath(p) for p in valid_paths if p}
        try:
            entries = list(os.scandir(movie_dir))
        except OSError:
            return
        for entry in entries:
            try:
                name = entry.name
                stem, ext = os.path.splitext(name)
                if ext.lower() not in {".jpg", ".webp"} or not stem.isdigit():
                    continue
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                if utils.realpath(entry.path) not in valid_resolved:
                    self._safe_unlink(Path(entry.path))
            except (OSError, ValueError):
                continue

    def _cleanup_temp_files(self, movie_id: int) -> None:
        """删除残留的 FFmpeg 临时输出（.part.jpg）。"""
        try:
            movie_dir = self._movie_dir(movie_id)
        except ScreenshotError:
            return
        if not movie_dir.is_dir():
            return
        try:
            entries = list(os.scandir(movie_dir))
        except OSError:
            return
        for entry in entries:
            if ".part" in entry.name:
                self._safe_unlink(Path(entry.path))

    def _purge_movie_cache(self, movie_id: int, reset_state: bool = True) -> dict[str, int]:
        """删除某影片的截图文件 + DB 记录（严格限制在 SCREENSHOT_DIR 内）。"""
        file_count = 0
        deleted_bytes = 0
        removed_movies = 0
        try:
            movie_dir = self._movie_dir(movie_id)
        except ScreenshotError:
            return {"deleted_images": 0, "deleted_bytes": 0, "deleted_movies": 0}
        try:
            if movie_dir.is_dir():
                removed_movies = 1
                try:
                    entries = list(os.scandir(movie_dir))
                except OSError:
                    entries = []
                for entry in entries:
                    try:
                        if entry.is_symlink() or not entry.is_file(
                            follow_symlinks=False
                        ):
                            continue
                        size = int(entry.stat(follow_symlinks=False).st_size)
                        if self._safe_unlink(Path(entry.path)):
                            file_count += 1
                            deleted_bytes += size
                    except OSError:
                        continue
                try:
                    movie_dir.rmdir()
                except OSError:
                    pass
        except OSError:
            logger.warning("清理截图目录失败：movie_id=%s", movie_id, exc_info=True)
        db_deleted = 0
        try:
            with self._state_lock:
                with db.transaction() as tx:
                    db_deleted = int(
                        tx.execute(
                            "DELETE FROM screenshots WHERE movie_id = ?", (movie_id,)
                        ).rowcount
                        or 0
                    )
                    if reset_state:
                        stamp = utils.now_iso()
                        tx.execute(
                            """
                            UPDATE movies SET
                                screenshot_status = 'pending',
                                screenshot_count = 0,
                                screenshot_error = NULL,
                                screenshot_sig = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (stamp, movie_id),
                        )
        except Exception:
            logger.exception("删除截图 DB 记录失败：movie_id=%s", movie_id)
        if deleted_bytes:
            self._cache_bytes_estimate = max(
                0, int(self._cache_bytes_estimate) - deleted_bytes
            )
        self._invalidate_stats_cache()
        return {
            "deleted_images": max(file_count, db_deleted),
            "deleted_bytes": deleted_bytes,
            "deleted_movies": removed_movies,
        }

    # ------------------------------------------------------------------
    # 容量上限
    # ------------------------------------------------------------------

    def _enforce_cache_limit(self, skip_movie_ids: Iterable[int]) -> dict[str, Any]:
        """完成一部影片后检查容量上限；未超限时只做一次内存比较，不扫盘。"""
        result: dict[str, Any] = {
            "deleted_images": 0,
            "deleted_movies": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "limit_bytes": 0,
        }
        try:
            limit = self._cache_limit_bytes()
            result["limit_bytes"] = limit
            if limit <= 0:
                return result
            if int(self._cache_bytes_estimate) <= limit:
                return result
            result.update(self._cleanup_over_limit(limit, set(skip_movie_ids)))
        except Exception:
            logger.exception("截图缓存容量清理失败")
        return result

    def _cleanup_over_limit(
        self, limit_bytes: int, skip_movie_ids: set[int]
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "deleted_images": 0,
            "deleted_movies": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "limit_bytes": int(limit_bytes),
        }
        if limit_bytes <= 0:
            return result
        usage = self._scan_cache_usage()
        before = int(usage.get("bytes", 0))
        result["bytes_before"] = before
        if before <= limit_bytes:
            result["bytes_after"] = before
            return result
        target = int(limit_bytes * 0.9)
        protected: set[int] = set()
        for raw in skip_movie_ids:
            try:
                protected.add(int(raw))
            except (TypeError, ValueError):
                continue
        protected.update(self._active_snapshot())
        try:
            rows = db.get_conn().execute(
                """
                SELECT m.id AS movie_id,
                       COALESCE(m.last_viewed_at, m.created_at, m.updated_at) AS viewed_at,
                       COALESCE(SUM(s.bytes), 0) AS bytes
                FROM movies m
                JOIN screenshots s ON s.movie_id = m.id
                GROUP BY m.id
                ORDER BY viewed_at ASC, m.id ASC
                """
            ).fetchall()
            for row in db.get_conn().execute(
                """
                SELECT DISTINCT movie_id FROM screenshot_jobs
                WHERE status IN ('queued', 'running') AND priority <= ?
                """,
                (PROTECTED_PRIORITY,),
            ).fetchall():
                protected.add(int(row["movie_id"]))
        except Exception:
            logger.exception("读取截图容量清理候选失败")
            rows = []
        remaining = before
        for row in rows:
            if remaining <= target:
                break
            try:
                movie_id = int(row["movie_id"])
                row_bytes = int(row["bytes"] or 0)
            except (TypeError, ValueError):
                continue
            if movie_id in protected:
                continue
            self._bump_epoch(movie_id)
            purged = self._purge_movie_cache(movie_id, reset_state=True)
            purged_images = int(purged.get("deleted_images", 0))
            purged_movies = int(purged.get("deleted_movies", 0))
            purged_bytes = int(purged.get("deleted_bytes", 0))
            if purged_bytes <= 0 and purged_movies:
                purged_bytes = row_bytes
            result["deleted_images"] = int(result["deleted_images"]) + purged_images
            result["deleted_movies"] = int(result["deleted_movies"]) + purged_movies
            remaining = max(0, remaining - purged_bytes)
            if purged_movies:
                logger.info(
                    "截图缓存超限，已清理：movie_id=%s（%s 张，%s 字节）",
                    movie_id,
                    purged_images,
                    purged_bytes,
                )
        after_usage = self._scan_cache_usage()
        result["bytes_after"] = int(after_usage.get("bytes", 0))
        if result["bytes_after"] > limit_bytes:
            logger.warning(
                "截图缓存仍超过上限（可清理的低优先级影片不足）：%s > %s 字节",
                result["bytes_after"],
                limit_bytes,
            )
        else:
            logger.info(
                "截图缓存清理完成：%s -> %s 字节（上限 %s，目标 %s）",
                result["bytes_before"],
                result["bytes_after"],
                limit_bytes,
                target,
            )
        return result

    # ------------------------------------------------------------------
    # 子进程
    # ------------------------------------------------------------------

    async def _run_process(
        self, args: Sequence[str], timeout: float, label: str
    ) -> tuple[int, bytes, bytes]:
        """异步执行外部命令（参数列表、无 shell），带超时 kill。"""
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **utils.subprocess_kwargs(),
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=max(1.0, float(timeout))
            )
        except asyncio.TimeoutError:
            await self._terminate_process(process)
            raise ScreenshotError(
                f"{label}超时（超过 {float(timeout):g} 秒）"
            ) from None
        except asyncio.CancelledError:
            await self._terminate_process(process)
            raise
        return int(process.returncode or 0), stdout or b"", stderr or b""

    async def _terminate_process(self, process: asyncio.subprocess.Process) -> None:
        try:
            if process.returncode is None:
                process.kill()
        except (ProcessLookupError, OSError):
            pass
        try:
            await asyncio.wait_for(process.communicate(), 10.0)
            return
        except (asyncio.TimeoutError, ValueError, OSError):
            pass
        except asyncio.CancelledError:
            raise
        try:
            await asyncio.wait_for(process.wait(), 5.0)
        except (asyncio.TimeoutError, ProcessLookupError, OSError):
            pass
        except asyncio.CancelledError:
            raise


#: 模块级单例，方便 main.py 直接 ``from .screenshotter import manager``。
manager = ScreenshotManager()

__all__ = [
    "ScreenshotManager",
    "ScreenshotError",
    "ScreenshotPermanentError",
    "ProbeResult",
    "manager",
    "plan_timestamps",
    "quality_to_qscale",
    "quality_to_webp_quality",
    "read_image_size",
    "read_jpeg_size",
    "read_webp_size",
]
