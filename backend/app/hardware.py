"""硬件配置探测与截图并发上限计算（仅使用标准库）。"""

from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Any

_CACHE_TTL_SECONDS = 60.0
_cached_profile: dict[str, Any] | None = None
_cached_at = 0.0


def _read_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _detect_cgroup_cpus() -> int | None:
    # cgroup v2: "max 100000" or "400000 100000"
    v2 = _read_text("/sys/fs/cgroup/cpu.max")
    if v2:
        parts = v2.split()
        if len(parts) >= 2 and parts[0] != "max":
            try:
                quota = int(parts[0])
                period = int(parts[1])
                if quota > 0 and period > 0:
                    return max(1, (quota + period - 1) // period)
            except ValueError:
                pass
    # cgroup v1
    quota_raw = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period_raw = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota_raw and period_raw:
        try:
            quota = int(quota_raw)
            period = int(period_raw)
            if quota > 0 and period > 0:
                return max(1, (quota + period - 1) // period)
        except ValueError:
            pass
    return None


def detect_cpu_count() -> tuple[int, int]:
    """返回 (宿主机逻辑核数, 容器/系统有效核数)。"""
    host_cpus = max(1, int(os.cpu_count() or 2))
    cg_cpus = _detect_cgroup_cpus() if os.name == "posix" else None
    effective = min(host_cpus, cg_cpus) if cg_cpus else host_cpus
    return host_cpus, max(1, effective)


def _detect_cgroup_memory_bytes() -> int | None:
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        raw = _read_text(path)
        if not raw or raw == "max":
            continue
        try:
            value = int(raw)
        except ValueError:
            continue
        # cgroup v1 无限制时常为接近 2^63 的极大值
        if 0 < value < (1 << 50):
            return value
    return None


def detect_memory_gb() -> float | None:
    """探测系统/容器可用总内存（GB），失败返回 None。"""
    total_bytes: int | None = None
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_bytes = int(stat.ullTotalPhys)
        except Exception:
            total_bytes = None
    else:
        meminfo = _read_text("/proc/meminfo")
        if meminfo:
            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        try:
                            total_bytes = int(parts[1]) * 1024
                        except ValueError:
                            pass
                    break
        cg_bytes = _detect_cgroup_memory_bytes()
        if cg_bytes is not None:
            total_bytes = min(total_bytes, cg_bytes) if total_bytes else cg_bytes
    if total_bytes is None or total_bytes <= 0:
        return None
    return round(total_bytes / (1024 ** 3), 2)


def detect_gpu_hint() -> str | None:
    if os.name != "posix":
        return None
    if Path("/dev/nvidia0").exists():
        return "nvidia"
    if Path("/dev/dri/renderD128").exists():
        return "vaapi/qsv"
    return None


def _compute_hardware_profile() -> dict[str, Any]:
    cpu_count, effective_cpus = detect_cpu_count()
    memory_gb = detect_memory_gb()
    gpu_hint = detect_gpu_hint()

    by_cpu = max(2, effective_cpus)
    if memory_gb is not None:
        by_mem = max(2, int(memory_gb / 0.75))
        computed_max = max(2, min(16, by_cpu, by_mem))
    else:
        computed_max = max(2, min(16, by_cpu))

    override_raw = os.environ.get("MAX_SCREENSHOT_CONCURRENCY", "").strip()
    max_concurrency = computed_max
    if override_raw:
        try:
            max_concurrency = max(1, min(32, int(override_raw)))
        except ValueError:
            max_concurrency = computed_max

    recommended = max(1, min(max_concurrency, max(2, effective_cpus // 2)))
    return {
        "cpu_count": cpu_count,
        "effective_cpus": effective_cpus,
        "memory_gb": memory_gb,
        "gpu_hint": gpu_hint,
        "max_concurrency": max_concurrency,
        "recommended_concurrency": recommended,
    }


def get_hardware_profile(refresh: bool = False) -> dict[str, Any]:
    """返回硬件信息与动态并发建议（默认缓存 60 秒；环境变量覆盖时实时生效）。"""
    global _cached_profile, _cached_at
    if os.environ.get("MAX_SCREENSHOT_CONCURRENCY", "").strip():
        return _compute_hardware_profile()
    now = time.monotonic()
    if refresh or _cached_profile is None or (now - _cached_at) >= _CACHE_TTL_SECONDS:
        _cached_profile = _compute_hardware_profile()
        _cached_at = now
    return dict(_cached_profile)


def get_max_concurrency() -> int:
    return int(get_hardware_profile()["max_concurrency"])
