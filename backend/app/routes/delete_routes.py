from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import auth, db
from ..schemas import DeleteCreate

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/delete",
    tags=["delete"],
    dependencies=[Depends(auth.require_auth)],
)


def _manager(request: Request):
    manager = getattr(request.app.state, "delete_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="删除服务尚未就绪")
    return manager


@router.post("/jobs", status_code=201)
async def create_delete_job(
    payload: DeleteCreate,
    request: Request,
    confirm: str | None = Header(default=None, alias="X-Confirm-Delete"),
):
    if (confirm or "").strip().lower() != "true":
        raise HTTPException(
            status_code=400,
            detail="删除操作需要二次确认（缺少 X-Confirm-Delete 头）",
        )
    manager = _manager(request)
    try:
        job = manager.create_job(payload.movie_ids)
    except ValueError as exc:
        invalid = getattr(exc, "invalid_ids", None)
        body = {"detail": str(exc)}
        if invalid:
            body["invalid_ids"] = invalid
        return JSONResponse(status_code=400, content=body)
    except Exception:
        logger.exception("创建删除任务失败")
        raise HTTPException(status_code=500, detail="创建删除任务失败")
    manager.wake()
    return {"job": job}


@router.get("/jobs")
def list_jobs(request: Request, limit: int = Query(10, ge=1, le=50)):
    manager = _manager(request)
    return {"items": manager.list_jobs(limit)}


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request):
    manager = _manager(request)
    job = manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="删除任务不存在")
    return job


@router.get("/jobs/{job_id}/items")
def get_job_items(
    job_id: int,
    request: Request,
    status: str = Query("all", pattern="^(all|pending|success|failed)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
):
    manager = _manager(request)
    result = manager.get_items(job_id, None if status == "all" else status, page, page_size)
    return result


@router.post("/jobs/{job_id}/retry-failed")
def retry_failed(job_id: int, request: Request):
    manager = _manager(request)
    try:
        new_job = manager.retry_failed(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("重试删除任务失败 job_id=%s", job_id)
        raise HTTPException(status_code=500, detail="重试删除任务失败")
    manager.wake()
    return {"job_id": new_job["id"], "job": new_job}


@router.get("/logs")
def delete_logs(limit: int = Query(50, ge=1, le=500)):
    rows = db.get_conn().execute(
        """
        SELECT id, movie_id, path, filename, result, error, created_at
          FROM deletion_audit ORDER BY id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return {"items": [dict(row) for row in rows]}
