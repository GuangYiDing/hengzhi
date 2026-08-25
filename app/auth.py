"""管理台会话：游客只看公开展示，启停和密钥要密码。"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app.config import settings

COOKIE = "hz_desk"
TTL = 7 * 24 * 3600
_FAILS: dict[str, list[float]] = defaultdict(list)

auth_router = APIRouter()


class LoginBody(BaseModel):
    """管理密码。"""

    password: str


def password_set() -> bool:
    """是否已设管理密码。"""
    return bool((settings.desk_password or "").strip())


def is_loopback(request: Request) -> bool:
    """直连本机。反代过来的请求不算，避免服务器上误放行。"""
    if request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip"):
        return False
    host = (request.client.host if request.client else "") or ""
    return host in {"127.0.0.1", "::1", "testclient"}


def current_role(request: Request) -> str:
    """owner 能改配置；guest 只能看展示。"""
    if _valid_cookie(request):
        return "owner"
    if not password_set() and is_loopback(request):
        return "owner"
    return "guest"


def require_owner(request: Request) -> None:
    """管理接口门禁。"""
    if current_role(request) != "owner":
        raise HTTPException(401, "需要管理员登录")


def client_ip(request: Request) -> str:
    """登录失败计数用的地址。"""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return (request.client.host if request.client else "") or "0.0.0.0"


@auth_router.get("/auth/me")
def api_me(request: Request):
    """当前身份。前端据此决定展示页还是管理台。"""
    role = current_role(request)
    return {
        "role": role,
        "auth_required": password_set(),
        "loopback": is_loopback(request),
    }


@auth_router.post("/auth/login")
def api_login(body: LoginBody, request: Request, response: Response):
    """校验管理密码，写 HttpOnly cookie。"""
    if not password_set():
        raise HTTPException(400, "未设置管理密码。本机可直接进管理台；上线请在设置里填写。")
    ip = client_ip(request)
    if _too_many_fails(ip):
        raise HTTPException(429, "尝试过多，请稍后再试")
    if not _password_ok(body.password or ""):
        _FAILS[ip].append(time.time())
        raise HTTPException(401, "密码不对")
    _FAILS.pop(ip, None)
    response.set_cookie(
        key=COOKIE,
        value=_sign(),
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        max_age=TTL,
        path="/",
    )
    return {"ok": True, "role": "owner"}


@auth_router.post("/auth/logout")
def api_logout(response: Response):
    """清掉管理 cookie。"""
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


def _secret() -> bytes:
    """用管理密码派生签名钥，改密码后旧会话失效。"""
    raw = (settings.desk_password or "").strip() or "local"
    return hashlib.sha256(f"hengzhi|{raw}|session".encode()).digest()


def _sign(now: float | None = None) -> str:
    """签发 owner.过期时间.签名。"""
    exp = int((now or time.time()) + TTL)
    payload = f"owner.{exp}"
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _valid_cookie(request: Request) -> bool:
    """校验 cookie。"""
    raw = request.cookies.get(COOKIE) or ""
    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != "owner":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    if exp < time.time():
        return False
    payload = f"{parts[0]}.{parts[1]}"
    expect = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expect, parts[2])


def _password_ok(got: str) -> bool:
    """常时间比较。"""
    expect = (settings.desk_password or "").encode()
    raw = got.encode()
    if len(raw) != len(expect):
        hmac.compare_digest(expect, expect)
        return False
    return hmac.compare_digest(raw, expect)


def _too_many_fails(ip: str) -> bool:
    """10 分钟内失败超过 8 次则暂拒。"""
    now = time.time()
    hits = [t for t in _FAILS.get(ip, []) if now - t < 600]
    _FAILS[ip] = hits
    return len(hits) >= 8


def _cookie_secure(request: Request) -> bool:
    """HTTPS 才带 Secure。"""
    if (settings.desk_cookie_secure or "").strip().lower() in {"yes", "true", "1"}:
        return True
    if (settings.desk_cookie_secure or "").strip().lower() in {"no", "false", "0"}:
        return False
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return proto == "https"
