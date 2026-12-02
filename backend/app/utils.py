"""通用工具与文件路径安全策略。

删除相关的所有路径判断都必须经过本模块，禁止在业务代码里自行拼接并删除路径。
"""

from __future__ import annotations

import os
import subprocess
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from . import config


def subprocess_kwargs() -> dict[str, Any]:
    """Windows 无控制台子进程参数：防止桌面版反复弹出黑色 FFmpeg 终端窗口。"""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def now_iso() -> str:
    """UTC ISO-8601 时间，数据库统一存这个格式。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def fmt_bytes(value: int | float) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def safe_text(value: object, limit: int = 500) -> str:
    text = str(value or "").replace("\x00", "").strip()
    return text[:limit]


def _normcase(value: str) -> str:
    # Windows 开发环境不区分大小写；NAS Linux 区分大小写。
    return os.path.normcase(value) if os.name == "nt" else value


def realpath(path: str | os.PathLike[str]) -> str:
    return os.path.realpath(os.path.abspath(os.fspath(path)))


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """realpath 后判断 path 是否严格位于 root 内（等于 root 不算“位于其内”）。"""
    target = _normcase(realpath(path))
    base = _normcase(realpath(root))
    if target == base:
        return False
    try:
        return os.path.commonpath([target, base]) == base
    except ValueError:
        return False


def is_within_or_equal(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    target = _normcase(realpath(path))
    base = _normcase(realpath(root))
    try:
        return os.path.commonpath([target, base]) == base
    except ValueError:
        return False


def paths_overlap(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    ar, br = _normcase(realpath(a)), _normcase(realpath(b))
    return ar == br or is_within(ar, br) or is_within(br, ar)


def ensure_runtime_dirs() -> None:
    for path in (config.DATA_DIR, config.SCREENSHOT_DIR, config.LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)


def _is_windows_protected_path(resolved: Path) -> bool:
    if os.name != "nt":
        return False
    sys_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\/") + "\\"
    try:
        if resolved == Path(sys_drive).resolve(strict=False):
            return True
    except OSError:
        pass
    protected_roots = [
        os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows",
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramData"),
    ]
    for raw in protected_roots:
        if not raw:
            continue
        try:
            if is_within_or_equal(resolved, raw):
                return True
        except OSError:
            continue
    return False


def is_allowed_media_path(resolved: Path) -> bool:
    """校验路径是否允许作为媒体扫描/读取/删除目标。"""
    if paths_overlap(resolved, config.SCREENSHOT_DIR):
        return False
    if not config.DESKTOP_MODE:
        return is_within_or_equal(resolved, config.MEDIA_ROOT)
    if is_within_or_equal(resolved, config.DATA_DIR):
        return False
    if _is_windows_protected_path(resolved):
        return False
    return True


def media_root_ok() -> tuple[bool, str]:
    if config.DESKTOP_MODE:
        return True, ""
    root = config.MEDIA_ROOT
    if not root.is_absolute():
        return False, "MEDIA_ROOT 必须是绝对路径"
    if str(root) in {"/", ""}:
        return False, "MEDIA_ROOT 不能是根目录"
    if not root.exists() or not root.is_dir():
        return False, f"媒体根目录不存在：{root}"
    if not os.access(root, os.R_OK | os.X_OK):
        return False, f"媒体根目录不可读：{root}"
    if is_within_or_equal(root, config.DATA_DIR):
        return False, "MEDIA_ROOT 不能位于应用数据目录内"
    return True, ""


def normalize_media_dir(raw: str) -> Path:
    """校验一个可添加的影片目录：绝对路径、存在、在允许范围内、不是符号链接逃逸。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("目录路径不能为空")
    if "\x00" in text:
        raise ValueError("目录路径包含非法字符")
    path = Path(text)
    if not path.is_absolute():
        hint = "例如 D:/Movies" if config.DESKTOP_MODE else "例如 /media/library/电影"
        raise ValueError(f"请填写目录绝对路径，{hint}")
    resolved = path.resolve(strict=False)
    if not resolved.exists():
        raise ValueError("目录不存在或未挂载到容器内")
    if not resolved.is_dir():
        raise ValueError("该路径不是目录")
    if is_within_or_equal(resolved, config.DATA_DIR):
        raise ValueError("不能扫描应用数据目录")
    if paths_overlap(resolved, config.SCREENSHOT_DIR):
        raise ValueError("不能将截图缓存目录或其父/子目录添加为媒体库")
    if not is_allowed_media_path(resolved):
        if config.DESKTOP_MODE:
            raise ValueError("不能直接添加系统目录或系统盘根目录，请选择具体影片文件夹")
        raise ValueError(f"目录必须位于媒体根目录 {config.MEDIA_ROOT} 内")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise ValueError("目录不可读，请检查文件夹权限")
    return resolved


def validate_screenshot_cache_dir(
    raw: str,
    configured_media_dirs: Iterable[str] = (),
) -> Path:
    """校验自定义截图缓存目录：绝对路径、可写、非系统目录且不与媒体目录或数据库目录重叠。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("截图保存目录不能为空")
    if "\x00" in text:
        raise ValueError("截图保存目录包含非法字符")
    path = Path(text)
    if not path.is_absolute():
        hint = "例如 D:/DK截图缓存" if config.DESKTOP_MODE else "需位于数据目录内"
        raise ValueError(f"请填写绝对路径，{hint}")
    resolved = path.resolve(strict=False)
    if resolved == Path(resolved.anchor) or str(resolved) in {"/", "\\"}:
        raise ValueError("不能直接将磁盘根目录设为截图保存目录，请新建或选择子文件夹")
    if _is_windows_protected_path(resolved):
        raise ValueError("不能将系统保护目录设为截图保存目录")
    if realpath(resolved) == realpath(config.DATA_DIR) or paths_overlap(resolved, config.LOG_DIR):
        raise ValueError("不能与数据库根目录或日志目录重叠，请选择单独的文件夹")
    if not config.DESKTOP_MODE:
        if not is_within(resolved, config.DATA_DIR):
            raise ValueError(f"容器模式下截图缓存必须位于数据目录 {config.DATA_DIR} 内")
        if paths_overlap(resolved, config.MEDIA_ROOT):
            raise ValueError("截图缓存目录不能与媒体根目录重叠")
    for raw_dir in configured_media_dirs:
        if not raw_dir:
            continue
        try:
            if paths_overlap(resolved, raw_dir):
                raise ValueError("截图保存目录不能与已添加的媒体目录重叠，请选择其他文件夹")
        except OSError:
            continue
    if resolved.is_symlink():
        raise ValueError("截图保存目录不能是符号链接")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("目标路径已存在且不是文件夹")
    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"无法创建截图保存目录：{human_error(exc)}") from exc
    probe = resolved / f".dk_cache_probe_{os.getpid()}"
    try:
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise ValueError(f"截图保存目录不可写：{human_error(exc)}") from exc
    return resolved


def validate_directory_db_path(path: str) -> Path | None:
    """校验数据库中保存的扫描目录仍然安全可用。"""
    try:
        p = Path(path)
        if not p.is_absolute():
            return None
        resolved = p.resolve(strict=True)
        if not resolved.is_dir():
            return None
        if not is_allowed_media_path(resolved):
            return None
        return resolved
    except (OSError, ValueError):
        return None


def validate_movie_for_delete(
    path: str,
    expected_size: int,
    expected_mtime: float,
    configured_dirs: Iterable[str],
) -> tuple[bool, str]:
    """删除前双重校验。返回 (是否允许, 拒绝原因)。

    安全边界：
    - 只接受绝对路径、常规文件、非符号链接；
    - realpath 后必须位于 MEDIA_ROOT，且位于用户当前配置的某个影片目录内；
    - 不允许删除目录；
    - 文件大小/修改时间必须与扫描入库时一致，避免路径被替换后误删新文件。
    """
    if not path or "\x00" in path:
        return False, "影片路径为空或非法"
    p = Path(path)
    if not p.is_absolute():
        return False, "影片路径不是绝对路径"
    try:
        st = p.lstat()
    except FileNotFoundError:
        return False, "源文件不存在（可能已被外部删除）"
    except OSError as exc:
        return False, f"无法读取源文件状态：{exc}"
    if p.is_symlink() or os.path.islink(path):
        return False, "拒绝删除符号链接"
    if not os.path.isfile(path) or not (st.st_mode & 0o170000) == 0o100000:
        return False, "目标不是常规文件"
    if st.st_size != int(expected_size):
        return False, "文件大小与扫描记录不一致，请重新扫描确认后重试"
    if abs(st.st_mtime - float(expected_mtime)) > 2.0:
        return False, "文件修改时间与扫描记录不一致，请重新扫描确认后重试"

    resolved = Path(realpath(p))
    if not is_allowed_media_path(resolved):
        return False, "目标超出授权媒体目录范围"
    allowed = False
    for raw_dir in configured_dirs:
        try:
            root = Path(raw_dir)
            if not root.is_absolute():
                continue
            root_real = Path(realpath(root))
            if is_within_or_equal(resolved, root_real):
                allowed = True
                break
        except (OSError, ValueError):
            continue
    if not allowed:
        return False, "目标不在用户已配置的影片目录内"
    return True, ""


def unlink_regular_file(path: Path, allowed_root: Path) -> None:
    """仅删除 allowed_root 内的常规文件，且拒绝符号链接。"""
    if not is_within(path, allowed_root) and realpath(path) != realpath(allowed_root):
        raise PermissionError("拒绝删除授权目录之外的文件")
    if path.is_symlink():
        raise PermissionError("拒绝删除符号链接")
    path.unlink()


def human_error(exc: BaseException) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    return unicodedata.normalize("NFC", message)[:500]
