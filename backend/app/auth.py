"""基础登录保护：环境变量密码 + HMAC 签名会话 Cookie。

局域网防误操作级别；不依赖任何云服务或第三方账号。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request, Response, status

from . import config

_attempt_lock = threading.Lock()
_attempts: dict[str, list[float]] = {}
_secret_cache: bytes | None = None


def _session_secret() -> bytes:
    global _secret_cache
    if _secret_cache is not None:
        return _secret_cache
    env_secret = config.SESSION_SECRET_ENV
    # 忽略 .env.example 的占位符/过短值，避免用户复制后使用公开已知密钥。
    if env_secret and not env_secret.upper().startswith("CHANGE_ME") and len(env_secret) >= 16:
        _secret_cache = env_secret.encode("utf-8")
        return _secret_cache
    if env_secret:
        import logging

        logging.getLogger(__name__).warning(
            "SESSION_SECRET 为空、过短或仍是占位符，已改用 DATA_DIR 内自动生成的持久密钥"
        )
    path = Path(config.DATA_DIR) / ".session_secret"
    try:
        if path.is_file():
            data = path.read_bytes().strip()
            if len(data) >= 32:
                _secret_cache = data
                return data
        path.parent.mkdir(parents=True, exist_ok=True)
        data = secrets.token_bytes(48)
        # 采用独占创建，避免并发启动时互相覆盖。
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        _secret_cache = data
        return data
    except FileExistsError:
        data = path.read_bytes().strip()
        _secret_cache = data if len(data) >= 32 else secrets.token_bytes(48)
        return _secret_cache


def _password_fingerprint() -> str:
    return hashlib.sha256(config.APP_PASSWORD.encode("utf-8")).hexdigest()[:16]


def _sign(payload: str) -> str:
    mac = hmac.new(_session_secret(), payload.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def create_session_token() -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": int(time.time()) + config.LOGIN_COOKIE_MAX_AGE,
                "pwd": _password_fingerprint(),
                "nonce": secrets.token_hex(8),
            },
            separators=(",", ":"),
        ).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    return f"{payload}.{_sign(payload)}"


def verify_session_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    payload, signature = token.rsplit(".", 1)
    expected = _sign(payload)
    if not hmac.compare_digest(expected, signature):
        return False
    try:
        padding = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + padding))
    except (ValueError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("pwd") != _password_fingerprint():
        return False
    try:
        if int(data.get("exp", 0)) < int(time.time()):
            return False
    except (TypeError, ValueError):
        return False
    return True


def check_password(password: str) -> bool:
    return hmac.compare_digest(
        (password or "").encode("utf-8"), config.APP_PASSWORD.encode("utf-8")
    )


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def assert_login_allowed(request: Request) -> None:
    now = time.time()
    key = _client_key(request)
    with _attempt_lock:
        items = [t for t in _attempts.get(key, []) if now - t < config.LOGIN_WINDOW_SECONDS]
        _attempts[key] = items
        if len(items) >= config.LOGIN_MAX_FAILURES:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="登录失败次数过多，请稍后再试",
                headers={"Retry-After": str(config.LOGIN_WINDOW_SECONDS)},
            )


def record_login_failure(request: Request) -> None:
    key = _client_key(request)
    with _attempt_lock:
        _attempts.setdefault(key, []).append(time.time())


def clear_login_failures(request: Request) -> None:
    with _attempt_lock:
        _attempts.pop(_client_key(request), None)


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=config.COOKIE_NAME,
        value=token,
        max_age=config.LOGIN_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=config.COOKIE_SECURE,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(config.COOKIE_NAME, path="/")


def require_auth(request: Request) -> None:
    if config.DESKTOP_MODE:
        return
    if not verify_session_token(request.cookies.get(config.COOKIE_NAME)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或会话已过期",
        )
