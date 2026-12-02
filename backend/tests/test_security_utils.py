"""路径安全与登录会话的最小安全回归测试（不依赖应用/后台任务）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app import auth, config, utils


def _make_file(path: Path, content: bytes = b"video-bytes") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_path_containment_and_overlap(tmp_path):
    root = tmp_path / "media"
    child = root / "movies" / "a.mp4"
    _make_file(child)
    other = tmp_path / "outside"
    _make_file(other / "b.mp4")
    assert utils.is_within(child, root)
    assert not utils.is_within(root, root)
    assert utils.paths_overlap(root, root / "movies")
    assert utils.paths_overlap(root, root)
    assert not utils.paths_overlap(root, other)


def test_delete_validation_accepts_configured_regular_file(tmp_path, monkeypatch):
    media = tmp_path / "media"
    movie = _make_file(media / "library" / "film.mkv")
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    stat = movie.stat()
    allowed, reason = utils.validate_movie_for_delete(
        str(movie), stat.st_size, stat.st_mtime, [str(media / "library")]
    )
    assert allowed, reason


def test_delete_validation_rejects_changed_file(tmp_path, monkeypatch):
    media = tmp_path / "media"
    movie = _make_file(media / "library" / "film.mkv")
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    stat = movie.stat()
    allowed, reason = utils.validate_movie_for_delete(
        str(movie), stat.st_size + 1, stat.st_mtime, [str(media / "library")]
    )
    assert not allowed
    assert "大小" in reason


def test_delete_validation_rejects_outside_configured_dir(tmp_path, monkeypatch):
    media = tmp_path / "media"
    movie = _make_file(media / "other" / "film.mkv")
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    stat = movie.stat()
    allowed, reason = utils.validate_movie_for_delete(
        str(movie), stat.st_size, stat.st_mtime, [str(media / "library")]
    )
    assert not allowed
    assert "已配置" in reason


def test_delete_validation_rejects_symlink(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    outside = _make_file(tmp_path / "outside.mp4")
    link = media / "library" / "link.mp4"
    link.parent.mkdir(parents=True)
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前 Windows 环境不允许创建符号链接")
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    stat = link.lstat()
    allowed, reason = utils.validate_movie_for_delete(
        str(link), stat.st_size, stat.st_mtime, [str(media / "library")]
    )
    assert not allowed
    assert "符号链接" in reason
    assert outside.exists()


def test_normalize_media_dir_rejects_outside_and_missing(tmp_path, monkeypatch):
    media = tmp_path / "media"
    (media / "library").mkdir(parents=True)
    monkeypatch.setattr(config, "MEDIA_ROOT", media)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    ok = utils.normalize_media_dir(str(media / "library"))
    assert ok == (media / "library").resolve()
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(ValueError, match="媒体根目录"):
        utils.normalize_media_dir(str(tmp_path / "elsewhere"))
    with pytest.raises(ValueError, match="不存在"):
        utils.normalize_media_dir(str(media / "nope"))


def test_placeholder_session_secret_is_replaced_with_persistent_random(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SESSION_SECRET_ENV", "CHANGE_ME_random_secret_at_least_32_characters")
    monkeypatch.setattr(config, "APP_PASSWORD", "placeholder-test")
    monkeypatch.setattr(auth, "_secret_cache", None)
    token = auth.create_session_token()
    secret_file = tmp_path / ".session_secret"
    assert secret_file.is_file()
    assert secret_file.stat().st_size >= 32
    # 模拟重启：重新从文件读取，旧会话仍有效，且不是占位符。
    monkeypatch.setattr(auth, "_secret_cache", None)
    assert auth.verify_session_token(token)
    assert secret_file.read_bytes().strip() != config.SESSION_SECRET_ENV.encode("utf-8")


def test_session_token_roundtrip_and_password_change(monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET_ENV", "test-secret-" + "x" * 32)
    monkeypatch.setattr(config, "APP_PASSWORD", "first-password")
    monkeypatch.setattr(auth, "_secret_cache", None)
    token = auth.create_session_token()
    assert auth.verify_session_token(token)
    assert not auth.verify_session_token(token + "x")
    assert not auth.verify_session_token("")
    # 修改密码后旧会话自动失效。
    monkeypatch.setattr(config, "APP_PASSWORD", "second-password")
    monkeypatch.setattr(auth, "_secret_cache", None)
    assert not auth.verify_session_token(token)
    assert auth.check_password("second-password")
    assert not auth.check_password("first-password")
