"""完整服务集成测试（真实 FastAPI + SQLite + 后台扫描/截图/删除）。

覆盖验收关键路径：
- 多目录扫描、分类持久化、重启后分类与截图缓存复用、重扫不重复/不重置分类；
- 截图生成、参数变更后按需重建、展示大小设置；
- 分类标记不删除源文件、明确确认后单/批删除、失败保留与重试；
- 路径安全、删除审计、分页与筛选接口延迟。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, config, db, settings_service, utils
from app.main import app

PASSWORD = "test-password"


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg"))


def _make_video(path: Path, seconds: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", str(seconds),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
        timeout=90,
    )


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    """为每个集成用例准备隔离的数据目录、媒体根目录和空数据库。"""
    data = tmp_path / "data"
    media = tmp_path / "media"
    static = tmp_path / "static"
    for path in (data, media, static):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    monkeypatch.setattr(config, "STATIC_DIR", static)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "APP_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "SESSION_SECRET_ENV", "integration-secret-" + "z" * 32)
    monkeypatch.setattr(config, "FFMPEG_BIN", "ffmpeg")
    monkeypatch.setattr(config, "FFPROBE_BIN", "ffprobe")
    monkeypatch.setattr(auth, "_secret_cache", None)
    utils.ensure_runtime_dirs()
    db.set_db_path(data / "app.db")
    db.init_db()
    settings_service.ensure_default_settings()
    settings_service.save_settings(
        {"auto_scan_enabled": False, "scan_on_startup": False, "screenshot_concurrency": 2}
    )
    yield {"root": tmp_path, "data": data, "media": media, "static": static}
    db.close_thread_connection()


@contextmanager
def logged_in_client():
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={"password": PASSWORD})
        assert response.status_code == 200, response.text
        yield client


def poll(fn, predicate, timeout: float = 40.0, interval: float = 0.15, label: str = ""):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if predicate(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"轮询超时：{label}，最后结果={last}")


def get_json(client, path: str, expected: int = 200):
    response = client.get(path)
    assert response.status_code == expected, (path, response.status_code, response.text[:1000])
    return response.json()


def sql_rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(str(config.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def insert_movie(
    *,
    path: str,
    filename: str,
    category: str = "trash",
    size: int = 100,
    mtime: float = 0.0,
    missing: int = 0,
    screenshot_status: str = "ready",
    screenshot_count: int = 9,
    screenshot_sig: str | None = None,
    directory_id: int | None = None,
) -> int:
    stamp = utils.now_iso()
    with db.transaction() as conn:
        cursor = conn.execute(
            """
            INSERT INTO movies
                (path, directory_id, filename, size, mtime, category, missing,
                 screenshot_status, screenshot_count, screenshot_sig, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                path, directory_id, filename, size, mtime, category, missing,
                screenshot_status, screenshot_count, screenshot_sig, stamp, stamp,
            ),
        )
        return int(cursor.lastrowid)


def insert_directory(path: Path, name: str = "测试目录") -> int:
    stamp = utils.now_iso()
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO directories(name, path, created_at, updated_at) VALUES(?,?,?,?)",
            (name, str(path), stamp, stamp),
        )
        return int(cursor.lastrowid)


def wait_scan(client: TestClient):
    payload = client.post("/api/scan", json={"mode": "incremental"})
    assert payload.status_code == 202, payload.text
    return poll(
        lambda: get_json(client, "/api/scan/status"),
        lambda s: not s["running"],
        timeout=40,
        label="扫描完成",
    )


def wait_screenshot_ready(client: TestClient, movie_id: int, expected: int, timeout: float = 60):
    return poll(
        lambda: get_json(client, f"/api/movies/{movie_id}/screenshots"),
        lambda s: s["status"] == "ready" and s["generated"] == expected,
        timeout=timeout,
        interval=0.2,
        label=f"截图 {movie_id} ready",
    )


@pytest.mark.skipif(not _has_ffmpeg(), reason="本机没有 ffmpeg")
def test_full_workflow_persistence_and_cache(app_env):
    lib = app_env["media"] / "library"
    movie_a = lib / "电影" / "测试影片 A.mp4"
    movie_b = lib / "纪录片" / "测试影片 B.mkv"
    _make_video(movie_a, 4)
    _make_video(movie_b, 3)
    (lib / "电影" / "不是视频.txt").write_text("ignore me", encoding="utf-8")

    with logged_in_client() as client:
        payload = client.post("/api/directories", json={"path": str(lib / "电影"), "name": "电影"})
        assert payload.status_code == 201, payload.text
        payload = client.post("/api/directories", json={"path": str(lib / "纪录片"), "name": "纪录片"})
        assert payload.status_code == 201, payload.text
        assert client.post("/api/directories", json={"path": str(lib / "电影")}).status_code == 409
        assert client.post("/api/directories", json={"path": str(app_env["root"])}).status_code == 400

        status = wait_scan(client)
        assert status["scanned"] == 2, status
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 2, "unclassified": 2, "keep": 0, "trash": 0, "missing": 0}, counts

        page = get_json(client, "/api/movies?category=unclassified&page=1&page_size=10")
        assert len(page["items"]) == 2
        assert all(item["filename"].endswith((".mp4", ".mkv")) for item in page["items"])
        by_name = {item["filename"]: item for item in page["items"]}
        a = by_name["测试影片 A.mp4"]
        b = by_name["测试影片 B.mkv"]

        queue = client.post(
            "/api/movies/queue",
            json={"category": "unclassified", "limit": 2, "prioritize": True},
        ).json()
        assert len(queue["items"]) == 2

        assert client.post(f"/api/movies/{a['id']}/category", json={"category": "keep"}).status_code == 200
        assert client.post(f"/api/movies/{b['id']}/category", json={"category": "trash"}).status_code == 200
        assert movie_a.exists() and movie_b.exists(), "分类操作绝不能删除源文件"
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 2, "unclassified": 0, "keep": 1, "trash": 1, "missing": 0}, counts

        # 默认 9 张，并且可以逐张访问截图（新版优先 WebP，无 libwebp 时回退 JPEG）。
        shot = wait_screenshot_ready(client, a["id"], 9)
        assert len(shot["screenshots"]) == 9
        first_image = client.get(shot["screenshots"][0]["url"])
        assert first_image.status_code == 200
        assert first_image.headers["content-type"].startswith(("image/webp", "image/jpeg"))
        assert len(first_image.content) > 500
        shot_files = sql_rows("SELECT path FROM screenshots WHERE movie_id=? ORDER BY idx", (a["id"],))
        assert len(shot_files) == 9

        # 修改截图展示大小只影响前端；修改截图数量触发当前影片按需重建。
        settings = client.patch("/api/settings", json={"display_size": 420}).json()
        assert settings["display_size"] == 420
        assert settings["screenshot_settings_changed"] is False
        settings = client.patch("/api/settings", json={"screenshot_count": 6}).json()
        assert settings["screenshot_count"] == 6
        assert settings["screenshot_settings_changed"] is True
        # 修改截图参数只影响以后新生成的影片；旧 ready 截图不重建、不删除。
        time.sleep(1.0)
        assert not sql_rows("SELECT * FROM screenshot_jobs"), "旧截图不应因改设置重新排队"
        shots = get_json(client, f"/api/movies/{a['id']}/screenshots")
        assert shots["status"] == "ready"
        assert len(shots["screenshots"]) == 9
        old_extra = sql_rows(
            "SELECT idx FROM screenshots WHERE movie_id=? AND idx>=6", (a["id"],)
        )
        assert len(old_extra) == 3, old_extra

        # 重新扫描：不新增记录、不重置分类，也不破坏已有截图。
        baseline_ids = sorted(row["id"] for row in sql_rows("SELECT id FROM movies"))
        wait_scan(client)
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 2, "unclassified": 0, "keep": 1, "trash": 1, "missing": 0}, counts
        assert sorted(row["id"] for row in sql_rows("SELECT id FROM movies")) == baseline_ids

        mtimes = {
            row["path"]: os.path.getmtime(row["path"])
            for row in sql_rows("SELECT path FROM screenshots WHERE movie_id=?", (a["id"],))
        }
        assert len(mtimes) == 9

    # 重启：分类、设置、截图缓存均保留，且不会重新生成已有缓存。
    with logged_in_client() as client:
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 2, "unclassified": 0, "keep": 1, "trash": 1, "missing": 0}, counts
        assert get_json(client, "/api/settings")["display_size"] == 420
        assert get_json(client, "/api/settings")["screenshot_count"] == 6
        time.sleep(1.0)
        for path, mtime in mtimes.items():
            assert os.path.exists(path), path
            assert abs(os.path.getmtime(path) - mtime) < 0.01, (path, mtime, os.path.getmtime(path))
        assert not sql_rows("SELECT * FROM screenshot_jobs"), "重启后不应为已完成缓存重新排队"

        # 删除不保留：二次确认头必需；确认后后台删除源文件、截图缓存和数据库记录。
        missing_confirm = client.post("/api/delete/jobs", json={"movie_ids": [b["id"]]})
        assert missing_confirm.status_code == 400
        created = client.post(
            "/api/delete/jobs",
            json={"movie_ids": [b["id"]]},
            headers={"X-Confirm-Delete": "true"},
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["job"]["id"]
        finished = poll(
            lambda: get_json(client, f"/api/delete/jobs/{job_id}"),
            lambda job: job["status"] in {"completed", "partial", "failed"},
            timeout=30,
            label="删除完成",
        )
        assert finished["status"] == "completed", finished
        assert not movie_b.exists()
        assert movie_a.exists(), "删除 B 不得影响 A"
        assert not sql_rows("SELECT * FROM movies WHERE id=?", (b["id"],))
        assert not (app_env["data"] / "screenshots" / str(b["id"])).exists()
        audit = sql_rows("SELECT result FROM deletion_audit WHERE movie_id=?", (b["id"],))
        assert audit and audit[-1]["result"] == "success"
        assert (app_env["data"] / "logs" / "delete.log").exists()

        # 不保留按钮只标记，不删除；此时源文件已通过确认任务删除，分类计数被清理。
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 1, "unclassified": 0, "keep": 1, "trash": 0, "missing": 0}, counts


@pytest.mark.skipif(not _has_ffmpeg(), reason="本机没有 ffmpeg")
def test_directory_edit_remove_and_restore_preserves_category(app_env):
    """修改目录名称/路径与移除目录只影响配置，不删源文件，重新添加可恢复分类。"""
    library = app_env["media"] / "library"
    second = app_env["media"] / "second"
    second.mkdir(parents=True)
    movie = library / "目录管理测试.mp4"
    _make_video(movie, 3)
    with logged_in_client() as client:
        created = client.post("/api/directories", json={"path": str(library), "name": "旧名称"})
        assert created.status_code == 201, created.text
        directory_id = created.json()["id"]
        wait_scan(client)
        page = get_json(client, "/api/movies?category=unclassified&page=1&page_size=10")
        assert len(page["items"]) == 1
        movie_id = page["items"][0]["id"]
        assert client.post(f"/api/movies/{movie_id}/category", json={"category": "keep"}).status_code == 200

        # 改名
        renamed = client.patch(f"/api/directories/{directory_id}", json={"name": "新名称"})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "新名称"

        # 修改路径：旧记录隐藏但不删除源文件，分类保留。
        moved_config = client.patch(f"/api/directories/{directory_id}", json={"path": str(second)})
        assert moved_config.status_code == 200, moved_config.text
        counts = get_json(client, "/api/stats")["counts"]
        assert counts["total"] == 0 and counts["missing"] == 1, counts
        assert movie.exists(), "修改目录配置不得删除源文件"

        # 删除目录配置（再次做幂等保护），再重新添加旧路径并扫描，分类恢复。
        removed = client.delete(f"/api/directories/{directory_id}")
        assert removed.status_code == 200, removed.text
        assert movie.exists()
        recreated = client.post("/api/directories", json={"path": str(library), "name": "恢复目录"})
        assert recreated.status_code == 201, recreated.text
        wait_scan(client)
        counts = get_json(client, "/api/stats")["counts"]
        assert counts == {"total": 1, "unclassified": 0, "keep": 1, "trash": 0, "missing": 0}, counts
        restored = get_json(client, "/api/movies?category=keep&page=1&page_size=10")["items"]
        assert len(restored) == 1 and restored[0]["id"] == movie_id
        assert movie.exists()


def test_delete_safety_partial_failure_retry_audit(app_env):
    media = app_env["media"]
    library = media / "library"
    library.mkdir(parents=True)
    directory_id = insert_directory(library)
    good = library / "good.mp4"
    changed = library / "changed.mp4"
    bystander = library / "bystander.mp4"
    for file in (good, changed, bystander):
        file.write_bytes(b"x" * 4096)
    good_stat, changed_stat = good.stat(), changed.stat()
    good_id = insert_movie(
        path=str(good), filename=good.name, size=good_stat.st_size,
        mtime=good_stat.st_mtime, directory_id=directory_id,
    )
    changed_id = insert_movie(
        path=str(changed), filename=changed.name, size=changed_stat.st_size,
        mtime=changed_stat.st_mtime, directory_id=directory_id,
    )
    keep_id = insert_movie(
        path=str(bystander), filename=bystander.name, category="keep",
        size=bystander.stat().st_size, mtime=bystander.stat().st_mtime,
        directory_id=directory_id,
    )
    # 模拟一张已缓存截图，验证删除时一并清理。
    cache_dir = app_env["data"] / "screenshots" / str(good_id)
    cache_dir.mkdir(parents=True)
    fake = cache_dir / "0.jpg"
    fake.write_bytes(b"jpeg" * 10)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at) VALUES(?,?,?,?,?,?,?)",
            (good_id, 0, str(fake), 100, 100, fake.stat().st_size, utils.now_iso()),
        )
    # 文件在分类后发生变化，删除应被拒绝并保留记录。
    changed.write_bytes(changed.read_bytes() + b"modified")

    with logged_in_client() as client:
        assert client.post("/api/delete/jobs", json={"movie_ids": [good_id]}).status_code == 400
        invalid = client.post(
            "/api/delete/jobs",
            json={"movie_ids": [good_id, keep_id]},
            headers={"X-Confirm-Delete": "true"},
        )
        assert invalid.status_code == 400
        assert invalid.json()["invalid_ids"] == [keep_id]

        created = client.post(
            "/api/delete/jobs",
            json={"movie_ids": [good_id, changed_id]},
            headers={"X-Confirm-Delete": "true"},
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["job"]["id"]
        final = poll(
            lambda: get_json(client, f"/api/delete/jobs/{job_id}"),
            lambda job: job["status"] in {"partial", "failed", "completed"},
            timeout=30,
            label="部分失败删除完成",
        )
        assert final["status"] == "partial", final
        assert final["succeeded"] == 1 and final["failed"] == 1, final
        assert not good.exists()
        assert changed.exists(), "校验失败的电影不能被删除"
        assert bystander.exists()
        assert not fake.exists()
        assert not cache_dir.exists()
        failed_items = get_json(client, f"/api/delete/jobs/{job_id}/items?status=failed")["items"]
        assert len(failed_items) == 1
        assert failed_items[0]["movie_id"] == changed_id
        assert "不一致" in (failed_items[0]["error"] or "")
        # 失败记录保留在原分类，可重试。
        assert sql_rows("SELECT category FROM movies WHERE id=?", (changed_id,))[0]["category"] == "trash"

        # 模拟重新扫描后修正文件元数据，再重试失败项即可成功。
        stat = changed.stat()
        with db.transaction() as conn:
            conn.execute(
                "UPDATE movies SET size=?, mtime=?, updated_at=? WHERE id=?",
                (stat.st_size, stat.st_mtime, utils.now_iso(), changed_id),
            )
        retry = client.post(f"/api/delete/jobs/{job_id}/retry-failed")
        assert retry.status_code == 200, retry.text
        retry_id = retry.json()["job_id"]
        final = poll(
            lambda: get_json(client, f"/api/delete/jobs/{retry_id}"),
            lambda job: job["status"] in {"completed", "partial", "failed"},
            timeout=30,
            label="重试完成",
        )
        assert final["status"] == "completed", final
        assert not changed.exists()
        assert bystander.exists()
        logs = get_json(client, "/api/delete/logs?limit=20")["items"]
        assert len([item for item in logs if item["movie_id"] in {good_id, changed_id}]) >= 3


def test_queue_prioritizes_ready_screenshots(app_env):
    """筛选队列应优先返回截图 ready/partial 的影片，而不是卡在生成中的影片。"""
    stamp = utils.now_iso()
    signature = settings_service.screenshot_signature(settings_service.load_settings())
    with logged_in_client() as client:
        def add(filename: str, status: str, count: int, sig: str | None = None) -> int:
            path = str(app_env["media"] / "queue-order" / filename)
            with db.transaction() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO movies
                        (path, filename, size, mtime, category, missing,
                         screenshot_status, screenshot_count, screenshot_sig,
                         created_at, updated_at)
                    VALUES (?,?,?,?, 'unclassified', 0, ?, ?, ?, ?, ?)
                    """,
                    (path, filename, 1, 0, status, count, sig, stamp, stamp),
                )
                return int(cursor.lastrowid)

        pending_id = add("a-pending.mp4", "pending", 0)
        ready_id = add("b-ready.mp4", "ready", 9, signature)
        failed_id = add("c-failed.mp4", "failed", 0)
        partial_id = add("d-partial.mp4", "partial", 4)
        stale_ready_id = add(
            "e-stale-ready.mp4", "ready", 9, "v1:9:640:7"
        )
        queue = client.post(
            "/api/movies/queue",
            json={"category": "unclassified", "limit": 10, "prioritize": False},
        )
        assert queue.status_code == 200, queue.text
        ids = [item["id"] for item in queue.json()["items"]]
        assert ids.index(ready_id) < ids.index(partial_id) < ids.index(pending_id), ids
        assert ids.index(partial_id) < ids.index(failed_id), ids
        assert stale_ready_id in ids, ids
        # 旧截图参数不同也算已完成，不因改设置重新生成。
        only_ready = client.post(
            "/api/movies/queue",
            json={
                "category": "unclassified",
                "limit": 20,
                "prioritize": False,
                "screenshot_filter": "ready",
            },
        ).json()["items"]
        ready_ids = {item["id"] for item in only_ready}
        assert ready_id in ready_ids
        assert stale_ready_id in ready_ids
        incomplete = client.post(
            "/api/movies/queue",
            json={
                "category": "unclassified",
                "limit": 20,
                "prioritize": False,
                "screenshot_filter": "incomplete",
            },
        ).json()["items"]
        assert stale_ready_id not in {item["id"] for item in incomplete}
        for movie_id in (ready_id, partial_id, pending_id, failed_id, stale_ready_id):
            client.post(f"/api/movies/{movie_id}/category", json={"category": "keep"})


def test_queue_filters_by_directory_and_screenshot_state(app_env):
    """筛选页下拉：媒体库过滤 + 截图完成状态过滤。"""
    media = app_env["media"]
    library_a = media / "filter-a"
    library_b = media / "filter-b"
    library_a.mkdir(parents=True)
    library_b.mkdir(parents=True)

    # 在应用启动完成后再写测试记录，避免截图引擎启动恢复时处理这些没有真实文件的待生成记录。
    with logged_in_client() as client:
        dir_a = insert_directory(library_a, "A库")
        dir_b = insert_directory(library_b, "B库")
        stamp = utils.now_iso()
        signature = settings_service.screenshot_signature(settings_service.load_settings())

        def add(
            filename: str,
            directory_id: int,
            status: str,
            sig: str | None = None,
        ) -> int:
            path = str(media / filename)
            with db.transaction() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO movies
                        (path, directory_id, filename, size, mtime, category, missing,
                         screenshot_status, screenshot_count, screenshot_sig,
                         created_at, updated_at)
                    VALUES (?,?,?,?,?, 'unclassified', 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        path,
                        directory_id,
                        filename,
                        1,
                        0,
                        status,
                        9 if status == "ready" else 0,
                        sig,
                        stamp,
                        stamp,
                    ),
                )
                return int(cursor.lastrowid)

        ready_a = add("ready-a.mp4", dir_a, "ready", signature)
        pending_a = add("pending-a.mp4", dir_a, "pending")
        stale_a = add("stale-a.mp4", dir_a, "ready", "v1:9:640:7")
        partial_b = add("partial-b.mp4", dir_b, "partial")
        failed_b = add("failed-b.mp4", dir_b, "failed")

        def queue(**kwargs):
            payload = {"category": "unclassified", "limit": 20, "prioritize": False, **kwargs}
            response = client.post("/api/movies/queue", json=payload)
            assert response.status_code == 200, response.text
            return {item["id"] for item in response.json()["items"]}

        assert queue(screenshot_filter="ready") == {ready_a, stale_a}
        assert queue(screenshot_filter="incomplete") == {pending_a, partial_b}
        assert queue(screenshot_filter="failed") == {failed_b}
        assert queue(directory_id=dir_a) == {ready_a, pending_a, stale_a}
        assert queue(directory_id=dir_b) == {partial_b, failed_b}
        assert queue(directory_id=dir_a, screenshot_filter="incomplete") == {pending_a}
        all_ids = queue()
        assert {ready_a, pending_a, stale_a, partial_b, failed_b}.issubset(all_ids)


def test_folder_listing_and_batch_classification(app_env):
    """整文件夹模式：只列直接子文件，二次确认后批量分类，勾选影片保持保留。"""
    media = app_env["media"]
    folder_a = media / "演员A"
    folder_a.mkdir(parents=True)
    folder_b = media / "演员B"
    folder_b.mkdir(parents=True)
    (folder_a / "子文件夹").mkdir()
    stamp = utils.now_iso()

    with logged_in_client() as client:
        def add(relative: str) -> int:
            path = str(media / relative)
            with db.transaction() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO movies
                        (path, filename, size, mtime, category, missing,
                         screenshot_status, screenshot_count, created_at, updated_at)
                    VALUES (?,?,?,?, 'unclassified', 0, 'pending', 0, ?, ?)
                    """,
                    (path, Path(relative).name, 1, 0, stamp, stamp),
                )
                return int(cursor.lastrowid)

        target = add("演员A/影片1.mp4")
        sibling = add("演员A/影片2.mp4")
        child = add("演员A/子文件夹/影片3.mp4")
        other = add("演员B/影片1.mp4")

        folder = client.get(f"/api/movies/{target}/folder")
        assert folder.status_code == 200, folder.text
        data = folder.json()
        assert data["folder"].replace("\\", "/").endswith("/演员A")
        ids = {item["id"] for item in data["items"]}
        assert ids == {target, sibling}
        assert child not in ids and other not in ids

        no_confirm = client.post(
            f"/api/movies/{target}/folder-category", json={"category": "trash"}
        )
        assert no_confirm.status_code == 400
        result = client.post(
            f"/api/movies/{target}/folder-category",
            json={"category": "trash", "keep_ids": [sibling]},
            headers={"X-Confirm-Folder": "true"},
        )
        assert result.status_code == 200, result.text
        assert result.json()["affected"] == 2
        assert result.json()["kept"] == 1
        categories = {
            int(row["id"]): row["category"]
            for row in sql_rows(
                "SELECT id, category FROM movies WHERE id IN (?,?,?,?)",
                (target, sibling, child, other),
            )
        }
        assert categories[target] == "trash"
        assert categories[sibling] == "keep"
        # 子文件夹和另一个同名目录不受影响。
        assert categories[child] == "unclassified"
        assert categories[other] == "unclassified"
        # 清理测试记录分类，避免影响其他断言。
        for movie_id in (target, sibling, child, other):
            client.post(f"/api/movies/{movie_id}/category", json={"category": "keep"})


def test_pagination_queue_and_classification_performance(app_env):
    settings = settings_service.load_settings()
    sig = settings_service.screenshot_signature(settings)
    stamp = utils.now_iso()
    total = 6000
    rows = []
    for index in range(total):
        category = "unclassified" if index % 5 else ("keep" if index % 2 else "trash")
        rows.append(
            (
                str(app_env["media"] / "bulk" / f"影片-{index:05d}.mp4"),
                None,
                f"影片-{index:05d}.mp4",
                1024,
                0.0,
                category,
                0,
                "ready",
                9,
                sig,
                stamp,
                stamp,
            )
        )
    with db.transaction() as conn:
        conn.executemany(
            """
            INSERT INTO movies
                (path, directory_id, filename, size, mtime, category, missing,
                 screenshot_status, screenshot_count, screenshot_sig, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            rows,
        )
    ids = [row["id"] for row in sql_rows("SELECT id FROM movies WHERE category='unclassified' ORDER BY id LIMIT 100")]
    assert len(ids) >= 20

    with logged_in_client() as client:
        # 分页与游标接口
        page = get_json(client, "/api/movies?category=unclassified&page=1&page_size=24")
        assert page["total"] > 0 and len(page["items"]) == 24
        deep = get_json(client, "/api/movies?category=unclassified&page=5&page_size=24")
        assert deep["page"] == 5
        queue = client.post(
            "/api/movies/queue",
            json={"category": "unclassified", "limit": 12, "prioritize": False},
        ).json()
        assert len(queue["items"]) == 12
        assert queue["items"][0]["id"] < queue["items"][-1]["id"]
        next_queue = client.post(
            "/api/movies/queue",
            json={
                "category": "unclassified",
                "limit": 12,
                "after_id": queue["next_cursor"],
                "prioritize": False,
            },
        ).json()
        assert next_queue["items"][0]["id"] > queue["items"][-1]["id"]

        def timed(fn) -> float:
            start = time.perf_counter()
            result = fn()
            elapsed = time.perf_counter() - start
            assert result.status_code == 200, result.text
            return elapsed

        classify_times = []
        for movie_id in ids[:20]:
            classify_times.append(
                timed(lambda mid=movie_id: client.post(f"/api/movies/{mid}/category", json={"category": "keep"}))
            )
        classify_times.sort()
        p95 = classify_times[int(len(classify_times) * 0.95) - 1]
        print(
            f"\n[perf] 6000 部影片：分类 P50={classify_times[len(classify_times)//2]*1000:.1f}ms "
            f"P95={p95*1000:.1f}ms"
        )
        stats_times = [timed(lambda: client.get("/api/stats")) for _ in range(5)]
        print(f"[perf] Stats 平均={sum(stats_times)/len(stats_times)*1000:.1f}ms")
        assert p95 < 0.5, f"分类 P95 过慢: {p95:.3f}s"
        counts = get_json(client, "/api/stats")["counts"]
        assert counts["total"] == total
        assert counts["keep"] >= 20
