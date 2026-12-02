"""回归：短 MPEG-TS 片尾快定位无输出时，截图引擎应回退时间点而不是整片失败。"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, config, db, settings_service, utils
from app.main import app

PASSWORD = "test-password"


def _make_ts(path: Path, seconds: float = 2.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
            "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-f", "mpegts", str(path),
        ],
        check=True,
        timeout=60,
    )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="本机没有 ffmpeg")
def test_short_ts_last_timestamp_falls_back(tmp_path, monkeypatch):
    data = tmp_path / "data"
    media = tmp_path / "media"
    static = tmp_path / "static"
    for path in (data, media, static):
        path.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    monkeypatch.setattr(config, "STATIC_DIR", static)
    monkeypatch.setattr(config, "SCREENSHOT_DIR", data / "screenshots")
    monkeypatch.setattr(config, "LOG_DIR", data / "logs")
    monkeypatch.setattr(config, "DB_PATH", data / "app.db")
    monkeypatch.setattr(config, "APP_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "SESSION_SECRET_ENV", "ts-test-secret-" + "t" * 32)
    monkeypatch.setattr(auth, "_secret_cache", None)
    utils.ensure_runtime_dirs()
    db.set_db_path(data / "app.db")
    db.init_db()
    settings_service.ensure_default_settings()
    settings_service.save_settings(
        {
            "auto_scan_enabled": False,
            "scan_on_startup": False,
            "screenshot_count": 9,
            "screenshot_concurrency": 1,
        }
    )
    library = media / "library"
    _make_ts(library / "边界.ts")

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 200
        assert client.post("/api/directories", json={"path": str(library)}).status_code == 201
        assert client.post("/api/scan", json={"mode": "incremental"}).status_code == 202
        deadline = time.time() + 30
        while time.time() < deadline:
            if not client.get("/api/scan/status").json()["running"]:
                break
            time.sleep(0.1)
        items = client.get("/api/movies?category=unclassified&page=1&page_size=10").json()["items"]
        assert len(items) == 1
        movie_id = items[0]["id"]
        deadline = time.time() + 90
        shot = None
        while time.time() < deadline:
            shot = client.get(f"/api/movies/{movie_id}/screenshots").json()
            if shot["status"] in {"ready", "failed"}:
                break
            time.sleep(0.2)
        assert shot is not None
        assert shot["status"] == "ready", shot
        assert shot["generated"] == 9, shot
        assert len(shot["screenshots"]) == 9
        assert client.get(shot["screenshots"][-1]["url"]).status_code == 200
    db.close_thread_connection()
