"""安全删除引擎测试。

安全约束：所有用例只使用 pytest ``tmp_path`` 下的临时 ``MEDIA_ROOT`` / ``DATA_DIR``
和临时文件，绝不触碰真实媒体或真实数据库。

运行：``.\\.venv\\Scripts\\python.exe -m pytest backend/tests/test_delete_engine.py -q``
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config, db, deleter  # noqa: E402
from app.deleter import DeleteManager  # noqa: E402

TIMESTAMP = "2026-01-01T00:00:00+00:00"
TERMINAL_STATUSES = frozenset({"completed", "partial", "failed"})
PAYLOAD_PREFIX = b"DK-FILM-DELETE-ENGINE-TEST:"


# ----------------------------------------------------------------------
# 临时环境
# ----------------------------------------------------------------------
class EngineEnv:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.data = base / "data"
        self.media = base / "media"
        self.screenshots = self.data / "screenshots"
        self.logs = self.data / "logs"

    @property
    def db_path(self) -> Path:
        return self.data / "app.db"


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> EngineEnv:
    """把 config/db 指向临时目录；结束后恢复 db 路径，避免影响其它测试模块。"""
    test_env = EngineEnv(tmp_path)
    test_env.data.mkdir(parents=True, exist_ok=True)
    test_env.media.mkdir(parents=True, exist_ok=True)
    previous_db_path = db.get_db_path()

    monkeypatch.setattr(config, "DATA_DIR", test_env.data)
    monkeypatch.setattr(config, "MEDIA_ROOT", test_env.media)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", test_env.screenshots)
    monkeypatch.setattr(config, "LOG_DIR", test_env.logs)

    db.set_db_path(test_env.db_path)
    db.init_db()
    try:
        yield test_env
    finally:
        db.close_thread_connection()
        db.set_db_path(previous_db_path)


# ----------------------------------------------------------------------
# 造数据辅助
# ----------------------------------------------------------------------
def add_directory(test_env: EngineEnv, relative: str = "library", name: str = "电影") -> int:
    directory = test_env.media / relative
    directory.mkdir(parents=True, exist_ok=True)
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO directories(name, path, created_at, updated_at) VALUES(?, ?, ?, ?)",
            (name, str(directory), TIMESTAMP, TIMESTAMP),
        )
        return int(cursor.lastrowid)


def write_movie(test_env: EngineEnv, relative: str = "library/movie.mkv") -> Path:
    path = test_env.media / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PAYLOAD_PREFIX + relative.encode("utf-8") + b"-" + b"x" * 2048)
    return path


def add_movie(
    test_env: EngineEnv,
    path: Path,
    category: str = "trash",
    missing: int = 0,
    directory_id: int | None = None,
    size: int | None = None,
    mtime: float | None = None,
) -> int:
    if size is None or mtime is None:
        stat = path.stat()
        size, mtime = int(stat.st_size), float(stat.st_mtime)
    with db.transaction() as conn:
        cursor = conn.execute(
            """
            INSERT INTO movies(path, directory_id, filename, size, mtime, category,
                               missing, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(path),
                directory_id,
                path.name,
                int(size),
                float(mtime),
                category,
                int(missing),
                TIMESTAMP,
                TIMESTAMP,
            ),
        )
        return int(cursor.lastrowid)


def add_many_movies(test_env: EngineEnv, amount: int) -> list[int]:
    """只插数据库行（文件不存在），用于验证大 ID 列表分块查询。"""
    now = TIMESTAMP
    rows = [
        (
            str(test_env.media / "library" / f"bulk-{index}.mkv"),
            None,
            f"bulk-{index}.mkv",
            1,
            0.0,
            "trash",
            0,
            now,
            now,
        )
        for index in range(amount)
    ]
    with db.transaction() as conn:
        conn.executemany(
            """
            INSERT INTO movies(path, directory_id, filename, size, mtime, category,
                               missing, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        return [int(row["id"]) for row in conn.execute("SELECT id FROM movies ORDER BY id")]


def add_screenshot_cache(test_env: EngineEnv, movie_id: int, amount: int = 3) -> Path:
    folder = test_env.screenshots / str(movie_id)
    folder.mkdir(parents=True, exist_ok=True)
    files: list[tuple[int, Path, int]] = []
    for index in range(amount):
        file_path = folder / f"{index}.jpg"
        data = b"\xff\xd8\xff\xe0" + b"jpg" * 128
        file_path.write_bytes(data)
        files.append((index, file_path, len(data)))
    with db.transaction() as conn:
        conn.executemany(
            """
            INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            [(movie_id, index, str(path), 640, 360, size, TIMESTAMP) for index, path, size in files],
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO screenshot_jobs(movie_id, priority, status, attempts,
                                                   not_before, created_at, updated_at)
            VALUES(?, 100, 'queued', 0, 0, ?, ?)
            """,
            (movie_id, TIMESTAMP, TIMESTAMP),
        )
    return folder


def movie_row(test_env: EngineEnv, movie_id: int) -> dict[str, Any] | None:
    row = db.get_conn().execute(
        "SELECT id, path, filename, category, missing FROM movies WHERE id=?",
        (movie_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def count_rows(table: str, where: str = "", params: tuple[Any, ...] = ()) -> int:
    sql = f"SELECT COUNT(*) FROM {table}"
    if where:
        sql += f" WHERE {where}"
    return int(db.get_conn().execute(sql, params).fetchone()[0])


def job_items(job_id: int) -> dict[int, dict[str, Any]]:
    rows = db.get_conn().execute(
        "SELECT movie_id, status, error, finished_at FROM delete_items WHERE job_id=?",
        (job_id,),
    ).fetchall()
    return {int(row["movie_id"]): dict(row) for row in rows}


def audit_rows() -> list[dict[str, Any]]:
    rows = db.get_conn().execute(
        "SELECT movie_id, path, filename, result, error, created_at FROM deletion_audit ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


# ----------------------------------------------------------------------
# 异步辅助
# ----------------------------------------------------------------------
async def wait_job(manager: DeleteManager, job_id: int, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get_job(job_id)
        if job is not None and job["status"] in TERMINAL_STATUSES:
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"删除任务 {job_id} 未在 {timeout}s 内结束：{manager.get_job(job_id)}")


async def wait_until(
    predicate: Callable[[], bool], timeout: float = 20.0, interval: float = 0.02
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("等待条件超时")


async def run_job(movie_ids: list[int]) -> tuple[dict[str, Any], dict[str, Any], DeleteManager]:
    """启动一个 manager，创建任务并等待终态，返回 (job, 终态, manager 已停止)。"""
    manager = DeleteManager()
    await manager.start()
    try:
        job = manager.create_job(movie_ids)
        done = await wait_job(manager, job["id"])
        return job, done, manager
    finally:
        await manager.stop()


def run_single_job(movie_ids: list[int]) -> tuple[dict[str, Any], dict[str, Any]]:
    job, done, _ = asyncio.run(run_job(movie_ids))
    return job, done


# ----------------------------------------------------------------------
# 1. 正常删除：只删确认过的文件，同目录其他文件完好
# ----------------------------------------------------------------------
def test_delete_confirmed_trash_file_and_keep_sibling(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    target = write_movie(env, "library/待删除.mkv")
    sibling = write_movie(env, "library/同目录保留.mkv")
    target_id = add_movie(env, target, directory_id=directory_id)
    sibling_id = add_movie(env, sibling, category="keep", directory_id=directory_id)

    job, done = run_single_job([target_id])

    job_fields = {
        "id",
        "status",
        "total",
        "processed",
        "succeeded",
        "failed",
        "created_at",
        "started_at",
        "finished_at",
        "error",
    }
    assert job_fields <= set(job)
    assert done["status"] == "completed"
    assert (done["total"], done["processed"], done["succeeded"], done["failed"]) == (1, 1, 1, 0)
    assert done["started_at"] and done["finished_at"] and done["error"] is None
    assert not target.exists()
    assert sibling.exists() and sibling.read_bytes().startswith(PAYLOAD_PREFIX)
    assert movie_row(env, target_id) is None
    kept = movie_row(env, sibling_id)
    assert kept is not None and kept["category"] == "keep"


# ----------------------------------------------------------------------
# 2. 符号链接逃逸：拒绝删除，目标文件保留
# ----------------------------------------------------------------------
def test_symlink_to_outside_file_rejected(env: EngineEnv) -> None:
    add_directory(env)
    outside = env.base / "outside"
    outside.mkdir(parents=True, exist_ok=True)
    real_target = outside / "真实目标.mkv"
    real_target.write_bytes(b"REAL-TARGET-MUST-SURVIVE")
    link = env.media / "library" / "伪装符号链接.mkv"
    try:
        os.symlink(real_target, link)
    except (OSError, NotImplementedError) as exc:  # Windows 需要管理员/开发者模式
        pytest.skip(f"当前 Windows 环境无法创建符号链接，跳过该用例：{exc}")
    assert link.is_symlink()
    link_id = add_movie(env, link)

    job, done = run_single_job([link_id])

    assert done["status"] == "failed"
    assert real_target.exists() and real_target.read_bytes() == b"REAL-TARGET-MUST-SURVIVE"
    assert link.is_symlink()
    row = movie_row(env, link_id)
    assert row is not None and row["category"] == "trash"
    item = job_items(job["id"])[link_id]
    assert item["status"] == "failed"
    assert "符号链接" in (item["error"] or "")


# ----------------------------------------------------------------------
# 3. 未配置目录 / 目录配置被移除：拒绝删除
# ----------------------------------------------------------------------
def test_file_outside_configured_directories_rejected(env: EngineEnv) -> None:
    add_directory(env, "library")
    stray = write_movie(env, "other/未配置目录.mkv")
    movie_id = add_movie(env, stray)

    job, done = run_single_job([movie_id])

    assert done["status"] == "failed"
    assert stray.exists() and stray.read_bytes().startswith(PAYLOAD_PREFIX)
    row = movie_row(env, movie_id)
    assert row is not None and row["category"] == "trash"
    item = job_items(job["id"])[movie_id]
    assert "不在用户已配置的影片目录内" in (item["error"] or "")


def test_directory_config_removed_before_processing_is_rejected(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    target = write_movie(env, "library/目录配置被移除.mkv")
    movie_id = add_movie(env, target, directory_id=directory_id)

    idle_manager = DeleteManager()
    job = idle_manager.create_job([movie_id])
    with db.transaction() as conn:
        conn.execute("DELETE FROM directories WHERE id=?", (directory_id,))
        conn.execute("UPDATE movies SET directory_id=NULL WHERE id=?", (movie_id,))

    async def scenario() -> dict[str, Any]:
        manager = DeleteManager()
        await manager.start()
        try:
            return await wait_job(manager, job["id"])
        finally:
            await manager.stop()

    done = asyncio.run(scenario())
    assert done["status"] == "failed"
    assert target.exists()
    row = movie_row(env, movie_id)
    assert row is not None and row["category"] == "trash"
    item = job_items(job["id"])[movie_id]
    assert "不在用户已配置的影片目录内" in (item["error"] or "")
    assert count_rows("deletion_audit", "result='failed'") == 1


def test_category_changed_after_job_created_is_rejected(env: EngineEnv) -> None:
    """用户创建任务后又把分类改回“保留”：必须拒绝删除，保留记录与新分类。"""
    directory_id = add_directory(env)
    target = write_movie(env, "library/分类被改回.mkv")
    movie_id = add_movie(env, target, directory_id=directory_id)

    idle_manager = DeleteManager()
    job = idle_manager.create_job([movie_id])
    with db.transaction() as conn:
        conn.execute("UPDATE movies SET category='keep' WHERE id=?", (movie_id,))

    async def scenario() -> dict[str, Any]:
        manager = DeleteManager()
        await manager.start()
        try:
            return await wait_job(manager, job["id"])
        finally:
            await manager.stop()

    done = asyncio.run(scenario())
    assert done["status"] == "failed"
    assert target.exists()
    row = movie_row(env, movie_id)
    assert row is not None and row["category"] == "keep"
    item = job_items(job["id"])[movie_id]
    assert "分类已不是" in (item["error"] or "")


# ----------------------------------------------------------------------
# 4. create_job 只接受 trash + missing=0；invalid_ids 供路由返回 400
# ----------------------------------------------------------------------
def test_create_job_rejects_non_trash_missing_and_invalid_ids(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    good = write_movie(env, "library/合法.mkv")
    good_id = add_movie(env, good, directory_id=directory_id)
    keep = write_movie(env, "library/保留.mkv")
    keep_id = add_movie(env, keep, category="keep", directory_id=directory_id)
    unclassified = write_movie(env, "library/未分类.mkv")
    unclassified_id = add_movie(
        env, unclassified, category="unclassified", directory_id=directory_id
    )
    missing = write_movie(env, "library/丢失.mkv")
    missing_id = add_movie(env, missing, missing=1, directory_id=directory_id)

    manager = DeleteManager()
    with pytest.raises(ValueError) as excinfo:
        manager.create_job([keep_id, unclassified_id, missing_id, 999999])
    assert set(excinfo.value.invalid_ids) == {
        keep_id,
        unclassified_id,
        missing_id,
        999999,
    }
    assert count_rows("delete_jobs") == 0

    # 混入合法项也整体拒绝，不产生半成品任务
    with pytest.raises(ValueError):
        manager.create_job([good_id, keep_id])
    assert count_rows("delete_jobs") == 0
    assert count_rows("delete_items") == 0

    with pytest.raises(ValueError) as empty_exc:
        manager.create_job([])
    assert empty_exc.value.invalid_ids == []

    # 去重后正常创建
    job = manager.create_job([good_id, good_id, good_id])
    assert job["status"] == "queued"
    assert job["total"] == 1
    assert count_rows("delete_items", "job_id=?", (job["id"],)) == 1


def test_create_job_handles_large_id_lists_in_chunks(env: EngineEnv) -> None:
    add_directory(env)
    ids = add_many_movies(env, 1201)
    manager = DeleteManager()

    with pytest.raises(ValueError) as excinfo:
        manager.create_job(list(ids[:1200]) + [10**9])
    assert excinfo.value.invalid_ids == [10**9]
    assert count_rows("delete_jobs") == 0

    job = manager.create_job(ids)
    assert job["total"] == 1201
    assert count_rows("delete_items", "job_id=?", (job["id"],)) == 1201


# ----------------------------------------------------------------------
# 5. 批量中单项失败不影响其他项，job=partial，失败原因可查
# ----------------------------------------------------------------------
def test_partial_job_isolates_single_failure(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    good = write_movie(env, "library/正常删除.mkv")
    broken = write_movie(env, "library/文件已丢失.mkv")
    good_id = add_movie(env, good, directory_id=directory_id)
    broken_id = add_movie(env, broken, directory_id=directory_id)
    hidden = broken.with_name(broken.name + ".hidden")
    broken.rename(hidden)  # 模拟文件已被外部删除/移动

    manager = DeleteManager()

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        await manager.start()
        try:
            job = manager.create_job([good_id, broken_id])
            done = await wait_job(manager, job["id"])
            failed_page = manager.get_items(job["id"], "failed", 1, 100)
            all_page = manager.get_items(job["id"], None, 1, 100)
            return job, done, failed_page, all_page
        finally:
            await manager.stop()

    job, done, failed_page, all_page = asyncio.run(scenario())

    assert done["status"] == "partial"
    assert (done["total"], done["processed"], done["succeeded"], done["failed"]) == (2, 2, 1, 1)
    assert done["finished_at"]
    assert not good.exists()
    assert hidden.exists()  # 失败项对应的文件没有被触碰
    assert movie_row(env, good_id) is None
    broken_row = movie_row(env, broken_id)
    assert broken_row is not None and broken_row["category"] == "trash"

    assert failed_page["total"] == 1 and failed_page["page"] == 1
    assert failed_page["items"][0]["movie_id"] == broken_id
    assert failed_page["items"][0]["status"] == "failed"
    assert "不存在" in (failed_page["items"][0]["error"] or "")
    assert failed_page["items"][0]["finished_at"]
    assert all_page["total"] == 2
    assert audit_rows() and {row["result"] for row in audit_rows()} == {"success", "failed"}


# ----------------------------------------------------------------------
# 6. 成功删除后清空缓存/数据库记录，写审计日志且不含凭据
# ----------------------------------------------------------------------
def test_success_cleans_cache_db_and_writes_audit(
    env: EngineEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "APP_PASSWORD", "P@ss-Leak-Test-9f3")
    directory_id = add_directory(env)
    target = write_movie(env, "library/审计测试.mkv")
    movie_id = add_movie(env, target, directory_id=directory_id)
    screenshot_dir = add_screenshot_cache(env, movie_id, amount=3)
    assert (env.screenshots / str(movie_id)).is_dir()

    _job, done = run_single_job([movie_id])

    assert done["status"] == "completed"
    assert not target.exists()
    assert not screenshot_dir.exists()
    assert count_rows("movies", "id=?", (movie_id,)) == 0
    assert count_rows("screenshots", "movie_id=?", (movie_id,)) == 0
    assert count_rows("screenshot_jobs", "movie_id=?", (movie_id,)) == 0

    audits = audit_rows()
    assert len(audits) == 1
    audit = audits[0]
    assert audit["movie_id"] == movie_id
    assert audit["result"] == "success"
    assert audit["error"] is None
    assert audit["filename"] == "审计测试.mkv"
    assert str(env.media) in audit["path"]

    log_path = env.logs / "delete.log"
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert len(log_text.strip().splitlines()) == 1
    record = json.loads(log_text.strip())
    assert record["result"] == "success"
    assert record["movie_id"] == movie_id
    assert record["reason"] is None
    assert "P@ss-Leak-Test-9f3" not in log_text
    assert all("P@ss-Leak-Test-9f3" not in str(audit) for audit in audits)


# ----------------------------------------------------------------------
# 7. retry_failed：只重试失败且仍存在的影片，新任务可完成
# ----------------------------------------------------------------------
def test_retry_failed_creates_new_job_and_succeeds(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    target = write_movie(env, "library/等待重试.mkv")
    movie_id = add_movie(env, target, directory_id=directory_id)
    parked = target.with_name("等待重试.mkv.hidden")
    target.rename(parked)  # 第一次处理时文件不存在 → 失败

    first_job, first_done = run_single_job([movie_id])
    assert first_done["status"] == "failed"
    assert movie_row(env, movie_id) is not None

    parked.rename(target)  # 用户修复后文件恢复
    manager = DeleteManager()
    retried = manager.retry_failed(first_job["id"])
    # 返回新任务对象（与 create_job 一致），路由包装成 {"job_id": ...}
    assert isinstance(retried, dict) and isinstance(retried["id"], int)
    assert retried["id"] != first_job["id"]
    assert retried["status"] == "queued"

    async def retry_scenario() -> dict[str, Any]:
        retry_manager = DeleteManager()
        await retry_manager.start()
        try:
            return await wait_job(retry_manager, retried["id"])
        finally:
            await retry_manager.stop()

    second_done = asyncio.run(retry_scenario())
    assert second_done["status"] == "completed"
    assert not target.exists()
    assert movie_row(env, movie_id) is None

    # 已没有失败且仍存在的影片：明确报错
    with pytest.raises(ValueError):
        manager.retry_failed(first_job["id"])
    with pytest.raises(ValueError):
        manager.retry_failed(999999)


# ----------------------------------------------------------------------
# 8. 重启恢复：queued 任务继续执行；running 任务改回 queued 后执行
# ----------------------------------------------------------------------
def test_restart_recovers_queued_and_running_jobs(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    idle_manager = DeleteManager()

    queued_target = write_movie(env, "library/queued恢复.mkv")
    queued_id = add_movie(env, queued_target, directory_id=directory_id)
    queued_job = idle_manager.create_job([queued_id])
    assert queued_job["status"] == "queued"

    async def recover_queued() -> dict[str, Any]:
        manager = DeleteManager()
        await manager.start()
        try:
            return await wait_job(manager, queued_job["id"])
        finally:
            await manager.stop()

    queued_done = asyncio.run(recover_queued())
    assert queued_done["status"] == "completed"
    assert not queued_target.exists()

    running_target = write_movie(env, "library/running恢复.mkv")
    running_id = add_movie(env, running_target, directory_id=directory_id)
    stuck_job = idle_manager.create_job([running_id])
    with db.transaction() as conn:
        conn.execute(
            "UPDATE delete_jobs SET status='running', started_at=? WHERE id=?",
            (TIMESTAMP, stuck_job["id"]),
        )

    async def recover_running() -> dict[str, Any]:
        manager = DeleteManager()
        await manager.start()
        try:
            return await wait_job(manager, stuck_job["id"])
        finally:
            await manager.stop()

    running_done = asyncio.run(recover_running())
    assert running_done["status"] == "completed"
    assert not running_target.exists()
    assert running_done["finished_at"]


# ----------------------------------------------------------------------
# 9. 重启时已成功 item 不重做
# ----------------------------------------------------------------------
def test_restart_does_not_reprocess_succeeded_items(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    done_target = write_movie(env, "library/已成功项.mkv")
    pending_target = write_movie(env, "library/待处理项.mkv")
    done_id = add_movie(env, done_target, directory_id=directory_id)
    pending_id = add_movie(env, pending_target, directory_id=directory_id)

    idle_manager = DeleteManager()
    job = idle_manager.create_job([done_id, pending_id])

    # 模拟上次进程在“第一项已成功、第二项未处理”时中断
    done_target.unlink()
    with db.transaction() as conn:
        conn.execute("DELETE FROM movies WHERE id=?", (done_id,))
        conn.execute(
            "UPDATE delete_items SET status='success', finished_at=? "
            "WHERE job_id=? AND movie_id=?",
            (TIMESTAMP, job["id"], done_id),
        )
        conn.execute(
            "UPDATE delete_jobs SET status='running', started_at=?, processed=1, succeeded=1 "
            "WHERE id=?",
            (TIMESTAMP, job["id"]),
        )

    async def recover() -> dict[str, Any]:
        manager = DeleteManager()
        await manager.start()
        try:
            return await wait_job(manager, job["id"])
        finally:
            await manager.stop()

    done = asyncio.run(recover())
    assert done["status"] == "completed"
    assert (done["total"], done["processed"], done["succeeded"], done["failed"]) == (2, 2, 2, 0)
    assert not pending_target.exists()
    assert count_rows("movies", "id IN (?, ?)", (done_id, pending_id)) == 0
    items = job_items(job["id"])
    assert items[done_id]["status"] == "success"
    assert items[done_id]["finished_at"] == TIMESTAMP
    assert items[pending_id]["status"] == "success"


# ----------------------------------------------------------------------
# 10. 文件大小 / mtime 变化：拒绝并保留记录
# ----------------------------------------------------------------------
def test_modified_file_size_or_mtime_rejected(env: EngineEnv) -> None:
    directory_id = add_directory(env)
    resized = write_movie(env, "library/大小变化.mkv")
    retimed = write_movie(env, "library/时间变化.mkv")
    resized_id = add_movie(env, resized, directory_id=directory_id)
    retimed_id = add_movie(env, retimed, directory_id=directory_id)
    with open(resized, "ab") as handle:
        handle.write(b"extra-bytes")
    retimed_stat = retimed.stat()
    os.utime(retimed, (retimed_stat.st_atime, retimed_stat.st_mtime + 10))

    job, done = run_single_job([resized_id, retimed_id])

    assert done["status"] == "failed"
    assert resized.exists() and retimed.exists()
    assert movie_row(env, resized_id) is not None
    assert movie_row(env, retimed_id) is not None
    items = job_items(job["id"])
    assert "文件大小" in (items[resized_id]["error"] or "")
    assert "文件修改时间" in (items[retimed_id]["error"] or "")


# ----------------------------------------------------------------------
# 11. stop() 可取消：任务回到 queued，不丢影片记录；恢复后保守失败
# ----------------------------------------------------------------------
def test_stop_cancels_worker_without_losing_state(
    env: EngineEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory_id = add_directory(env)
    target = write_movie(env, "library/取消测试.mkv")
    movie_id = add_movie(env, target, directory_id=directory_id)

    real_validate = deleter.validate_movie_for_delete
    entered = threading.Event()

    def slow_validate(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        time.sleep(0.5)
        return real_validate(*args, **kwargs)

    monkeypatch.setattr(deleter, "validate_movie_for_delete", slow_validate)
    manager = DeleteManager()

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        await manager.start()
        try:
            job = manager.create_job([movie_id])
            await wait_until(entered.is_set)
            assert manager.status()["active_job_id"] == job["id"]
            await manager.stop()
            assert manager.status()["active_job_id"] is None
            interrupted = manager.get_job(job["id"])
            assert interrupted is not None
            assert interrupted["status"] == "queued"
            assert interrupted["finished_at"] is None
            row = movie_row(env, movie_id)
            assert row is not None and row["category"] == "trash"

            # 被取消的是 await，底层线程仍会完成 unlink；等待其落盘
            await wait_until(lambda: not target.exists())
            monkeypatch.setattr(deleter, "validate_movie_for_delete", real_validate)

            await manager.start()
            done = await wait_job(manager, job["id"])
            return job, interrupted, done
        finally:
            await manager.stop()

    job, interrupted, done = asyncio.run(scenario())
    assert interrupted["status"] == "queued"
    # 文件已删除但数据库未提交的窗口：恢复后按“源文件不存在”失败并保留记录
    assert done["status"] == "failed"
    row = movie_row(env, movie_id)
    assert row is not None and row["category"] == "trash"
    item = job_items(job["id"])[movie_id]
    assert item["status"] == "failed"
    assert "不存在" in (item["error"] or "")


# ----------------------------------------------------------------------
# 12. 引擎意外异常：未处理项不遗留 pending，全部可重试
# ----------------------------------------------------------------------
def test_unexpected_engine_error_leaves_retryable_state(
    env: EngineEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory_id = add_directory(env)
    first_target = write_movie(env, "library/意外中断一.mkv")
    second_target = write_movie(env, "library/意外中断二.mkv")
    first_id = add_movie(env, first_target, directory_id=directory_id)
    second_id = add_movie(env, second_target, directory_id=directory_id)

    original_finish = DeleteManager._finish_item_success
    calls = {"amount": 0}

    async def flaky_finish(
        self: DeleteManager,
        job_id: int,
        item: dict[str, Any],
        movie: dict[str, Any],
    ) -> None:
        calls["amount"] += 1
        if calls["amount"] == 1:
            raise RuntimeError("模拟写库异常")
        await original_finish(self, job_id, item, movie)

    manager = DeleteManager()

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        await manager.start()
        try:
            job = manager.create_job([first_id, second_id])
            return job, await wait_job(manager, job["id"])
        finally:
            await manager.stop()

    monkeypatch.setattr(DeleteManager, "_finish_item_success", flaky_finish)
    job, done = asyncio.run(scenario())
    monkeypatch.setattr(DeleteManager, "_finish_item_success", original_finish)

    assert done["status"] == "failed"
    assert done["error"] and "异常中止" in done["error"]
    items = job_items(job["id"])
    assert {item["status"] for item in items.values()} == {"failed"}
    assert all("异常中止" in (item["error"] or "") for item in items.values())
    assert not first_target.exists()  # unlink 已发生，但数据库还没提交
    assert second_target.exists()  # 第二项尚未处理
    assert movie_row(env, first_id) is not None
    assert movie_row(env, second_id) is not None

    retried = manager.retry_failed(job["id"])
    assert retried["id"] != job["id"]

    async def retry_scenario() -> dict[str, Any]:
        retry_manager = DeleteManager()
        await retry_manager.start()
        try:
            return await wait_job(retry_manager, retried["id"])
        finally:
            await retry_manager.stop()

    retry_done = asyncio.run(retry_scenario())
    # 第一项源文件已不存在 → 失败保留记录；第二项重试成功
    assert retry_done["status"] == "partial"
    assert movie_row(env, first_id) is not None
    assert movie_row(env, second_id) is None
    assert not second_target.exists()


# ----------------------------------------------------------------------
# 13. 审计日志换行转义
# ----------------------------------------------------------------------
def test_audit_log_escapes_newlines(env: EngineEnv) -> None:
    deleter._append_delete_log(
        {
            "time": TIMESTAMP,
            "movie_id": 7,
            "path": "/media/library/第一行\n第二行.mkv",
            "filename": "第一行\n第二行.mkv",
            "result": "failed",
            "reason": "原因第一行\n原因第二行",
        }
    )
    log_path = env.logs / "delete.log"
    raw = log_path.read_text(encoding="utf-8")
    assert len(raw.strip().splitlines()) == 1, "审计日志每条记录必须是单行"
    record = json.loads(raw.strip())
    assert record["movie_id"] == 7
    assert record["path"] == "/media/library/第一行\n第二行.mkv"
    assert record["reason"] == "原因第一行\n原因第二行"
    assert "\\n" in raw, "换行必须以转义形式写入"
