"""扫描安全回归：符号链接 / Windows 目录联接不能把媒体根目录外的文件导入。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app import config
from app.scanner import iter_video_files


def _make_video(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake-video")


def test_scanner_skips_windows_junction_escape(tmp_path, monkeypatch):
    media = tmp_path / "media"
    library = media / "library"
    outside = tmp_path / "outside"
    library.mkdir(parents=True)
    outside.mkdir()
    _make_video(library / "inside.mp4")
    _make_video(outside / "outside_secret.mp4")
    junction = library / "escape"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not os.path.exists(junction):
            pytest.skip(f"当前环境不允许创建目录联接：{result.stderr}")
    else:
        try:
            os.symlink(outside, junction, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("当前环境不允许创建目录符号链接")
    monkeypatch.setattr(config, "MEDIA_ROOT", media.resolve())
    try:
        names = {Path(path).name for path, _size, _mtime in iter_video_files(library)}
        assert "inside.mp4" in names
        assert "outside_secret.mp4" not in names
        assert all("outside" not in str(path) for path in [p for p, _s, _m in iter_video_files(library)] if path)
    finally:
        if junction.exists() or junction.is_symlink():
            try:
                if os.name == "nt":
                    os.rmdir(junction)
                else:
                    junction.unlink()
            except OSError:
                pass
