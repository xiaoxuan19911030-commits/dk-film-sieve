"""scanning 引擎（backend/app/scanner.py）测试。

不访问真实媒体：所有媒体目录、数据库、截图缓存都位于 pytest 的临时目录中。
运行方式（项目根目录）::

    .\\.venv\\Scripts\\python.exe -m pytest backend/tests/test_scanner_engine.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config, db, scanner, settings_service, utils  # noqa: E402


# ---------------------------------------------------------------------------
# 测试环境
# ---------------------------------------------------------------------------


class Env:
    """一个隔离的临时运行环境。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.media_root = root / "media"
        self.data_dir = root / "data"
        self.db_path = self.data_dir / "app.db"
        self.screenshot_dir = self.data_dir / "screenshots"

    # -- 目录 / 文件 --------------------------------------------------
    def add_directory(self, path: Path, name: str | None = None) -> int:
        stamp = utils.now_iso()
        with db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO directories(name, path, created_at, updated_at) VALUES(?,?,?,?)",
                (name or path.name, str(path), stamp, stamp),
            )
            return int(cursor.lastrowid)

    def make_dir(self, relative: str, register: bool = True) -> Path:
        target = self.media_root / relative
        target.mkdir(parents=True, exist_ok=True)
        if register:
            self.add_directory(target)
        return target

    def make_video(
        self,
        relative: str,
        content: bytes | None = None,
        mtime: float | None = None,
    ) -> Path:
        target = self.media_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if content is not None else b"\x00" * 1024)
        if mtime is not None:
            os.utime(target, (mtime, mtime))
        return target

    # -- 数据库查询 ---------------------------------------------------
    def rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in db.get_conn().execute(sql, params).fetchall()]

    def movies(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM movies ORDER BY id")

    def movie_by_filename(self, filename: str) -> dict[str, Any]:
        found = [row for row in self.movies() if row["filename"] == filename]
        assert len(found) == 1, f"期望恰好一部 {filename}，实际 {found}"
        return found[0]

    def jobs(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM screenshot_jobs ORDER BY movie_id")

    def scan_runs(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM scan_runs ORDER BY id")

    def screenshots(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM screenshots ORDER BY movie_id, idx")

    def update_movie(self, movie_id: int, **fields: Any) -> None:
        allowed = {
            "category",
            "missing",
            "screenshot_status",
            "screenshot_count",
            "screenshot_sig",
            "screenshot_error",
            "classified_at",
            "duration",
        }
        keys = [key for key in fields if key in allowed]
        assert keys, "update_movie 需要至少一个合法字段"
        assignments = ", ".join(f"{key}=?" for key in keys)
        with db.transaction() as conn:
            conn.execute(
                f"UPDATE movies SET {assignments} WHERE id=?",
                tuple(fields[key] for key in keys) + (int(movie_id),),
            )

    def add_screenshot(
        self,
        movie_id: int,
        index: int,
        payload: bytes = b"jpeg-bytes",
    ) -> Path:
        shot_dir = self.screenshot_dir / str(movie_id)
        shot_dir.mkdir(parents=True, exist_ok=True)
        target = shot_dir / f"{index}.jpg"
        target.write_bytes(payload)
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                (movie_id, index, str(target), 640, 360, len(payload), utils.now_iso()),
            )
        return target


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    root = tmp_path / "dk-scan-test"
    root.mkdir()
    environment = Env(root)
    environment.media_root.mkdir()
    monkeypatch.setattr(config, "MEDIA_ROOT", environment.media_root)
    monkeypatch.setattr(config, "DATA_DIR", environment.data_dir)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", environment.screenshot_dir)
    monkeypatch.setattr(config, "LOG_DIR", environment.data_dir / "logs")
    monkeypatch.setattr(config, "DB_PATH", environment.db_path)

    db.close_thread_connection()
    db.set_db_path(environment.db_path)
    db.init_db()
    try:
        yield environment
    finally:
        db.close_thread_connection()


# ---------------------------------------------------------------------------
# 扫描辅助
# ---------------------------------------------------------------------------


def scan_once(env: Env, mode: str = "incremental", timeout: float = 30.0) -> dict[str, Any]:
    """在全新事件循环中跑一次扫描并等待完成，返回最终 status()。"""

    async def _run() -> dict[str, Any]:
        manager = scanner.ScanManager()
        try:
            result = await manager.start_scan(mode)
            assert result["status"] == "started", result
            return await _wait_for_scan(manager, result["job_id"], timeout)
        finally:
            await manager.stop()

    return asyncio.run(_run())


async def _wait_for_scan(
    manager: scanner.ScanManager,
    job_id: int,
    timeout: float = 30.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = manager.status()
        if not status["running"] and status.get("job_id") == job_id:
            return status
        await asyncio.sleep(0.005)
    raise AssertionError(f"等待扫描完成超时：{manager.status()}")


def _set_settings(**values: Any) -> None:
    settings_service.save_settings(values)


# ---------------------------------------------------------------------------
# 多目录 / 递归 / 扩展名 / 过滤
# ---------------------------------------------------------------------------


def test_scan_multi_dir_recursive_extension_and_filters(env: Env) -> None:
    env.make_dir("电影")
    env.make_dir("剧集")
    env.make_video("电影/a.MKV", content=b"A" * 1024)  # 大写扩展名
    env.make_video("电影/sub/b.mp4", content=b"B" * 2048)
    env.make_video("电影/sub/deeper/c.m2ts", content=b"C" * 4096)
    env.make_video("剧集/sub/电视剧第一集.rmvb", content=b"D" * 1024)
    # 非视频扩展名
    env.make_video("电影/notes.txt")
    env.make_video("电影/poster.jpg")
    env.make_video("电影/movie.part")
    # 隐藏目录 / 系统目录（含视频也不能被识别）
    env.make_video("电影/.hidden/secret.mp4")
    env.make_video("电影/@eaDir/thumb.mp4")
    env.make_video("电影/#recycle/recycled.mkv")
    env.make_video("电影/.snapshot/snapshot.mp4")
    # 未注册目录不扫描
    env.make_video("未注册/ignored.mp4")
    # 隐藏文件（资源叉）不识别
    env.make_video("电影/._a.MKV")

    # 符号链接：文件与目录都不能被跟随（无权限创建链接时跳过该断言）。
    outside = env.root / "outside"
    outside.mkdir()
    (outside / "outside.mp4").write_bytes(b"X" * 1024)
    try:
        os.symlink(outside / "outside.mp4", env.media_root / "电影" / "link.mp4")
        os.symlink(outside, env.media_root / "电影" / "linkdir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pass

    status = scan_once(env)
    assert status["phase"] == "finished"
    assert status["error"] is None
    assert status["scanned"] == 4
    assert status["added"] == 4
    assert status["updated"] == 0
    assert status["missing"] == 0

    movies = env.movies()
    assert len(movies) == 4
    assert {row["filename"] for row in movies} == {
        "a.MKV",
        "b.mp4",
        "c.m2ts",
        "电视剧第一集.rmvb",
    }
    for row in movies:
        assert row["category"] == "unclassified"
        assert row["missing"] == 0
        assert row["screenshot_status"] == "pending"
        assert row["screenshot_count"] == 0
        assert Path(row["path"]).is_absolute()
    expected_paths = {
        str(env.media_root / "电影" / "a.MKV"),
        str(env.media_root / "电影" / "sub" / "b.mp4"),
        str(env.media_root / "电影" / "sub" / "deeper" / "c.m2ts"),
        str(env.media_root / "剧集" / "sub" / "电视剧第一集.rmvb"),
    }
    assert {row["path"] for row in movies} == expected_paths
    assert "link.mp4" not in {row["filename"] for row in movies}

    jobs = env.jobs()
    assert len(jobs) == 4
    assert {job["status"] for job in jobs} == {"queued"}
    assert {job["priority"] for job in jobs} == {scanner.SCAN_ENQUEUE_PRIORITY}
    assert {row["id"] for row in env.movies()} == {job["movie_id"] for job in jobs}

    runs = env.scan_runs()
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    assert runs[0]["finished_at"]
    assert runs[0]["mode"] == "incremental"


def test_invalid_and_unavailable_directories_are_skipped(env: Env) -> None:
    outside = env.root / "outside-media"
    outside.mkdir()
    (outside / "outside.mp4").write_bytes(b"X" * 1024)
    env.add_directory(outside)  # MEDIA_ROOT 之外，必须跳过
    env.add_directory(env.media_root / "不存在的目录")  # 不存在，必须跳过
    env.make_dir("ok")
    env.make_video("ok/ok.mp4")

    status = scan_once(env)
    assert status["phase"] == "finished"
    assert status["scanned"] == 1
    assert [row["filename"] for row in env.movies()] == ["ok.mp4"]


# ---------------------------------------------------------------------------
# 重扫 / 分类保留 / 扫描去重
# ---------------------------------------------------------------------------


def test_rescan_keeps_ids_categories_and_does_not_duplicate(env: Env) -> None:
    env.make_dir("lib")
    env.make_video("lib/a.mp4")
    env.make_video("lib/b.mkv")
    first = scan_once(env)
    assert first["added"] == 2

    a = env.movie_by_filename("a.mp4")
    b = env.movie_by_filename("b.mkv")
    env.update_movie(a["id"], category="keep", classified_at=utils.now_iso())
    env.update_movie(b["id"], category="trash", classified_at=utils.now_iso())

    env.make_video("lib/c.avi")
    second = scan_once(env)
    assert second["scanned"] == 3
    assert second["added"] == 1
    assert second["updated"] == 0
    assert second["missing"] == 0

    movies = env.movies()
    assert len(movies) == 3
    assert len({row["path"] for row in movies}) == 3
    a_after = env.movie_by_filename("a.mp4")
    b_after = env.movie_by_filename("b.mkv")
    assert a_after["id"] == a["id"] and a_after["category"] == "keep"
    assert b_after["id"] == b["id"] and b_after["category"] == "trash"
    assert a_after["directory_id"] == a["directory_id"]
    assert b_after["classified_at"] is not None
    assert a_after["missing"] == 0 and b_after["missing"] == 0

    # 连续重扫仍不产生重复、不会重置分类
    third = scan_once(env)
    assert third["added"] == 0
    assert len(env.movies()) == 3
    assert env.movie_by_filename("a.mp4")["category"] == "keep"
    assert env.movie_by_filename("b.mkv")["category"] == "trash"

    # 待生成截图的影片若任务丢失，重扫会补建（ON CONFLICT DO NOTHING）
    with db.transaction() as conn:
        conn.execute("DELETE FROM screenshot_jobs")
    scan_once(env)
    jobs = env.jobs()
    assert len(jobs) == 3
    assert {job["movie_id"] for job in jobs} == {row["id"] for row in env.movies()}


def test_overlapping_directories_do_not_duplicate_movies(env: Env) -> None:
    root = env.make_dir("root")
    env.make_dir("root/sub")
    env.make_video("root/sub/x.mp4")

    status = scan_once(env)
    assert status["scanned"] == 1
    assert status["added"] == 1
    assert len(env.movies()) == 1

    status = scan_once(env)
    assert status["scanned"] == 1
    assert status["added"] == 0
    assert status["missing"] == 0
    assert len(env.movies()) == 1
    # 已存在记录的目录绑定不会被重复配置打乱
    directory_rows = env.rows("SELECT id, path FROM directories ORDER BY id")
    root_id = next(row["id"] for row in directory_rows if row["path"] == str(root))
    sub_id = next(row["id"] for row in directory_rows if row["path"] == str(root / "sub"))
    assert env.movies()[0]["directory_id"] in {root_id, sub_id}


# ---------------------------------------------------------------------------
# missing / 恢复
# ---------------------------------------------------------------------------


def test_missing_then_reappear_keeps_category_and_requeues(env: Env) -> None:
    env.make_dir("lib")
    video = env.make_video("lib/a.mkv")
    scan_once(env)
    movie = env.movie_by_filename("a.mkv")
    env.update_movie(movie["id"], category="keep", classified_at=utils.now_iso())
    original_mtime = os.stat(video).st_mtime
    original_size = os.path.getsize(video)

    # 文件消失 -> missing=1，分类保留，不再排队截图
    video.unlink()
    status = scan_once(env)
    assert status["missing"] == 1
    gone = env.movie_by_filename("a.mkv")
    assert gone["id"] == movie["id"]
    assert gone["missing"] == 1
    assert gone["category"] == "keep"
    assert env.jobs() == []

    # 重新出现（内容不变）-> missing=0，分类/截图状态保留，不重复建 job
    env.make_video("lib/a.mkv", content=b"\x00" * original_size, mtime=original_mtime)
    env.update_movie(movie["id"], screenshot_status="ready", screenshot_count=9, screenshot_sig="v1:9:640:8")
    status = scan_once(env)
    assert status["missing"] == 0
    restored = env.movie_by_filename("a.mkv")
    assert restored["id"] == movie["id"]
    assert restored["missing"] == 0
    assert restored["category"] == "keep"
    assert restored["screenshot_status"] == "ready"
    assert env.jobs() == []


def test_readded_directory_restores_category_instead_of_inserting(env: Env) -> None:
    lib = env.make_dir("lib")
    env.make_video("lib/a.mkv")
    scan_once(env)
    movie = env.movie_by_filename("a.mkv")
    env.update_movie(movie["id"], category="keep", classified_at=utils.now_iso())
    dir_row = env.rows("SELECT id FROM directories WHERE path=?", (str(lib),))[0]

    # 模拟 API 删除目录配置：删除目录行（FK ON DELETE SET NULL），相关影片隐藏为 missing。
    with db.transaction() as conn:
        conn.execute("UPDATE movies SET missing=1 WHERE directory_id=?", (dir_row["id"],))
        conn.execute("DELETE FROM directories WHERE id=?", (dir_row["id"],))
    orphan = env.movie_by_filename("a.mkv")
    assert orphan["directory_id"] is None
    assert orphan["missing"] == 1
    assert orphan["category"] == "keep"

    # 重新添加同一路径后扫描：恢复原记录（id/分类/截图状态），不能插入新的 unclassified 记录。
    new_dir_id = env.add_directory(lib)
    status = scan_once(env)
    assert status["added"] == 0
    assert status["missing"] == 0
    restored = env.movie_by_filename("a.mkv")
    assert restored["id"] == movie["id"]
    assert restored["category"] == "keep"
    assert restored["missing"] == 0
    assert restored["directory_id"] == new_dir_id
    assert len(env.movies()) == 1


def test_unavailable_directory_does_not_mark_movies_missing(env: Env) -> None:
    lib = env.make_dir("lib")
    env.make_video("lib/a.mp4")
    scan_once(env)
    assert env.movies()[0]["missing"] == 0

    # 模拟 NAS 未挂载/目录暂时不可用：目录行还在，但扫描时应跳过且不误标 missing。
    offline = env.media_root / "lib-offline"
    os.rename(lib, offline)
    status = scan_once(env)
    assert status["phase"] == "finished"
    assert status["scanned"] == 0
    assert status["missing"] == 0
    assert env.movies()[0]["missing"] == 0
    os.rename(offline, lib)


# ---------------------------------------------------------------------------
# 文件变更：截图记录/缓存清理 + 重新排队
# ---------------------------------------------------------------------------


def test_file_change_resets_screenshot_state_and_cache(env: Env) -> None:
    env.make_dir("lib")
    video = env.make_video("lib/a.mkv", content=b"A" * 4096)
    env.make_video("lib/other.mp4", content=b"O" * 1024)
    scan_once(env)
    movie = env.movie_by_filename("a.mkv")
    other = env.movie_by_filename("other.mp4")
    movie_id = movie["id"]
    env.update_movie(
        movie_id,
        category="keep",
        screenshot_status="ready",
        screenshot_count=2,
        screenshot_sig="v1:9:640:8",
        classified_at=utils.now_iso(),
    )
    first_shot = env.add_screenshot(movie_id, 0)
    second_shot = env.add_screenshot(movie_id, 1)
    # 模拟截图任务已经处理完（job 行被 runner 删除）
    with db.transaction() as conn:
        conn.execute("DELETE FROM screenshot_jobs WHERE movie_id=?", (movie_id,))
    assert first_shot.exists() and second_shot.exists()

    # 截图目录之外的“哨兵”文件：扫描绝不能删除它
    sentinel = env.data_dir / "keep-me.bin"
    sentinel.write_bytes(b"sentinel")
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (other["id"], 0, str(sentinel), 0, 0, 8, utils.now_iso()),
        )

    # 修改文件：size 和 mtime 都变化
    original_mtime = os.stat(video).st_mtime
    video.write_bytes(b"B" * 8192)
    os.utime(video, (original_mtime + 120.0, original_mtime + 120.0))

    status = scan_once(env)
    assert status["updated"] == 1
    changed = env.movie_by_filename("a.mkv")
    assert changed["id"] == movie_id
    assert changed["category"] == "keep"
    assert changed["missing"] == 0
    assert changed["size"] == 8192
    assert abs(float(changed["mtime"]) - (original_mtime + 120.0)) < 1e-3
    assert changed["screenshot_status"] == "pending"
    assert changed["screenshot_count"] == 0
    assert changed["screenshot_sig"] is None
    assert changed["screenshot_error"] is None

    assert env.rows("SELECT * FROM screenshots WHERE movie_id=?", (movie_id,)) == []
    assert not first_shot.exists()
    assert not second_shot.exists()
    assert not (env.screenshot_dir / str(movie_id)).exists()
    assert sentinel.exists(), "扫描不得删除截图目录之外的任何文件"
    # 未变更影片的截图记录不受影响
    assert len(env.rows("SELECT * FROM screenshots WHERE movie_id=?", (other["id"],))) == 1

    jobs = {int(job["movie_id"]): job for job in env.jobs()}
    assert movie_id in jobs
    assert jobs[movie_id]["status"] == "queued"
    assert jobs[movie_id]["attempts"] == 0


def test_mtime_only_change_also_resets_screenshots(env: Env) -> None:
    env.make_dir("lib")
    video = env.make_video("lib/a.mp4", content=b"S" * 1024)
    scan_once(env)
    movie = env.movie_by_filename("a.mp4")
    env.update_movie(movie["id"], screenshot_status="ready", screenshot_count=9)
    env.add_screenshot(movie["id"], 0)

    mtime = os.stat(video).st_mtime
    os.utime(video, (mtime + 60.0, mtime + 60.0))

    status = scan_once(env)
    assert status["updated"] == 1
    changed = env.movie_by_filename("a.mp4")
    assert changed["screenshot_status"] == "pending"
    assert changed["size"] == 1024
    assert env.screenshots() == []
    assert not (env.screenshot_dir / str(movie["id"])).exists()
    assert [job["movie_id"] for job in env.jobs()] == [movie["id"]]


# ---------------------------------------------------------------------------
# 手动 / 自动扫描互斥
# ---------------------------------------------------------------------------


def _slow_walker(monkeypatch: pytest.MonkeyPatch, delay: float = 0.03) -> None:
    original = scanner.iter_video_files

    def slow(root, cancel_event=None):
        for item in original(root, cancel_event):
            time.sleep(delay)
            yield item

    monkeypatch.setattr(scanner, "iter_video_files", slow)


def test_startup_scan_and_manual_scan_are_mutually_exclusive(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.make_dir("lib")
    for index in range(15):
        env.make_video(f"lib/v{index:02d}.mp4", content=b"V" * 128)
    _slow_walker(monkeypatch, delay=0.03)
    _set_settings(scan_on_startup=True, auto_scan_enabled=False)

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        try:
            await manager.start()
            status = manager.status()
            assert status["running"] is True
            assert status["phase"] == "scanning"
            job_id = status["job_id"]
            assert job_id is not None

            second = await manager.start_scan("incremental")
            assert second["status"] == "already_running"
            assert second["job_id"] == job_id

            final = await _wait_for_scan(manager, job_id)
            assert final["phase"] == "finished"
            assert final["scanned"] == 15
            assert final["added"] == 15
            assert len(env.scan_runs()) == 1, "同一时刻只能有一个扫描任务"

            # 上一次结束后可以再次手动扫描
            again = await manager.start_scan("full")
            assert again["status"] == "started"
            final2 = await _wait_for_scan(manager, again["job_id"])
            assert final2["phase"] == "finished"
            assert final2["mode"] == "full"
            assert len(env.scan_runs()) == 2
        finally:
            await manager.stop()

    asyncio.run(_scenario())


def test_stop_interrupts_running_scan(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.make_dir("lib")
    for index in range(40):
        env.make_video(f"lib/v{index:02d}.mp4", content=b"S" * 64)
    _slow_walker(monkeypatch, delay=0.03)

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        result = await manager.start_scan("incremental")
        assert result["status"] == "started"
        await asyncio.sleep(0.1)
        assert manager.status()["running"] is True
        await manager.stop()

    asyncio.run(_scenario())
    runs = env.scan_runs()
    assert runs[-1]["status"] == "interrupted"
    assert runs[-1]["finished_at"]


def test_start_with_disabled_settings_does_not_scan(env: Env) -> None:
    env.make_dir("lib")
    env.make_video("lib/a.mp4")
    _set_settings(scan_on_startup=False, auto_scan_enabled=False)
    assert env.scan_runs() == []

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        try:
            await manager.start()
            await asyncio.sleep(0.05)
            assert env.scan_runs() == []
            status = manager.status()
            assert status["phase"] == "idle"
            assert status["auto_enabled"] is False
            assert status["next_scan_at"] is None
        finally:
            await manager.stop()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 自动扫描循环
# ---------------------------------------------------------------------------


def test_auto_scan_loop_runs_without_restart(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.make_dir("lib")
    env.make_video("lib/a.mp4")
    _set_settings(scan_on_startup=False, auto_scan_enabled=True)
    # 生产最小间隔 1 分钟；测试里缩短到 0.2 秒验证循环确实会触发。
    monkeypatch.setattr(
        scanner.ScanManager, "_interval_seconds", lambda self, settings: 0.2
    )

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        try:
            await manager.start()
            status = manager.status()
            assert status["auto_enabled"] is True
            assert status["next_scan_at"] is not None
            assert status["running"] is False

            deadline = time.monotonic() + 8.0
            completed: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                runs = env.scan_runs()
                finished = [run for run in runs if run["status"] == "completed"]
                if finished:
                    completed = finished[-1]
                    break
                await asyncio.sleep(0.02)
            assert completed is not None, "自动扫描循环没有按计划启动扫描"
            assert env.movies(), "自动扫描完成后应已写入影片"
            next_deadline = time.monotonic() + 2.0
            next_at = manager.status()["next_scan_at"]
            while next_at is None and time.monotonic() < next_deadline:
                await asyncio.sleep(0.01)
                next_at = manager.status()["next_scan_at"]
            assert next_at is not None, "自动扫描完成后应重新计算 next_scan_at"
        finally:
            await manager.stop()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# 重启恢复 / 异常处理 / 进度
# ---------------------------------------------------------------------------


def test_startup_marks_interrupted_scan(env: Env) -> None:
    _set_settings(scan_on_startup=False, auto_scan_enabled=False)
    stamp = utils.now_iso()
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO scan_runs(mode, status, started_at) VALUES('incremental','running',?)",
            (stamp,),
        )
        running_id = int(cursor.lastrowid)

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        try:
            await manager.start()
            status = manager.status()
            assert status["running"] is False
            assert status["phase"] == "interrupted"
            assert status["job_id"] == running_id
            row = env.scan_runs()[-1]
            assert row["id"] == running_id
            assert row["status"] == "interrupted"
            assert row["finished_at"]
        finally:
            await manager.stop()

    asyncio.run(_scenario())


def test_scan_failure_marks_run_failed_and_recovers(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.make_dir("lib")
    env.make_video("lib/a.mp4")

    def broken_walker(root, cancel_event=None):
        raise RuntimeError("模拟目录遍历崩溃")
        yield  # pragma: no cover - 让函数成为生成器

    with monkeypatch.context() as context:
        context.setattr(scanner, "iter_video_files", broken_walker)
        failed = scan_once(env)
    assert failed["running"] is False
    assert failed["phase"] == "failed"
    assert failed["error"] and "模拟目录遍历崩溃" in failed["error"]

    runs = env.scan_runs()
    assert runs[-1]["status"] == "failed"
    assert runs[-1]["finished_at"]
    assert "模拟目录遍历崩溃" in (runs[-1]["error"] or "")

    # 失败不会让进程/引擎卡死：后续扫描可以正常完成
    recovered = scan_once(env)
    assert recovered["phase"] == "finished"
    assert len(env.movies()) == 1


def test_scan_progress_is_persisted_while_running(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.make_dir("many")
    for index in range(150):
        env.make_video(f"many/v{index:03d}.mp4", content=b"M" * 64)
    original = scanner.iter_video_files

    def slow(root, cancel_event=None):
        for item in original(root, cancel_event):
            time.sleep(0.008)
            yield item

    monkeypatch.setattr(scanner, "iter_video_files", slow)

    async def _scenario() -> None:
        manager = scanner.ScanManager()
        try:
            result = await manager.start_scan("incremental")
            assert result["status"] == "started"
            job_id = int(result["job_id"])

            saw_progress: dict[str, Any] | None = None
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                status = manager.status()
                if status["running"] and status["job_id"] == job_id:
                    if status["scanned"] > 0:
                        saw_progress = status
                    if status["scanned"] >= scanner.PROGRESS_BATCH_SIZE:
                        break
                elif status["job_id"] == job_id:
                    break
                await asyncio.sleep(0.01)
            assert saw_progress is not None, "扫描进行中没有持久化进度"
            assert saw_progress["scanned"] > 0
            assert saw_progress["current_path"], "进度应包含当前扫描路径"
            assert saw_progress["started_at"]

            final = await _wait_for_scan(manager, job_id)
            assert final["phase"] == "finished"
            assert final["scanned"] == 150
            assert final["added"] == 150
            assert final["current_path"] is None
            run = env.scan_runs()[-1]
            assert run["scanned"] == 150
            assert run["added"] == 150
            assert run["status"] == "completed"
            assert run["finished_at"]
        finally:
            await manager.stop()

    asyncio.run(_scenario())


# ---------------------------------------------------------------------------
# status() 健壮性
# ---------------------------------------------------------------------------


def test_status_is_safe_and_never_raises(env: Env) -> None:
    manager = scanner.ScanManager()
    idle = manager.status()
    assert idle["running"] is False
    assert idle["phase"] == "idle"
    assert idle["job_id"] is None
    assert isinstance(idle["auto_enabled"], bool)

    # 数据库不可用时 status() 也必须返回 dict，而不是抛异常
    db.close_thread_connection()
    db.set_db_path(env.data_dir / "not-initialized" / "missing.db")
    try:
        broken = manager.status()
        assert isinstance(broken, dict)
        assert broken["running"] is False
        assert broken["phase"] == "idle"
        assert broken["error"]
    finally:
        db.close_thread_connection()
        db.set_db_path(env.db_path)
        db.close_thread_connection()
