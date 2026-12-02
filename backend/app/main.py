"""DK 影片快筛 FastAPI 入口。"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api_helpers, config, db, settings_service, utils
from .deleter import DeleteManager
from .routes.auth_routes import router as auth_router
from .routes.delete_routes import router as delete_router
from .routes.directory_routes import router as directory_router
from .routes.movie_routes import router as movie_router
from .routes.scan_routes import router as scan_router
from .routes.settings_routes import router as settings_router
from .routes.system_routes import health_router, router as system_router
from .scanner import ScanManager
from .screenshotter import ScreenshotManager

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    utils.ensure_runtime_dirs()
    db.init_db()
    settings_service.ensure_default_settings()
    settings_service.apply_saved_screenshot_dir()
    media_ok, media_message = utils.media_root_ok()
    if media_ok:
        logger.info("媒体根目录可用：%s", config.MEDIA_ROOT)
    else:
        logger.warning("媒体根目录不可用：%s", media_message)
    if config.APP_PASSWORD == "admin123":
        logger.warning("当前使用默认密码 admin123，请通过 APP_PASSWORD 环境变量修改！")

    scan_manager = ScanManager()
    screenshot_manager = ScreenshotManager()
    delete_manager = DeleteManager()
    app.state.scan_manager = scan_manager
    app.state.screenshot_manager = screenshot_manager
    app.state.delete_manager = delete_manager
    try:
        await screenshot_manager.start()
        await delete_manager.start()
        await scan_manager.start()
        logger.info("DK 影片快筛 %s 已启动，媒体目录 %s", config.APP_VERSION, config.MEDIA_ROOT)
        yield
    finally:
        logger.info("正在停止后台任务...")
        for name, manager in (
            ("scan", scan_manager),
            ("delete", delete_manager),
            ("screenshot", screenshot_manager),
        ):
            try:
                await manager.stop()
            except Exception:
                logger.exception("停止 %s 管理器失败", name)
        try:
            db.get_conn().execute("PRAGMA optimize")
        except Exception:
            pass
        db.close_thread_connection()


class _SelectiveGZipMiddleware(GZipMiddleware):
    """跳过媒体流接口（视频 Range / 已压缩 WebP/JPEG），其余 JSON/文本正常 gzip。"""

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and str(scope.get("path", "")).startswith("/api/media/"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

app.add_middleware(_SelectiveGZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'self'",
    )
    if request.url.path.startswith("/assets/"):
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    content = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    if errors:
        loc = ".".join(str(p) for p in errors[0].get("loc", []) if p != "body")
        msg = errors[0].get("msg", "参数不合法")
        detail = f"参数不合法：{loc} {msg}".strip()
    else:
        detail = "请求参数不合法"
    return JSONResponse(status_code=422, content={"detail": detail})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("未处理请求异常 %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误，请查看容器日志"})


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(system_router)
app.include_router(movie_router)
app.include_router(directory_router)
app.include_router(scan_router)
app.include_router(settings_router)
app.include_router(delete_router)


def _index_file() -> Path:
    return config.STATIC_DIR / "index.html"


@app.get("/api/{full_path:path}", include_in_schema=False)
def api_not_found(full_path: str):
    return JSONResponse(status_code=404, content={"detail": "接口不存在"})


PLACEHOLDER_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DK 影片快筛</title>
<style>body{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
main{max-width:640px;padding:32px;border:1px solid #30363d;border-radius:16px;background:#161b22}h1{font-size:22px}code{background:#0d1117;padding:2px 6px;border-radius:4px;color:#7ee787}</style>
</head><body><main><h1>前端尚未构建</h1>
<p>这是后端服务。请在前端目录执行 <code>npm install &amp;&amp; npm run build</code>，或使用项目 Docker 镜像访问完整界面。</p>
<p>开发模式：<code>cd frontend &amp;&amp; npm run dev</code>，然后访问 Vite 提示的地址。</p>
<p>API 健康检查：<a style="color:#58a6ff" href="/api/health">/api/health</a></p>
</main></body></html>"""


@app.get("/", include_in_schema=False)
def serve_root():
    index = _index_file()
    if index.is_file():
        return FileResponse(str(index), headers={"Cache-Control": "no-cache"})
    return HTMLResponse(PLACEHOLDER_HTML)


@app.get("/{path:path}", include_in_schema=False)
def serve_spa(path: str):
    if not path or path.startswith("api/"):
        return JSONResponse(status_code=404, content={"detail": "资源不存在"})
    if path == "api":
        return JSONResponse(status_code=404, content={"detail": "资源不存在"})
    base = config.STATIC_DIR.resolve()
    candidate = (base / path).resolve()
    try:
        if candidate.is_file() and utils.is_within_or_equal(candidate, base) and candidate.name != "index.html":
            headers = {}
            if candidate.suffix in {".svg", ".png", ".ico", ".webp", ".woff2", ".css", ".js"}:
                headers["Cache-Control"] = "public, max-age=86400"
            return FileResponse(str(candidate), headers=headers)
    except (OSError, ValueError):
        pass
    index = _index_file()
    if index.is_file():
        return FileResponse(str(index), headers={"Cache-Control": "no-cache"})
    return HTMLResponse(PLACEHOLDER_HTML)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
