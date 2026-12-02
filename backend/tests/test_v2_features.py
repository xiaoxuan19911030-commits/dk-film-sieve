"""V2 新特性测试：硬件并发上限、目录浏览与排除、排序搜索、预计释放空间、撤回与原片 Range/转码流。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import auth, config, db, hardware, screenshotter, settings_service  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "v2-test-password"
FFMPEG = shutil.which("ffmpeg")


def _make_sample_mp4(target: Path, duration: float = 2.0, size: str = "320x240") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if FFMPEG:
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
                f"testsrc=duration={duration}:size={size}:rate=10",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "mpeg4",
                str(target),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            return
    target.write_bytes(b"0000ftypmp42" + b"\x00" * 4096)


@pytest.fixture()
def v2_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path, Path]]:
    media = tmp_path / "media"
    data = tmp_path / "data"
    static = tmp_path / "static"
    media.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    static.mkdir(parents=True, exist_ok=True)
    (static / "index.html").write_text("<html><body>v2</body></html>", encoding="utf-8")

    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    monkeypatch.setattr(config, "STATIC_DIR", static)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "APP_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "SESSION_SECRET_ENV", "v2-test-secret-" + "x" * 32)
    monkeypatch.setattr(config, "FFMPEG_BIN", FFMPEG or "ffmpeg")
    monkeypatch.setattr(config, "FFPROBE_BIN", shutil.which("ffprobe") or "ffprobe")

    db.set_db_path(data / "app.db")
    db.init_db()

    try:
        with TestClient(app) as client:
            resp = client.post("/api/auth/login", json={"password": PASSWORD})
            assert resp.status_code == 200, resp.text
            yield client, media, data
    finally:
        db.close_thread_connection()


def _wait_scan_done(client: TestClient, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        resp = client.get("/api/scan/status")
        assert resp.status_code == 200
        last = resp.json()
        if not last.get("running"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"扫描超时：{last}")


def test_hardware_concurrency_and_settings_limits(v2_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _media, _data = v2_client
    monkeypatch.setenv("MAX_SCREENSHOT_CONCURRENCY", "12")
    profile = hardware.get_hardware_profile(refresh=True)
    assert profile["cpu_count"] >= 1
    assert profile["max_concurrency"] == 12

    settings_resp = client.get("/api/settings")
    assert settings_resp.status_code == 200
    body = settings_resp.json()
    assert "screenshot_width" not in body
    assert body["hardware"]["max_concurrency"] == 12

    # 并发上限按硬件配置放开到 12，超过 12 则 422
    ok_patch = client.patch("/api/settings", json={"screenshot_concurrency": 12, "screenshot_count": 50})
    assert ok_patch.status_code == 200, ok_patch.text
    assert ok_patch.json()["screenshot_concurrency"] == 12
    assert ok_patch.json()["screenshot_count"] == 50

    over_concurrency = client.patch("/api/settings", json={"screenshot_concurrency": 13})
    assert over_concurrency.status_code == 422

    over_count = client.patch("/api/settings", json={"screenshot_count": 51})
    assert over_count.status_code == 422

    # 旧客户端如果仍传 screenshot_width，后端兼容忽略而不报错
    legacy_patch = client.patch("/api/settings", json={"screenshot_width": 480, "screenshot_count": 15})
    assert legacy_patch.status_code == 200, legacy_patch.text
    assert legacy_patch.json()["screenshot_count"] == 15
    assert "screenshot_width" not in legacy_patch.json()


def test_directory_browse_and_exclusion_rules(v2_client) -> None:
    client, media, _data = v2_client
    movies_dir = media / "动作片"
    kept_sub = movies_dir / "正片"
    excluded_sub = movies_dir / "花絮"
    global_skip_sub = movies_dir / "Sample"
    hidden_sub = movies_dir / "@eaDir"
    kept_sub.mkdir(parents=True, exist_ok=True)
    excluded_sub.mkdir(parents=True, exist_ok=True)
    global_skip_sub.mkdir(parents=True, exist_ok=True)
    hidden_sub.mkdir(parents=True, exist_ok=True)

    _make_sample_mp4(kept_sub / "Alpha.mp4", duration=2.0)
    _make_sample_mp4(excluded_sub / "Behind.mp4", duration=2.0)
    _make_sample_mp4(global_skip_sub / "Preview.mp4", duration=2.0)

    # 浏览根目录：隐藏 @eaDir，列出真实子目录名
    browse_root = client.get("/api/directories/browse")
    assert browse_root.status_code == 200, browse_root.text
    root_data = browse_root.json()
    assert Path(root_data["media_root"]) == media.resolve()
    names = [item["name"] for item in root_data["items"]]
    assert "动作片" in names

    # 浏览子目录，过滤 @eaDir
    browse_sub = client.get("/api/directories/browse", params={"path": str(movies_dir)})
    assert browse_sub.status_code == 200
    sub_names = [item["name"] for item in browse_sub.json()["items"]]
    assert "正片" in sub_names
    assert "@eaDir" not in sub_names

    # 禁止越界浏览 MEDIA_ROOT 之外
    outside = client.get("/api/directories/browse", params={"path": str(media.parent)})
    assert outside.status_code == 400

    # 添加目录并配置局部排除 + 全局排除目录名
    patch_global = client.patch("/api/settings", json={"exclude_dir_names": ["Sample", "@eaDir"]})
    assert patch_global.status_code == 200

    add_resp = client.post(
        "/api/directories",
        json={"path": str(movies_dir), "name": "动作片", "exclude_paths": ["花絮"]},
    )
    assert add_resp.status_code == 201, add_resp.text
    dir_id = add_resp.json()["id"]
    assert add_resp.json()["exclude_paths"] == ["花絮"]

    assert client.post("/api/scan", json={"mode": "full"}).status_code == 202
    _wait_scan_done(client)

    listed = client.get("/api/movies", params={"category": "unclassified"}).json()
    filenames = [item["filename"] for item in listed["items"]]
    assert filenames == ["Alpha.mp4"], filenames

    # 追加排除“正片”，重扫后 Alpha.mp4 自动标为 missing=1
    upd = client.patch(f"/api/directories/{dir_id}", json={"exclude_paths": ["花絮", "正片"]})
    assert upd.status_code == 200, upd.text
    assert client.post("/api/scan", json={"mode": "full"}).status_code == 202
    _wait_scan_done(client)

    listed_after = client.get("/api/movies", params={"category": "unclassified"}).json()
    assert listed_after["items"] == []


def test_sort_search_bytes_and_undo_restore(v2_client) -> None:
    client, media, _data = v2_client
    dir_a = media / "合集A"
    dir_b = media / "合集B"
    dir_a.mkdir(parents=True, exist_ok=True)
    dir_b.mkdir(parents=True, exist_ok=True)

    d_resp = client.post("/api/directories", json={"path": str(media / "合集A"), "name": "合集A"})
    assert d_resp.status_code == 201
    d2_resp = client.post("/api/directories", json={"path": str(media / "合集B"), "name": "合集B"})
    assert d2_resp.status_code == 201
    dir_a_id = d_resp.json()["id"]
    dir_b_id = d2_resp.json()["id"]

    # 直接写入 3 条不同体积与时长的影片，精准验证排序、搜索与空间统计
    stamp = "2026-06-01T00:00:00+00:00"
    files = [
        (dir_a / "Movie_Small.mp4", dir_a_id, 1_000_000, 120.0, 100.0),
        (dir_a / "Action_Medium.mp4", dir_a_id, 5_000_000, 60.0, 200.0),
        (dir_b / "Zen_Large.mp4", dir_b_id, 20_000_000, 300.0, 300.0),
    ]
    ids: dict[str, int] = {}
    with db.transaction() as tx:
        for path, did, sz, dur, mtime in files:
            path.write_bytes(b"\x00" * 1024)
            cur = tx.execute(
                """
                INSERT INTO movies
                    (path, directory_id, filename, size, mtime, duration,
                     category, missing, screenshot_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'unclassified', 0, 'ready', ?, ?)
                """,
                (str(path), did, path.name, sz, mtime, dur, stamp, stamp),
            )
            ids[path.name] = int(cur.lastrowid)

    # Queue 排序：体积从大到小 / 时长从短到长 / 关键词搜索 / exclude_ids
    q_size_desc = client.post("/api/movies/queue", json={"category": "unclassified", "limit": 10, "sort": "size_desc"}).json()
    assert [m["filename"] for m in q_size_desc["items"]] == ["Zen_Large.mp4", "Action_Medium.mp4", "Movie_Small.mp4"]

    all_ids = client.get("/api/movies/ids", params={"category": "unclassified"}).json()
    assert all_ids["total_bytes"] == 26_000_000

    q_dur_asc = client.post("/api/movies/queue", json={"category": "unclassified", "limit": 10, "sort": "duration_asc"}).json()
    assert [m["filename"] for m in q_dur_asc["items"]] == ["Action_Medium.mp4", "Movie_Small.mp4", "Zen_Large.mp4"]

    q_search = client.post("/api/movies/queue", json={"category": "unclassified", "limit": 10, "q": "Action"}).json()
    assert [m["filename"] for m in q_search["items"]] == ["Action_Medium.mp4"]
    q_search_ids = client.get("/api/movies/ids", params={"category": "unclassified", "q": "Action"}).json()
    assert q_search_ids["total_bytes"] == 5_000_000

    q_excluded = client.post(
        "/api/movies/queue",
        json={"category": "unclassified", "limit": 10, "sort": "size_desc", "exclude_ids": [ids["Zen_Large.mp4"]]},
    ).json()
    assert [m["filename"] for m in q_excluded["items"]] == ["Action_Medium.mp4", "Movie_Small.mp4"]

    # 先保留 Small，再整文件夹把合集A 全部标为 trash（带 previous），验证 trash_bytes 与一键撤回
    assert client.post(f"/api/movies/{ids['Movie_Small.mp4']}/category", json={"category": "keep"}).status_code == 200
    folder_resp = client.post(
        f"/api/movies/{ids['Action_Medium.mp4']}/folder-category",
        json={"category": "trash", "keep_ids": []},
        headers={"X-Confirm-Folder": "true"},
    )
    assert folder_resp.status_code == 200, folder_resp.text
    folder_data = folder_resp.json()
    assert folder_data["affected"] == 2
    assert len(folder_data["previous"]) == 2

    stats = client.get("/api/stats").json()
    assert stats["counts"]["trash"] == 2
    assert stats["trash_bytes"] == 6_000_000

    trash_list = client.get("/api/movies", params={"category": "trash", "sort": "size_desc", "q": "Action"}).json()
    assert trash_list["total"] == 1
    assert trash_list["total_bytes"] == 5_000_000

    # 一键撤回恢复 folder_data["previous"]（Medium -> unclassified, Small -> keep）
    restore_resp = client.post("/api/movies/restore-categories", json={"items": folder_data["previous"]})
    assert restore_resp.status_code == 200, restore_resp.text
    assert restore_resp.json()["restored"] == 2
    assert restore_resp.json()["counts"]["keep"] == 1
    assert restore_resp.json()["counts"]["unclassified"] == 2
    assert restore_resp.json()["counts"]["trash"] == 0


def test_video_preview_range_and_webp_screenshot_serving(v2_client) -> None:
    client, media, data = v2_client
    video = media / "预览测试" / "clip.mp4"
    _make_sample_mp4(video, duration=2.0, size="320x240")
    payload_bytes = video.read_bytes()
    assert len(payload_bytes) > 1024

    d_resp = client.post("/api/directories", json={"path": str(video.parent), "name": "预览测试"})
    assert d_resp.status_code == 201
    did = d_resp.json()["id"]

    stamp = "2026-06-01T00:00:00+00:00"
    with db.transaction() as tx:
        cur = tx.execute(
            """
            INSERT INTO movies
                (path, directory_id, filename, size, mtime, duration,
                 category, missing, screenshot_status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1.0, 2.0, 'unclassified', 0, 'ready', ?, ?)
            """,
            (str(video), did, video.name, len(payload_bytes), stamp, stamp),
        )
        movie_id = int(cur.lastrowid)

        # 放入 1 张 WebP 与 1 张 JPEG 截图验证双格式静态直出
        shot_dir = (data / "screenshots" / str(movie_id))
        shot_dir.mkdir(parents=True, exist_ok=True)
        webp_path = shot_dir / "0.webp"
        jpg_path = shot_dir / "1.jpg"
        webp_path.write_bytes(b"RIFF\x14\x00\x00\x00WEBPVP8 \x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00")
        jpg_path.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")
        tx.execute(
            "INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at) VALUES (?, 0, ?, 320, 240, ?, ?)",
            (movie_id, str(webp_path), webp_path.stat().st_size, stamp),
        )
        tx.execute(
            "INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at) VALUES (?, 1, ?, 320, 240, ?, ?)",
            (movie_id, str(jpg_path), jpg_path.stat().st_size, stamp),
        )

    # Range 206 验证且不得被 GZipMiddleware 压缩
    r206 = client.get(
        f"/api/media/video/{movie_id}",
        headers={"Range": "bytes=0-1023", "Accept-Encoding": "gzip"},
    )
    assert r206.status_code == 206
    assert r206.headers.get("content-encoding") is None
    assert r206.headers.get("content-range", "").startswith("bytes 0-1023/")
    assert len(r206.content) == 1024
    assert r206.content == payload_bytes[:1024]

    # 截图双后缀路由验证
    w_resp = client.get(f"/api/media/screenshots/{movie_id}/0.webp")
    assert w_resp.status_code == 200
    assert w_resp.headers["content-type"].startswith("image/webp")

    j_resp = client.get(f"/api/media/screenshots/{movie_id}/1.jpg")
    assert j_resp.status_code == 200
    assert j_resp.headers["content-type"].startswith("image/jpeg")

    # 可选 FFmpeg 转码预览验证（fragmented MP4）
    if FFMPEG:
        t_resp = client.get(f"/api/media/video/{movie_id}", params={"transcode": "true"})
        assert t_resp.status_code == 200
        assert t_resp.headers["content-type"].startswith("video/mp4")
        assert b"ftyp" in t_resp.content[:64]

    # 目录不再覆盖该片路径时返回 403 越界拒绝
    other_dir = media / "其他目录"
    other_dir.mkdir(parents=True, exist_ok=True)
    with db.transaction() as tx:
        tx.execute("UPDATE directories SET path = ? WHERE id = ?", (str(other_dir), did))
    denied = client.get(f"/api/media/video/{movie_id}")
    assert denied.status_code == 403


def test_directory_batch_create_and_auto_scan(v2_client) -> None:
    client, media, _data = v2_client
    dir_1 = media / "剧集"
    dir_2 = media / "动画"
    nested = dir_1 / "第一季"
    dir_1.mkdir(parents=True, exist_ok=True)
    dir_2.mkdir(parents=True, exist_ok=True)
    nested.mkdir(parents=True, exist_ok=True)
    _make_sample_mp4(nested / "Ep01.mp4", duration=2.0)
    _make_sample_mp4(dir_2 / "Anime01.mp4", duration=2.0)

    # 批量提交：2 个合法同级目录 + 1 个嵌套子目录(同批重叠) + 1 个越界路径，一次完成并自动扫描
    resp = client.post(
        "/api/directories/batch",
        json={
            "auto_scan": True,
            "items": [
                {"path": str(dir_1), "name": "剧集"},
                {"path": str(dir_2), "name": "动画"},
                {"path": str(nested), "name": "第一季"},
                {"path": str(media.parent), "name": "越界目录"},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["name"] for item in body["created"]] == ["剧集", "动画"]
    assert len(body["skipped"]) == 2
    assert body["scan_started"] is True

    _wait_scan_done(client)
    listed = client.get("/api/movies", params={"category": "unclassified"}).json()
    filenames = sorted(item["filename"] for item in listed["items"])
    assert filenames == ["Anime01.mp4", "Ep01.mp4"], filenames

    # 再次批量添加已存在目录 -> 跳过且不启动扫描
    dup_resp = client.post(
        "/api/directories/batch",
        json={"auto_scan": True, "items": [{"path": str(dir_1), "name": "剧集"}]},
    )
    assert dup_resp.status_code == 200
    assert dup_resp.json()["created"] == []
    assert len(dup_resp.json()["skipped"]) == 1
    assert dup_resp.json()["scan_started"] is False


def test_browse_direct_videos_and_media_root_add(v2_client) -> None:
    """影片直接放在 MEDIA_ROOT 根目录时，浏览返回直属影片数并允许直接添加 /media。"""
    client, media, _data = v2_client
    _make_sample_mp4(media / "DirectRootMovie.mp4", duration=2.0)

    browse = client.get("/api/directories/browse")
    assert browse.status_code == 200, browse.text
    bdata = browse.json()
    assert bdata["direct_video_count"] == 1
    assert bdata["current_already_added"] is False
    assert bdata["current_overlap_with"] is None

    # 直接添加 MEDIA_ROOT 本身
    added = client.post("/api/directories", json={"path": str(media), "name": "媒体根目录"})
    assert added.status_code == 201, added.text

    browse_after = client.get("/api/directories/browse").json()
    assert browse_after["current_already_added"] is True
    assert browse_after["current_overlap_with"] == "媒体根目录"


def test_desktop_mode_auto_auth_and_arbitrary_dir_and_browse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """桌面模式下无需登录即可访问，可添加 MEDIA_ROOT 之外的任意影片目录但仍拒绝 DATA_DIR。"""
    data = tmp_path / "app_data"
    media_root = tmp_path / "unused_media_root"
    external_dir = tmp_path / "arbitrary_drive_folder"
    static = tmp_path / "static"
    for d in (data, media_root, external_dir, static):
        d.mkdir(parents=True, exist_ok=True)
    (static / "index.html").write_text("<html><body>desktop</body></html>", encoding="utf-8")
    _make_sample_mp4(external_dir / "LocalDesk.mp4", duration=2.0)

    monkeypatch.setattr(config, "DESKTOP_MODE", True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEDIA_ROOT", media_root)
    monkeypatch.setattr(config, "STATIC_DIR", static)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "FFMPEG_BIN", FFMPEG or "ffmpeg")
    monkeypatch.setattr(config, "FFPROBE_BIN", shutil.which("ffprobe") or "ffprobe")

    db.set_db_path(data / "app.db")
    db.init_db()
    try:
        with TestClient(app) as client:
            sess = client.get("/api/auth/session")
            assert sess.status_code == 200
            assert sess.json()["authenticated"] is True
            assert sess.json()["auth_required"] is False
            assert sess.json()["desktop_mode"] is True

            # 无需登录即可调受保护接口
            browse_root = client.get("/api/directories/browse")
            assert browse_root.status_code == 200
            assert browse_root.json()["media_root"] == "此电脑"
            assert len(browse_root.json()["items"]) >= 1

            browse_ext = client.get("/api/directories/browse", params={"path": str(external_dir)})
            assert browse_ext.status_code == 200
            assert browse_ext.json()["direct_video_count"] == 1

            # 仍然拒绝把 DATA_DIR 当影片目录
            bad_data = client.post("/api/directories", json={"path": str(data)})
            assert bad_data.status_code == 400

            # 允许添加 MEDIA_ROOT 之外的任意本地文件夹
            ok_dir = client.post("/api/directories", json={"path": str(external_dir), "name": "本地桌面目录"})
            assert ok_dir.status_code == 201, ok_dir.text

            assert client.post("/api/scan", json={"mode": "full"}).status_code == 202
            _wait_scan_done(client)
            listed = client.get("/api/movies", params={"category": "unclassified"}).json()
            assert [m["filename"] for m in listed["items"]] == ["LocalDesk.mp4"]
            mid = listed["items"][0]["id"]

            r206 = client.get(f"/api/media/video/{mid}", headers={"Range": "bytes=0-127"})
            assert r206.status_code == 206
            assert len(r206.content) == 128
    finally:
        db.close_thread_connection()


def test_change_screenshot_cache_dir_and_migrate(monkeypatch, tmp_path):
    data = tmp_path / "data"
    media_root = tmp_path / "media"
    custom_cache = tmp_path / "custom_shots"
    video_dir = tmp_path / "videos"
    data.mkdir()
    media_root.mkdir()
    video_dir.mkdir()
    (video_dir / "CacheMigrate.mp4").write_bytes(b"fake-video-payload")

    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "MEDIA_ROOT", media_root)
    monkeypatch.setattr(config, "DESKTOP_MODE", True)
    monkeypatch.setattr(config, "FFMPEG_BIN", FFMPEG or "ffmpeg")
    monkeypatch.setattr(config, "FFPROBE_BIN", shutil.which("ffprobe") or "ffprobe")

    db.set_db_path(data / "app.db")
    db.init_db()
    try:
        with TestClient(app) as client:
            _wait_scan_done(client)
            assert client.post("/api/directories", json={"path": str(video_dir), "name": "测试盘"}).status_code == 201
            assert client.post("/api/scan", json={"mode": "full"}).status_code == 202
            _wait_scan_done(client)

            listed = client.get("/api/movies", params={"category": "unclassified"}).json()
            mid = listed["items"][0]["id"]
            default_shot_dir = data / "screenshots" / str(mid)
            default_shot_dir.mkdir(parents=True, exist_ok=True)
            shot_file = default_shot_dir / "shot_000.webp"
            shot_file.write_bytes(b"RIFFWEBPFAKE")
            with db.transaction() as tx:
                tx.execute(
                    """
                    INSERT INTO screenshots(movie_id, idx, path, width, height, bytes, created_at)
                    VALUES(?, 0, ?, 1280, 720, 12, '2026-01-01T00:00:00+00:00')
                    """,
                    (mid, str(shot_file)),
                )
                tx.execute(
                    "UPDATE movies SET screenshot_status='ready', screenshot_count=1 WHERE id=?",
                    (mid,),
                )

            cache0 = client.get("/api/cache").json()
            assert cache0["is_custom_dir"] is False
            assert Path(cache0["screenshot_dir"]) == (data / "screenshots").resolve()

            # 拒绝将已添加的媒体目录设为截图缓存目录
            overlap_resp = client.post(
                "/api/cache/screenshot-dir",
                json={"path": str(video_dir), "migrate": True},
            )
            assert overlap_resp.status_code == 400

            # 切换到自定义截图缓存目录并迁移已有文件
            move_resp = client.post(
                "/api/cache/screenshot-dir",
                json={"path": str(custom_cache), "migrate": True},
            )
            assert move_resp.status_code == 200, move_resp.text
            moved = move_resp.json()
            assert moved["is_custom_dir"] is True
            assert moved["migrated_images"] == 1
            assert moved["migrated_movies"] == 1
            assert (custom_cache / str(mid) / "shot_000.webp").is_file()
            assert not shot_file.exists()

            # 迁移后的截图可正常访问
            served = client.get(f"/api/media/screenshots/{mid}/0.webp")
            assert served.status_code == 200
            assert served.content == b"RIFFWEBPFAKE"

            # 不允许把当前截图缓存目录再添回媒体库
            bad_media = client.post("/api/directories", json={"path": str(custom_cache)})
            assert bad_media.status_code == 400

            # 验证重启后通过 settings_service 恢复同一自定义目录
            config.SCREENSHOT_DIR = data / "screenshots"
            applied = settings_service.apply_saved_screenshot_dir()
            assert applied == custom_cache.resolve()

            # 恢复默认目录并迁回截图
            reset_resp = client.post(
                "/api/cache/screenshot-dir",
                json={"path": "", "migrate": True},
            )
            assert reset_resp.status_code == 200, reset_resp.text
            reset_data = reset_resp.json()
            assert reset_data["is_custom_dir"] is False
            assert reset_data["migrated_images"] == 1
            assert (data / "screenshots" / str(mid) / "shot_000.webp").is_file()
            assert client.get(f"/api/media/screenshots/{mid}/0.webp").status_code == 200
    finally:
        db.close_thread_connection()


def test_screenshots_paused_blocks_workers_until_resumed(monkeypatch, tmp_path):
    data = tmp_path / "data"
    media_root = tmp_path / "media"
    video_dir = tmp_path / "videos"
    data.mkdir()
    media_root.mkdir()
    video_dir.mkdir()
    _make_sample_mp4(video_dir / "PausedDemo.mp4", duration=2.0)

    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "MEDIA_ROOT", media_root)
    monkeypatch.setattr(config, "DESKTOP_MODE", True)
    monkeypatch.setattr(config, "FFMPEG_BIN", FFMPEG or "ffmpeg")
    monkeypatch.setattr(config, "FFPROBE_BIN", shutil.which("ffprobe") or "ffprobe")
    monkeypatch.setenv("DK_INITIAL_PAUSED", "1")

    db.set_db_path(data / "app.db")
    db.init_db()
    try:
        with TestClient(app) as client:
            st0 = client.get("/api/stats").json()
            assert st0["screenshots_paused"] is True
            assert st0["directories_count"] == 0

            # 初始化暂停状态下，添加目录不自动触发截图
            assert (
                client.post(
                    "/api/directories/batch",
                    json={"items": [{"path": str(video_dir), "name": "视频"}], "auto_scan": False},
                ).status_code
                == 200
            )
            st1 = client.get("/api/stats").json()
            assert st1["directories_count"] == 1
            assert st1["counts"]["total"] == 0

            # 手动触发扫描后，影片入库但因 screenshots_paused=True 仍处于 pending 且目录无截图文件
            assert client.post("/api/scan", json={"mode": "full"}).status_code == 202
            _wait_scan_done(client)
            listed = client.get("/api/movies", params={"category": "unclassified"}).json()
            assert len(listed["items"]) == 1
            mid = listed["items"][0]["id"]
            assert listed["items"][0]["screenshot_status"] == "pending"

            time.sleep(0.5)
            shot_dir = data / "screenshots" / str(mid)
            assert not shot_dir.exists() or not any(shot_dir.iterdir())

            # 点击「开始」解除暂停，后台 worker 立即唤醒并在设置 FFmpeg 可用时生成截图
            res = client.patch("/api/settings", json={"screenshots_paused": False})
            assert res.status_code == 200
            assert res.json()["screenshots_paused"] is False
            st2 = client.get("/api/stats").json()
            assert st2["screenshots_paused"] is False
            if FFMPEG:
                ready = False
                for _ in range(80):
                    s = client.get(f"/api/movies/{mid}/screenshots").json()
                    if s["status"] == "ready":
                        ready = True
                        break
                    time.sleep(0.15)
                assert ready
    finally:
        db.close_thread_connection()
