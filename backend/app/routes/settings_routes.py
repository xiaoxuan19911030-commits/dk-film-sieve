from __future__ import annotations

import asyncio
import logging

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import api_helpers, auth, cache_service, config, db, hardware, settings_service, utils
from ..schemas import CacheClearRequest, ScreenshotDirUpdate, SettingsPatch

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api",
    tags=["settings"],
    dependencies=[Depends(auth.require_auth)],
)

SCREENSHOT_SETTING_KEYS = {
    "screenshot_count",
    "screenshot_quality",
    "screenshot_concurrency",
}


def _hardware_with_webp(request: Request) -> dict:
    profile = hardware.get_hardware_profile()
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is not None:
        try:
            profile["webp_supported"] = bool(getattr(manager, "_webp_ok", True))
        except Exception:
            profile["webp_supported"] = True
    else:
        profile["webp_supported"] = True
    return profile


@router.get("/settings")
def get_settings(request: Request):
    return {
        **settings_service.load_settings(),
        "hardware": _hardware_with_webp(request),
    }


@router.patch("/settings")
async def patch_settings(payload: SettingsPatch, request: Request):
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    try:
        updated = settings_service.save_settings(patch)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is not None:
        try:
            manager.wake()
        except Exception:
            logger.exception("唤醒截图队列失败")
    scan_manager = getattr(request.app.state, "scan_manager", None)
    if scan_manager is not None:
        try:
            wake_fn = getattr(scan_manager, "wake", None)
            if callable(wake_fn):
                wake_fn()
            elif getattr(scan_manager, "_wake_event", None) is not None:
                scan_manager._wake_event.set()
        except Exception:
            logger.exception("唤醒扫描队列失败")
    changed_screenshot = bool(set(patch) & SCREENSHOT_SETTING_KEYS)
    return {
        **updated,
        "hardware": _hardware_with_webp(request),
        "screenshot_settings_changed": changed_screenshot,
        "note": "截图按原片分辨率生成（WebP 压缩）；修改数量或质量只影响以后新生成的影片，已有旧截图保持原样。展示大小只改变排版。"
        if changed_screenshot
        else None,
    }


@router.get("/cache")
async def cache_stats(request: Request):
    manager = getattr(request.app.state, "screenshot_manager", None)
    if manager is not None:
        try:
            return await asyncio.to_thread(manager.cache_stats, True)
        except Exception:
            logger.exception("读取截图缓存统计失败，回退数据库统计")
    return api_helpers.get_cache_stats()


@router.post("/cache/clear")
async def clear_cache(payload: CacheClearRequest, request: Request):
    manager = getattr(request.app.state, "screenshot_manager", None)
    if payload.movie_id is not None:
        if api_helpers.fetch_movie(db.get_conn(), payload.movie_id) is None:
            raise HTTPException(status_code=404, detail="影片不存在")
        try:
            if manager is not None:
                result = await asyncio.to_thread(manager.clear_cache, payload.movie_id)
            else:
                result = await asyncio.to_thread(cache_service.clear_movie, payload.movie_id)
        except Exception:
            logger.exception("清空影片截图缓存失败 movie_id=%s", payload.movie_id)
            raise HTTPException(status_code=500, detail="清理截图缓存失败")
        return result
    try:
        if manager is not None:
            result = await asyncio.to_thread(manager.clear_cache)
        else:
            result = await asyncio.to_thread(cache_service.clear_all)
    except Exception:
        logger.exception("清空全部截图缓存失败")
        raise HTTPException(status_code=500, detail="清理截图缓存失败")
    return result


@router.post("/cache/cleanup")
async def cleanup_cache(request: Request):
    manager = getattr(request.app.state, "screenshot_manager", None)
    try:
        if manager is not None:
            result = await asyncio.to_thread(manager.cleanup_cache)
        else:
            result = await asyncio.to_thread(cache_service.cleanup_to_limit)
    except Exception:
        logger.exception("截图容量清理失败")
        raise HTTPException(status_code=500, detail="截图容量清理失败")
    return result


@router.post("/cache/screenshot-dir")
async def update_screenshot_dir(payload: ScreenshotDirUpdate, request: Request):
    scan_manager = getattr(request.app.state, "scan_manager", None)
    if scan_manager is not None and scan_manager.status().get("running"):
        raise HTTPException(status_code=409, detail="正在扫描媒体目录，请等待扫描完成后再修改截图保存目录")
    delete_manager = getattr(request.app.state, "delete_manager", None)
    if delete_manager is not None and delete_manager.status().get("active_job_id") is not None:
        raise HTTPException(status_code=409, detail="正在执行删除任务，请等待完成后再修改截图保存目录")

    configured_dirs = [
        str(row["path"])
        for row in db.get_conn().execute("SELECT path FROM directories").fetchall()
        if row["path"]
    ]
    raw_path = (payload.path or "").strip()
    if not raw_path:
        target = config.default_screenshot_dir()
    else:
        try:
            target = utils.validate_screenshot_cache_dir(raw_path, configured_dirs)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    old_dir = Path(config.SCREENSHOT_DIR).resolve(strict=False)
    manager = getattr(request.app.state, "screenshot_manager", None)
    was_running = bool(manager is not None and getattr(manager, "_running", False))
    if manager is not None and was_running:
        await manager.stop()
    try:
        result = await asyncio.to_thread(
            cache_service.migrate_screenshot_dir, old_dir, target, bool(payload.migrate)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("修改截图保存目录失败：%s -> %s", old_dir, target)
        raise HTTPException(status_code=500, detail="修改截图保存目录失败")
    finally:
        if manager is not None and was_running:
            try:
                await manager.start()
            except Exception:
                logger.exception("重启截图引擎失败")
    return result
