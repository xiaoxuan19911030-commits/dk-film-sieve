"""截图引擎（backend/app/screenshotter.py）集成测试。

要求与做法：

- 全部使用本机 ffmpeg 的 ``testsrc`` 在临时目录生成 12 秒 640x360 测试视频/坏文件，
  不访问任何真实媒体或用户数据；config 路径全部指向临时目录，测试结束删除。
- 用 ``asyncio.run()`` 驱动异步场景，不依赖 pytest-asyncio。
- 覆盖：9 张截图 + 时间点分散、渐进 partial/ready、缓存复用（不重截、mtime 不变）、
  设置签名重建（display_size 不重建）、启动恢复、失败状态不阻塞队列、有界重试与恢复、
  并发设置即时生效、容量上限清理、clear_movie、stop() 恢复运行中任务。
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_DIR), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app import config, db, settings_service, utils  # noqa: E402
from app.screenshotter import (  # noqa: E402
    ScreenshotError,
    ScreenshotManager,
    plan_timestamps,
    quality_to_qscale,
    quality_to_webp_quality,
    read_image_size,
    read_jpeg_size,
    read_webp_size,
)

FFMPEG = shutil.which(config.FFMPEG_BIN) or shutil.which("ffmpeg")
FFPROBE = shutil.which(config.FFPROBE_BIN) or shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(
    not (FFMPEG and FFPROBE), reason="本机没有可用的 ffmpeg/ffprobe"
)


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def make_video(path: Path, duration: float = 12.0, size: str = "640x360") -> None:
    """用 ffmpeg testsrc 生成测试视频（mp4 / mpeg4，不依赖 libx264）。"""
    assert FFMPEG is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration}:size={size}:rate=25",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "mpeg4",
            "-q:v",
            "5",
            str(path),
        ],
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert path.is_file() and path.stat().st_size > 0


class EngineEnv:
    """临时数据目录 + 测试数据库环境（用完必须 cleanup()）。"""

    _CONFIG_KEYS = ("DATA_DIR", "MEDIA_ROOT", "SCREENSHOT_DIR", "LOG_DIR", "DB_PATH")

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dk_shot_test_"))
        self.media = self.root / "media"
        self.data = self.root / "data"
        self.media.mkdir()
        self.data.mkdir()
        self._saved = {key: getattr(config, key) for key in self._CONFIG_KEYS}
        self._saved_db_path = db.get_db_path()
        config.DATA_DIR = self.data
        config.MEDIA_ROOT = self.media
        config.SCREENSHOT_DIR = self.data / "screenshots"
        config.LOG_DIR = self.data / "logs"
        config.DB_PATH = self.data / "app.db"
        db.set_db_path(config.DB_PATH)
        db.init_db()
        settings_service.ensure_default_settings()

    # -- 数据准备 -------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return Path(config.DB_PATH)

    def add_movie(self, path: Path | str, *, duration: float | None = None) -> int:
        path = Path(path)
        stamp = utils.now_iso()
        if path.exists():
            size = path.stat().st_size
            mtime = path.stat().st_mtime
        else:
            size = 0
            mtime = 0.0
        with db.transaction() as tx:
            row = tx.execute(
                "SELECT id FROM directories WHERE path = ?", (str(self.media),)
            ).fetchone()
            if row is None:
                tx.execute(
                    "INSERT INTO directories(name, path, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?)",
                    ("测试目录", str(self.media), stamp, stamp),
                )
                row = tx.execute("SELECT id FROM directories").fetchone()
            directory_id = int(row["id"])
            tx.execute(
                """
                INSERT INTO movies
                    (path, directory_id, filename, size, mtime, duration, category,
                     missing, screenshot_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'unclassified', 0, 'pending', ?, ?)
                """,
                (str(path), directory_id, path.name, size, mtime, duration, stamp, stamp),
            )
            movie = tx.execute(
                "SELECT id FROM movies WHERE path = ?", (str(path),)
            ).fetchone()
            return int(movie["id"])

    def one(self, sql: str, params: tuple[Any, ...] = ()):
        return db.get_conn().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        row = self.one(sql, params)
        return None if row is None else row[0]

    def set_last_viewed(self, movie_id: int, value: str) -> None:
        with db.transaction() as tx:
            tx.execute(
                "UPDATE movies SET last_viewed_at = ? WHERE id = ?", (value, movie_id)
            )

    def set_category(self, movie_id: int, value: str) -> None:
        with db.transaction() as tx:
            tx.execute("UPDATE movies SET category = ? WHERE id = ?", (value, movie_id))

    # -- 回收 -----------------------------------------------------------

    def cleanup(self) -> None:
        db.close_thread_connection()
        db.set_db_path(self._saved_db_path)
        for key, value in self._saved.items():
            setattr(config, key, value)
        for _ in range(5):
            shutil.rmtree(self.root, ignore_errors=True)
            if not self.root.exists():
                return
            time.sleep(0.1)


def movie_state(env: EngineEnv, movie_id: int) -> dict[str, Any] | None:
    row = env.one(
        """
        SELECT screenshot_status, screenshot_count, screenshot_error, screenshot_sig
        FROM movies WHERE id = ?
        """,
        (movie_id,),
    )
    return dict(row) if row is not None else None


async def wait_until(
    predicate: Callable[[], bool], timeout: float = 60.0, interval: float = 0.02
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() <= deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


async def wait_terminated(env: EngineEnv, movie_id: int, timeout: float = 90.0):
    """等待影片截图任务进入最终状态（ready / failed）。"""
    await wait_until(
        lambda: (movie_state(env, movie_id) or {}).get("screenshot_status")
        in ("ready", "failed"),
        timeout,
    )
    return movie_state(env, movie_id)


async def wait_jobs_empty(env: EngineEnv, timeout: float = 90.0) -> bool:
    return await wait_until(
        lambda: env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0, timeout
    )


def record_ffmpeg_calls(manager: ScreenshotManager) -> list[list[str]]:
    """记录真正调用 ffmpeg 截图的命令行（过滤掉 ffprobe/-version）。"""
    calls: list[list[str]] = []
    original = manager._run_process

    async def wrapper(args, timeout, label):  # type: ignore[no-untyped-def]
        if "-i" in args:
            calls.append(list(args))
        return await original(args, timeout, label)

    manager._run_process = wrapper  # type: ignore[method-assign]
    return calls


def start_db_poller(env: EngineEnv, movie_id: int):
    """后台线程轮询 DB，用于观察渐进状态（不阻塞事件循环）。"""
    seen: list[tuple[str, int]] = []
    stop = threading.Event()

    def run() -> None:
        try:
            conn = sqlite3.connect(str(env.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                while not stop.is_set():
                    try:
                        row = conn.execute(
                            "SELECT screenshot_status, screenshot_count FROM movies"
                            " WHERE id = ?",
                            (movie_id,),
                        ).fetchone()
                        if row is not None:
                            seen.append(
                                (str(row["screenshot_status"]), int(row["screenshot_count"]))
                            )
                    except sqlite3.Error:
                        pass
                    time.sleep(0.005)
            finally:
                conn.close()
        except Exception:  # pragma: no cover - 轮询线程失败不影响主断言
            pass

    thread = threading.Thread(target=run, name="dk-shot-poll", daemon=True)
    thread.start()

    def finish() -> list[tuple[str, int]]:
        stop.set()
        thread.join(timeout=3.0)
        return seen

    return seen, finish


# ---------------------------------------------------------------------------
# 纯函数测试
# ---------------------------------------------------------------------------


def test_plan_timestamps_and_quality_mapping() -> None:
    timestamps = plan_timestamps(100.0, 9)
    assert len(timestamps) == 9
    assert timestamps[0] == pytest.approx(5.0)
    assert timestamps[-1] == pytest.approx(95.0)
    steps = [b - a for a, b in zip(timestamps, timestamps[1:])]
    assert all(step == pytest.approx(steps[0], abs=1e-3) for step in steps)
    assert timestamps == sorted(timestamps)

    twelve = plan_timestamps(12.0, 9)
    assert twelve == [0.6, 1.95, 3.3, 4.65, 6.0, 7.35, 8.7, 10.05, 11.4]
    # 时间点分散到整段视频，不集中在开头
    assert twelve[4] > 12.0 * 0.45
    assert twelve[-1] < 12.0

    # quality 10 最清晰（qscale 最小），quality 1 最低
    assert quality_to_qscale(10) == 2
    assert quality_to_qscale(1) == 31
    assert quality_to_qscale(10) < quality_to_qscale(5) < quality_to_qscale(1)
    assert quality_to_qscale(99) == quality_to_qscale(10)
    assert quality_to_qscale(0) == quality_to_qscale(1)


def test_retry_delay_is_exponential_and_bounded() -> None:
    manager = ScreenshotManager()
    manager.retry_base_seconds = 2.0
    manager.retry_max_seconds = 10.0
    assert manager._retry_delay(1) == pytest.approx(2.0)
    assert manager._retry_delay(2) == pytest.approx(4.0)
    assert manager._retry_delay(3) == pytest.approx(8.0)
    assert manager._retry_delay(4) == pytest.approx(10.0)  # 封顶
    manager.retry_base_seconds = 0.5
    assert manager._retry_delay(1) == pytest.approx(0.5)
    assert manager._retry_delay(0) == pytest.approx(0.5)


def test_read_jpeg_size_rejects_broken_files(tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a jpeg at all")
    assert read_jpeg_size(broken) is None
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    assert read_jpeg_size(empty) is None
    assert read_jpeg_size(tmp_path / "missing.jpg") is None


# ---------------------------------------------------------------------------
# 9 张截图 / 渐进显示
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_generate_nine_screenshots_progressively() -> None:
    env = EngineEnv()
    try:
        video = env.media / "测试影片A.mp4"
        make_video(video)
        asyncio.run(_scenario_generate_nine(env, video))
    finally:
        env.cleanup()


async def _scenario_generate_nine(env: EngineEnv, video: Path) -> None:
    manager = ScreenshotManager()
    await manager.start()
    try:
        movie_id = env.add_movie(video)
        ffmpeg_calls = record_ffmpeg_calls(manager)
        seen, finish_poll = start_db_poller(env, movie_id)
        media_before = sorted(p.name for p in env.media.iterdir())
        started = time.perf_counter()
        assert manager.enqueue([movie_id], priority=0) == 1
        final = await wait_terminated(env, movie_id)
        elapsed = time.perf_counter() - started
        # 给轮询线程一点时间记录最终 ready 状态（状态会保持，不会丢失）
        await asyncio.sleep(0.05)
        observed = finish_poll()
        job_seconds = manager.status()["last_job_seconds"]
        print(
            f"\n[实测] 9 张截图（12s 640x360 testsrc）端到端 {elapsed:.3f}s，"
            f"任务内耗时 {job_seconds}s"
        )

        assert final is not None
        assert final["screenshot_status"] == "ready", final
        assert int(final["screenshot_count"]) == 9
        assert final["screenshot_error"] is None
        assert final["screenshot_sig"] == settings_service.screenshot_signature()

        # ffprobe duration 写回 movies.duration
        stored_duration = env.scalar(
            "SELECT duration FROM movies WHERE id = ?", (movie_id,)
        )
        assert stored_duration is not None
        assert float(stored_duration) == pytest.approx(12.0, abs=0.5)

        # 9 条 DB 记录：路径、尺寸、字节数与真实文件一致
        rows = [
            dict(row)
            for row in db.get_conn().execute(
                """
                SELECT idx, path, width, height, bytes FROM screenshots
                WHERE movie_id = ? ORDER BY idx
                """,
                (movie_id,),
            ).fetchall()
        ]
        assert [int(row["idx"]) for row in rows] == list(range(9))
        shot_dir = Path(config.SCREENSHOT_DIR) / str(movie_id)
        assert utils.is_within(shot_dir, config.DATA_DIR)
        hashes: set[str] = set()
        suffix = ".webp" if manager._webp_ok else ".jpg"
        for row in rows:
            shot_path = Path(row["path"])
            assert shot_path.is_file()
            assert shot_path.parent == shot_dir
            assert shot_path.name == f"{row['idx']}{suffix}"
            assert shot_path.stat().st_size == int(row["bytes"])
            assert int(row["width"]) == 640
            assert int(row["height"]) == 360
            assert read_image_size(shot_path) == (640, 360)
            if manager._webp_ok:
                assert read_webp_size(shot_path) == (640, 360)
            else:
                assert read_jpeg_size(shot_path) == (640, 360)
            hashes.add(hashlib.sha256(shot_path.read_bytes()).hexdigest())
        # 时间点不同 -> 9 张画面内容不同（不是同一帧重复截图）
        assert len(hashes) == 9

        assert env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0

        # 命令结构：3 条进程 × 每条 3 个 -ss 输入；-ss 在 -i 之前；按原片尺寸输出，无 scale 缩放
        assert len(ffmpeg_calls) == 3, [len(call) for call in ffmpeg_calls]
        for args in ffmpeg_calls:
            assert args.count("-i") == 3
            for position, token in enumerate(args):
                if token == "-ss":
                    assert args[position + 2] == "-i", args
            vf_arg = args[args.index("-vf") + 1]
            assert "scale=" not in vf_arg, vf_arg
            if manager._webp_ok:
                assert "format=yuv420p" in vf_arg, vf_arg
                assert args[args.index("-c:v") + 1] == "libwebp"
                assert args[args.index("-quality") + 1] == str(quality_to_webp_quality(8))
            else:
                # TS 等容器的 limited-range 视频需显式转 full-range，避免 MJPEG 输出失败。
                assert "format=yuvj420p" in vf_arg, vf_arg
                qscale_position = args.index("-q:v")
                assert args[qscale_position + 1] == str(quality_to_qscale(8))
            assert args.count("-frames:v") == 3
            assert "-an" in args and "-sn" in args and "-threads" in args
            assert args[0] == manager._ffmpeg_bin

        # 渐进：轮询能看到 partial，且 partial 时 count 在 0~9 之间递增
        statuses = [item[0] for item in observed]
        assert "partial" in statuses, observed[:40]
        assert "ready" in statuses, observed[-10:]
        intermediate = [
            count
            for status, count in observed
            if status == "partial" and 0 < count < 9
        ]
        assert intermediate, observed[:40]

        # 只写应用数据目录：媒体目录没有新增/修改文件
        assert sorted(p.name for p in env.media.iterdir()) == media_before
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# 启动恢复
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_startup_recovery_resets_running_and_enqueues_pending() -> None:
    env = EngineEnv()
    try:
        video1 = env.media / "恢复A.mp4"
        make_video(video1)
        video2 = env.media / "恢复B.mp4"
        shutil.copy2(video1, video2)
        pending_id = env.add_movie(video1)
        running_id = env.add_movie(video2)
        stamp = utils.now_iso()
        with db.transaction() as tx:
            tx.execute(
                "UPDATE movies SET screenshot_status='running' WHERE id = ?",
                (running_id,),
            )
            tx.execute(
                """
                INSERT INTO screenshot_jobs
                    (movie_id, priority, status, attempts, not_before,
                     created_at, updated_at)
                VALUES (?, 100, 'running', 1, 0, ?, ?)
                """,
                (running_id, stamp, stamp),
            )
        asyncio.run(_scenario_recovery(env, pending_id, running_id))
    finally:
        env.cleanup()


async def _scenario_recovery(env: EngineEnv, pending_id: int, running_id: int) -> None:
    manager = ScreenshotManager()

    async def blocking_run_job(job) -> bool:  # type: ignore[no-untyped-def]
        await asyncio.sleep(60)
        return True

    manager._run_job = blocking_run_job  # type: ignore[method-assign]
    await manager.start()
    try:
        rows = {
            int(row["movie_id"]): dict(row)
            for row in db.get_conn().execute(
                "SELECT movie_id, status, attempts FROM screenshot_jobs"
            ).fetchall()
        }
        # 启动恢复：pending 影片补建任务，running 任务重置为 queued
        assert pending_id in rows, rows
        assert rows[pending_id]["status"] == "queued"
        assert running_id in rows
        assert rows[running_id]["status"] == "queued"
        state = movie_state(env, running_id)
        assert state is not None
        assert state["screenshot_status"] in ("pending", "partial")
        assert manager.status()["running_jobs"] == 0
    finally:
        await manager.stop()
    # stop() 之后不允许残留 running
    assert env.scalar(
        "SELECT COUNT(*) FROM screenshot_jobs WHERE status = 'running'"
    ) == 0


# ---------------------------------------------------------------------------
# 缓存复用 / 设置签名重建
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_cache_reuse_and_settings_do_not_rebuild() -> None:
    env = EngineEnv()
    try:
        video = env.media / "测试影片B.mp4"
        make_video(video)
        asyncio.run(_scenario_reuse(env, video))
    finally:
        env.cleanup()


async def _scenario_reuse(env: EngineEnv, video: Path) -> None:
    manager = ScreenshotManager()
    await manager.start()
    try:
        movie_id = env.add_movie(video)
        assert manager.enqueue([movie_id], 0) == 1
        first = await wait_terminated(env, movie_id)
        assert first is not None and first["screenshot_status"] == "ready"
        shot_dir = Path(config.SCREENSHOT_DIR) / str(movie_id)

        suffix = ".webp" if manager._webp_ok else ".jpg"

        def snapshot() -> dict[str, tuple[int, int]]:
            return {
                path.name: (path.stat().st_mtime_ns, path.stat().st_size)
                for path in sorted(shot_dir.glob(f"*{suffix}"))
            }

        before = snapshot()
        assert len(before) == 9
    finally:
        await manager.stop()

    # 重启：ready 影片不应被启动恢复逻辑重新入队
    manager2 = ScreenshotManager()
    await manager2.start()
    try:
        await asyncio.sleep(0.4)
        assert env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0

        render_calls: list[list[int]] = []
        original_render = manager2._render_command

        async def recording_render(movie_id_, source, indices, timestamps, width, quality):  # type: ignore[no-untyped-def]
            render_calls.append(list(indices))
            return await original_render(
                movie_id_, source, indices, timestamps, width, quality
            )

        manager2._render_command = recording_render  # type: ignore[method-assign]

        # display_size 只影响前端展示，不得触发重建
        settings_service.save_settings({"display_size": 500})
        assert manager2.enqueue([movie_id], 10) == 1
        assert await wait_jobs_empty(env, 30)
        reused = movie_state(env, movie_id)
        assert reused is not None
        assert reused["screenshot_status"] == "ready"
        assert int(reused["screenshot_count"]) == 9
        assert render_calls == [], render_calls
        assert snapshot() == before
        assert (
            env.scalar(
                "SELECT COUNT(*) FROM screenshots WHERE movie_id=?", (movie_id,)
            )
            == 9
        )

        # 截图数量变化也只影响以后新生成的影片；已有截图不重建、不删除。
        settings_service.save_settings({"screenshot_count": 6})
        new_signature = settings_service.screenshot_signature()
        assert manager2.enqueue([movie_id], 10) == 1

        def reused() -> bool:
            state = movie_state(env, movie_id)
            return (
                env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0
                and state is not None
                and state["screenshot_status"] == "ready"
                and int(state["screenshot_count"]) == 9
                and state["screenshot_sig"] == new_signature
                and env.scalar(
                    "SELECT COUNT(*) FROM screenshots WHERE movie_id=?", (movie_id,)
                )
                == 9
            )

        assert await wait_until(reused, 60), movie_state(env, movie_id)
        assert render_calls == [], "改截图设置不应重新生成旧截图"
        assert sorted(p.name for p in shot_dir.glob(f"*{suffix}")) == [
            f"{index}{suffix}" for index in range(9)
        ]
        final = movie_state(env, movie_id)
        assert final is not None
        assert final["screenshot_status"] == "ready"
        assert int(final["screenshot_count"]) == 9
        # 旧图文件完全没动
        assert snapshot() == before
    finally:
        await manager2.stop()


# ---------------------------------------------------------------------------
# 失败 / 重试 / 不阻塞队列
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_failures_do_not_block_queue_and_retry_recovers() -> None:
    env = EngineEnv()
    old_max_attempts = config.SCREENSHOT_MAX_ATTEMPTS
    try:
        bad = env.media / "坏文件.mp4"
        bad.write_bytes(b"this is not a video" * 200)
        good_source = env.media / "正常影片.mp4"
        make_video(good_source)
        for name in ("总是失败.mp4", "失败一次后成功.mp4", "后续任务.mp4"):
            shutil.copy2(good_source, env.media / name)
        config.SCREENSHOT_MAX_ATTEMPTS = 2
        try:
            asyncio.run(_scenario_failures(env))
        finally:
            config.SCREENSHOT_MAX_ATTEMPTS = old_max_attempts
    finally:
        env.cleanup()


async def _scenario_failures(env: EngineEnv) -> None:
    # 串行执行，验证坏任务不会挡住后面的任务
    settings_service.save_settings({"screenshot_concurrency": 1})
    manager = ScreenshotManager()
    manager.retry_base_seconds = 0.1
    await manager.start()
    try:
        bad_id = env.add_movie(env.media / "坏文件.mp4")
        flaky_id = env.add_movie(env.media / "总是失败.mp4")
        eventual_id = env.add_movie(env.media / "失败一次后成功.mp4")
        good_id = env.add_movie(env.media / "后续任务.mp4")

        flaky_attempts: list[float] = []
        eventual_attempts: list[float] = []
        original_render_chunk = manager._render_chunk

        async def render_chunk(movie_id, source, indices, timestamps, width, quality):  # type: ignore[no-untyped-def]
            if movie_id == flaky_id and len(flaky_attempts) < 2:
                flaky_attempts.append(time.monotonic())
                raise ScreenshotError("模拟解码失败")
            if movie_id == eventual_id:
                eventual_attempts.append(time.monotonic())
                if len(eventual_attempts) == 1:
                    raise ScreenshotError("模拟首次解码失败")
            return await original_render_chunk(
                movie_id, source, indices, timestamps, width, quality
            )

        manager._render_chunk = render_chunk  # type: ignore[method-assign]

        assert manager.enqueue([bad_id], 0) == 1
        assert manager.enqueue([flaky_id], 5) == 1
        assert manager.enqueue([eventual_id], 7) == 1
        assert manager.enqueue([good_id], 10) == 1

        ids = (bad_id, flaky_id, eventual_id, good_id)

        def all_terminated() -> bool:
            for movie_id in ids:
                state = movie_state(env, movie_id)
                if state is None or state["screenshot_status"] not in (
                    "ready",
                    "failed",
                ):
                    return False
            return True

        assert await wait_until(all_terminated, 90)
        assert await wait_jobs_empty(env, 30)

        bad = movie_state(env, bad_id)
        flaky = movie_state(env, flaky_id)
        eventual = movie_state(env, eventual_id)
        good = movie_state(env, good_id)
        assert bad is not None and bad["screenshot_status"] == "failed"
        assert bad["screenshot_error"], bad
        assert "无法获取视频时长" in str(bad["screenshot_error"]) or "视频" in str(
            bad["screenshot_error"]
        )
        assert int(bad["screenshot_count"]) == 0

        assert flaky is not None and flaky["screenshot_status"] == "failed"
        assert "模拟解码失败" in str(flaky["screenshot_error"])
        assert len(flaky_attempts) == 2, flaky_attempts
        # 指数退避：第二次尝试至少间隔 retry_base_seconds
        assert flaky_attempts[1] - flaky_attempts[0] >= 0.08

        # 失败一次后可以恢复
        assert eventual is not None and eventual["screenshot_status"] == "ready"
        assert int(eventual["screenshot_count"]) == 9
        assert len(eventual_attempts) == 4, eventual_attempts  # 1 次失败 + 3 批成功

        # 坏任务之后，队列继续处理正常任务
        assert good is not None and good["screenshot_status"] == "ready"
        assert int(good["screenshot_count"]) == 9
        assert env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0

        # 用户手动 retry()：失败的影片可以再次排队并恢复成功
        assert manager.retry(999999) is False
        assert manager.retry(flaky_id) is True

        def retried_ready() -> bool:
            state = movie_state(env, flaky_id)
            return (
                state is not None
                and state["screenshot_status"] == "ready"
                and int(state["screenshot_count"]) == 9
                and env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0
            )

        assert await wait_until(retried_ready, 60), movie_state(env, flaky_id)
        assert len(flaky_attempts) == 2  # retry 后不再失败
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# 并发设置即时生效
# ---------------------------------------------------------------------------


def test_concurrency_setting_takes_effect_immediately() -> None:
    env = EngineEnv()
    try:
        asyncio.run(_scenario_concurrency(env))
    finally:
        env.cleanup()


async def _scenario_concurrency(env: EngineEnv) -> None:
    settings_service.save_settings({"screenshot_concurrency": 3})
    manager = ScreenshotManager()
    state = {"active": 0, "max_active": 0, "completed": 0}

    async def fake_run_job(job) -> bool:  # type: ignore[no-untyped-def]
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        try:
            await asyncio.sleep(0.12)
            with db.transaction() as tx:
                tx.execute(
                    "DELETE FROM screenshot_jobs WHERE movie_id = ?", (job.movie_id,)
                )
                tx.execute(
                    "UPDATE movies SET screenshot_status='ready',"
                    " screenshot_count=9 WHERE id = ?",
                    (job.movie_id,),
                )
            state["completed"] += 1
        finally:
            state["active"] -= 1
        return True

    manager._run_job = fake_run_job  # type: ignore[method-assign]
    await manager.start()
    try:
        first_ids = [env.add_movie(env.media / f"并发A{i}.mp4") for i in range(6)]
        assert manager.enqueue(first_ids, 10) == len(first_ids)
        assert await wait_until(
            lambda: state["completed"] >= len(first_ids), 30
        ), state
        assert state["max_active"] == 3, state

        # 运行中把并发改成 1：后续任务只允许一个同时执行
        settings_service.save_settings({"screenshot_concurrency": 1})
        second_ids = [env.add_movie(env.media / f"并发B{i}.mp4") for i in range(3)]
        state["max_active"] = 0
        base_completed = state["completed"]
        assert manager.enqueue(second_ids, 10) == 3
        assert await wait_until(
            lambda: state["completed"] - base_completed >= len(second_ids), 30
        ), state
        assert state["max_active"] == 1, state
        assert manager.status()["concurrency"] == 1
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# 容量上限清理
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_cache_limit_cleanup_oldest_first() -> None:
    env = EngineEnv()
    try:
        video1 = env.media / "容量影片1.mp4"
        make_video(video1)
        video2 = env.media / "容量影片2.mp4"
        shutil.copy2(video1, video2)
        asyncio.run(_scenario_cache_limit(env, video1, video2))
    finally:
        env.cleanup()


async def _scenario_cache_limit(env: EngineEnv, video1: Path, video2: Path) -> None:
    # 先用宽松上限跑完第一部影片，再按实测单部缓存体积的 1.4 倍设置上限，确保第二部完成后必触发驱逐。
    injected = dict(settings_service.DEFAULT_SETTINGS)
    injected["cache_limit_gb"] = 1
    manager = ScreenshotManager()
    manager._load_settings = lambda: dict(injected)  # type: ignore[method-assign]
    await manager.start()
    try:
        movie1 = env.add_movie(video1)
        env.set_last_viewed(movie1, "2020-01-01T00:00:00+00:00")
        env.set_category(movie1, "keep")
        assert manager.enqueue([movie1], 50) == 1
        first = await wait_terminated(env, movie1)
        assert first is not None and first["screenshot_status"] == "ready"
        after_first = manager.cache_stats()
        assert after_first["bytes"] > 0, after_first
        limit_bytes = max(1024, int(after_first["bytes"] * 1.4))
        injected["cache_limit_gb"] = limit_bytes / (1024 * 1024 * 1024)

        movie2 = env.add_movie(video2)
        env.set_last_viewed(movie2, "2026-01-01T00:00:00+00:00")
        assert manager.enqueue([movie2], 50) == 1
        second = await wait_terminated(env, movie2)
        assert second is not None and second["screenshot_status"] == "ready"
        # 清理在完成回调里同步执行，等待最旧影片被清理
        assert await wait_until(
            lambda: (movie_state(env, movie1) or {}).get("screenshot_status")
            == "pending",
            30,
        ), movie_state(env, movie1)

        oldest = movie_state(env, movie1)
        current = movie_state(env, movie2)
        assert oldest is not None
        assert oldest["screenshot_status"] == "pending"
        assert int(oldest["screenshot_count"]) == 0
        assert (
            env.scalar(
                "SELECT COUNT(*) FROM screenshots WHERE movie_id = ?", (movie1,)
            )
            == 0
        )
        assert not (Path(config.SCREENSHOT_DIR) / str(movie1)).exists()
        # 只删截图，不删影片记录/分类
        assert env.scalar("SELECT COUNT(*) FROM movies WHERE id = ?", (movie1,)) == 1
        assert env.scalar("SELECT category FROM movies WHERE id = ?", (movie1,)) == "keep"

        # 当前影片受保护，截图保留
        assert current is not None
        assert current["screenshot_status"] == "ready"
        assert int(current["screenshot_count"]) == 9
        assert (Path(config.SCREENSHOT_DIR) / str(movie2)).is_dir()

        stats = manager.cache_stats()
        assert stats["bytes"] <= limit_bytes
        assert stats["bytes"] <= int(limit_bytes * 0.9) + 4096
        print(
            f"\n[容量清理] 上限 {limit_bytes} 字节，清理后 {stats['bytes']} 字节，"
            f"删除 1 部旧影片缓存并保留当前影片"
        )
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# clear_movie
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_clear_movie_removes_cache_and_can_queue_again() -> None:
    env = EngineEnv()
    try:
        video = env.media / "测试影片C.mp4"
        make_video(video)
        asyncio.run(_scenario_clear_movie(env, video))
    finally:
        env.cleanup()


async def _scenario_clear_movie(env: EngineEnv, video: Path) -> None:
    manager = ScreenshotManager()
    await manager.start()
    try:
        movie_id = env.add_movie(video)
        assert manager.enqueue([movie_id], 0) == 1
        first = await wait_terminated(env, movie_id)
        assert first is not None and first["screenshot_status"] == "ready"
        shot_dir = Path(config.SCREENSHOT_DIR) / str(movie_id)
        assert shot_dir.is_dir()

        result = manager.clear_movie(movie_id, queue_again=True)
        assert result["deleted_images"] == 9
        assert result["deleted_movies"] == 1
        assert not shot_dir.exists()
        assert (
            env.scalar(
                "SELECT COUNT(*) FROM screenshots WHERE movie_id = ?", (movie_id,)
            )
            == 0
        )
        cleared = movie_state(env, movie_id)
        assert cleared is not None
        assert cleared["screenshot_status"] == "pending"
        assert int(cleared["screenshot_count"]) == 0
        assert cleared["screenshot_sig"] is None
        assert (
            env.scalar(
                "SELECT COUNT(*) FROM screenshot_jobs WHERE movie_id = ?", (movie_id,)
            )
            == 1
        )

        # queue_again=True：重新排队并再生成
        def regenerated() -> bool:
            state = movie_state(env, movie_id)
            return (
                state is not None
                and state["screenshot_status"] == "ready"
                and int(state["screenshot_count"]) == 9
                and env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0
            )

        suffix = ".webp" if manager._webp_ok else ".jpg"
        assert await wait_until(regenerated, 60), movie_state(env, movie_id)
        assert len(list(shot_dir.glob(f"*{suffix}"))) == 9
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# 生成过程中 clear_movie：旧任务必须放弃结果，不能覆盖清理后的状态
# ---------------------------------------------------------------------------


@needs_ffmpeg
def test_clear_during_generation_abandons_stale_job() -> None:
    env = EngineEnv()
    try:
        video = env.media / "并发清理.mp4"
        make_video(video)
        asyncio.run(_scenario_clear_during_generation(env, video))
    finally:
        env.cleanup()


async def _scenario_clear_during_generation(env: EngineEnv, video: Path) -> None:
    manager = ScreenshotManager()
    await manager.start()
    try:
        movie_id = env.add_movie(video)
        gate = asyncio.Event()
        started = asyncio.Event()
        calls = {"render": 0}
        original = manager._render_chunk

        async def gated_render(movie_id_, source, indices, timestamps, width, quality):  # type: ignore[no-untyped-def]
            calls["render"] += 1
            if calls["render"] == 1:
                started.set()
                await gate.wait()
            return await original(
                movie_id_, source, indices, timestamps, width, quality
            )

        manager._render_chunk = gated_render  # type: ignore[method-assign]
        assert manager.enqueue([movie_id], 0) == 1
        assert await wait_until(lambda: started.is_set(), 20)

        # 任务正在等待第一条 FFmpeg 命令；此时清空该片缓存
        cleared = manager.clear_movie(movie_id, queue_again=False)
        assert cleared["deleted_images"] == 0
        gate.set()
        # 旧任务跑完后必须放弃结果
        assert await wait_until(
            lambda: env.scalar("SELECT COUNT(*) FROM screenshot_jobs") == 0
            and manager._active_count == 0,
            30,
        )
        state = movie_state(env, movie_id)
        assert state is not None
        assert state["screenshot_status"] == "pending"
        assert int(state["screenshot_count"]) == 0
        assert (
            env.scalar(
                "SELECT COUNT(*) FROM screenshots WHERE movie_id = ?", (movie_id,)
            )
            == 0
        )
        shot_dir = Path(config.SCREENSHOT_DIR) / str(movie_id)
        assert not shot_dir.exists() or not any(shot_dir.iterdir()), list(
            shot_dir.iterdir()
        )
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# stop() 取消并恢复 running 任务
# ---------------------------------------------------------------------------


def test_stop_requeues_running_job() -> None:
    env = EngineEnv()
    try:
        asyncio.run(_scenario_stop(env))
    finally:
        env.cleanup()


async def _scenario_stop(env: EngineEnv) -> None:
    manager = ScreenshotManager()
    started = asyncio.Event()

    async def slow_run_job(job) -> bool:  # type: ignore[no-untyped-def]
        started.set()
        await asyncio.sleep(60)
        return True

    manager._run_job = slow_run_job  # type: ignore[method-assign]
    await manager.start()
    try:
        movie_id = env.add_movie(env.media / "停止测试.mp4")
        assert manager.enqueue([movie_id], 0) == 1
        assert await wait_until(lambda: started.is_set(), 20)
        running = env.one(
            "SELECT status, attempts FROM screenshot_jobs WHERE movie_id = ?",
            (movie_id,),
        )
        assert running is not None and running["status"] == "running"

        await manager.stop()

        requeued = env.one(
            "SELECT status, attempts FROM screenshot_jobs WHERE movie_id = ?",
            (movie_id,),
        )
        assert requeued is not None
        assert requeued["status"] == "queued"
        assert int(requeued["attempts"]) == 0
        state = movie_state(env, movie_id)
        assert state is not None
        assert state["screenshot_status"] in ("pending", "partial")
        status = manager.status()
        assert status["running"] is False
        assert status["active"] == 0
        assert status["queued"] == 1
        assert status["running_jobs"] == 0
    finally:
        if manager._running:
            await manager.stop()


@needs_ffmpeg
def test_native_resolution_portrait_not_scaled() -> None:
    """竖屏原片应严格按原分辨率生成 WebP/JPEG 截图，不做固定宽度缩放。"""
    env = EngineEnv()
    try:
        video = env.media / "竖屏原片.mp4"
        make_video(video, duration=6.0, size="360x640")
        asyncio.run(_scenario_native_portrait(env, video))
    finally:
        env.cleanup()


async def _scenario_native_portrait(env: EngineEnv, video: Path) -> None:
    manager = ScreenshotManager()
    await manager.start()
    try:
        movie_id = env.add_movie(video)
        assert manager.enqueue([movie_id], 0) == 1
        final = await wait_terminated(env, movie_id)
        assert final is not None and final["screenshot_status"] == "ready", final
        rows = db.get_conn().execute(
            "SELECT path, width, height FROM screenshots WHERE movie_id = ? ORDER BY idx",
            (movie_id,),
        ).fetchall()
        assert len(rows) == 9
        for row in rows:
            assert int(row["width"]) == 360
            assert int(row["height"]) == 640
            assert read_image_size(Path(row["path"])) == (360, 640)
    finally:
        await manager.stop()


@needs_ffmpeg
def test_legacy_jpeg_cache_is_reused_without_rebuild() -> None:
    """已有旧 .jpg 缓存的影片在新 WebP 设置下应直接复用，不强制转码或重截。"""
    env = EngineEnv()
    try:
        video = env.media / "旧缓存兼容.mp4"
        make_video(video, duration=8.0, size="640x360")
        asyncio.run(_scenario_legacy_jpeg_reuse(env, video))
    finally:
        env.cleanup()


async def _scenario_legacy_jpeg_reuse(env: EngineEnv, video: Path) -> None:
    movie_id = env.add_movie(video, duration=8.0)
    shot_dir = Path(config.SCREENSHOT_DIR) / str(movie_id)
    shot_dir.mkdir(parents=True, exist_ok=True)
    # 写入合法且满足 SCREENSHOT_MIN_BYTES(>=512B) 的 1x1 JPEG 作为历史旧图，并登记到 screenshots 表（模拟旧版 v1 签名）。
    tiny_jpg = (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
        + b"\xff\xfe\x02\x5a"
        + (b"\x00" * 600)
        + b"\xff\xd9"
    )
    stamp = "2026-01-01T00:00:00+00:00"
    with db.transaction() as tx:
        for idx in range(9):
            p = shot_dir / f"{idx}.jpg"
            p.write_bytes(tiny_jpg)
            tx.execute(
                """
                INSERT INTO screenshots
                    (movie_id, idx, path, width, height, bytes, created_at)
                VALUES (?, ?, ?, 1, 1, ?, ?)
                """,
                (movie_id, idx, str(p), len(tiny_jpg), stamp),
            )
        tx.execute(
            """
            UPDATE movies
            SET screenshot_status = 'ready', screenshot_count = 9, screenshot_sig = 'v1:9:480:8'
            WHERE id = ?
            """,
            (movie_id,),
        )

    manager = ScreenshotManager()
    await manager.start()
    try:
        render_calls: list[list[int]] = []
        original_render = manager._render_command

        async def recording_render(movie_id_, source, indices, timestamps, width, quality):  # type: ignore[no-untyped-def]
            render_calls.append(list(indices))
            return await original_render(
                movie_id_, source, indices, timestamps, width, quality
            )

        manager._render_command = recording_render  # type: ignore[method-assign]
        assert manager.enqueue([movie_id], 0) == 1
        assert await wait_jobs_empty(env, 30)
        assert render_calls == []
        state = movie_state(env, movie_id)
        assert state is not None and state["screenshot_status"] == "ready"
        assert int(state["screenshot_count"]) == 9
        assert sorted(p.name for p in shot_dir.glob("*.jpg")) == [
            f"{i}.jpg" for i in range(9)
        ]
        assert list(shot_dir.glob("*.webp")) == []
    finally:
        await manager.stop()
