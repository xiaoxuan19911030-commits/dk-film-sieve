from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import auth, db
from ..schemas import ScanRequest

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/scan",
    tags=["scan"],
    dependencies=[Depends(auth.require_auth)],
)


@router.post("", status_code=202)
async def start_scan(payload: ScanRequest, request: Request):
    rows = db.get_conn().execute("SELECT COUNT(*) AS n FROM directories").fetchone()
    if int(rows["n"]) == 0:
        raise HTTPException(status_code=400, detail="请先在设置中添加影片目录")
    manager = getattr(request.app.state, "scan_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="扫描服务尚未就绪")
    try:
        result = await manager.start_scan(payload.mode)
    except Exception:
        logger.exception("启动扫描失败")
        raise HTTPException(status_code=500, detail="启动扫描失败")
    return result


@router.get("/status")
def scan_status(request: Request):
    manager = getattr(request.app.state, "scan_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="扫描服务尚未就绪")
    return manager.status()
