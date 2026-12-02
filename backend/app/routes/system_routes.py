from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request

from .. import api_helpers, auth, config, hardware

logger = logging.getLogger(__name__)

health_router = APIRouter(tags=["system"])
router = APIRouter(prefix="/api", tags=["system"], dependencies=[Depends(auth.require_auth)])


@health_router.get("/api/health")
def health():
    return {
        "ok": True,
        "version": config.APP_VERSION,
        "ffmpeg": api_helpers.ffmpeg_ok(),
    }


@router.get("/stats")
def stats(request: Request):
    return api_helpers.build_stats(request)


@router.get("/system/info")
def system_info(request: Request):
    info = {
        "version": config.APP_VERSION,
        "data_dir": str(config.DATA_DIR),
        "media_root": str(config.MEDIA_ROOT),
        "static_ready": (config.STATIC_DIR / "index.html").is_file(),
        "ffmpeg_ok": api_helpers.ffmpeg_ok(),
        "hardware": hardware.get_hardware_profile(),
    }
    try:
        info["scan"] = request.app.state.scan_manager.status()
    except Exception:
        logger.exception("读取扫描状态失败")
    return info
