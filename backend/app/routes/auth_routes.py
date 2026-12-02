from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from .. import auth, config
from ..schemas import LoginRequest

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response):
    auth.assert_login_allowed(request)
    if not auth.check_password(payload.password):
        auth.record_login_failure(request)
        return JSONResponse(
            status_code=401,
            content={"detail": "密码错误"},
        )
    auth.clear_login_failures(request)
    token = auth.create_session_token()
    auth.set_session_cookie(response, token)
    return {"authenticated": True, "version": config.APP_VERSION}


@router.post("/logout", status_code=204)
def logout(response: Response):
    auth.clear_session_cookie(response)
    response.status_code = 204
    return response


@router.get("/session")
def session(request: Request):
    if config.DESKTOP_MODE:
        return {
            "authenticated": True,
            "auth_required": False,
            "desktop_mode": True,
            "version": config.APP_VERSION,
        }
    authenticated = auth.verify_session_token(request.cookies.get(config.COOKIE_NAME))
    return {
        "authenticated": authenticated,
        "auth_required": True,
        "desktop_mode": False,
        "version": config.APP_VERSION,
    }
