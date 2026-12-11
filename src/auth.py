"""Desktop-local administrator identity and localhost CSRF guards.

The application has no central account service and no device authorization.
FastAPI still uses a dependency so authorization remains explicit at route
boundaries, and mutating endpoints enforce strict local Origin/Sec-Fetch-Site
checks (plus a per-launch shutdown token for desktop sidecar shutdown) to block
cross-site simple-POST CSRF attacks from arbitrary browser tabs.
"""

from __future__ import annotations

from dataclasses import dataclass
import hmac
import os
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


Role = Literal["administrator"]
LOCAL_ADMIN_USERNAME = "local-admin"
SHUTDOWN_TOKEN_ENV = "CAD_DESKTOP_SHUTDOWN_TOKEN"
SHUTDOWN_TOKEN_HEADER = "x-cad-shutdown-token"
_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})
ALLOWED_LOCAL_ORIGINS = frozenset(
    {
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
    }
)


@dataclass(frozen=True)
class AuthenticatedUser:
    username: str = LOCAL_ADMIN_USERNAME
    role: Role = "administrator"

    @property
    def is_administrator(self) -> bool:
        return True


LOCAL_ADMIN = AuthenticatedUser()


def require_user(_request: Request) -> AuthenticatedUser:
    """Return the sole local administrator; no password or token is stored."""
    return LOCAL_ADMIN


def is_allowed_origin(origin: str, host: str | None = None) -> bool:
    """Allow only trusted local UI origins or exact same-origin loopback hosts."""
    cleaned = origin.strip().rstrip("/")
    if not cleaned or cleaned.lower() == "null":
        return False
    lowered = cleaned.lower()
    if lowered in ALLOWED_LOCAL_ORIGINS:
        return True
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    if host:
        normalized_host = host.strip().lower()
        if parsed.netloc.lower() == normalized_host and _is_loopback_hostname(parsed.hostname):
            return True
    return False


def verify_local_csrf(request: Request) -> None:
    """Reject cross-origin or cross-site browser requests to mutating routes."""
    if request.method.upper() not in _MUTATING_METHODS:
        return
    host = request.headers.get("host")
    origin = request.headers.get("origin")
    if origin is not None:
        if not is_allowed_origin(origin, host):
            raise HTTPException(status_code=403, detail="拒绝来自非本机受信任来源的请求。")
        return
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(status_code=403, detail="拒绝跨站请求。")
    referer = request.headers.get("referer")
    if referer:
        parsed = urlsplit(referer.strip())
        if parsed.scheme and parsed.netloc:
            referer_origin = f"{parsed.scheme}://{parsed.netloc}"
            if not is_allowed_origin(referer_origin, host):
                raise HTTPException(status_code=403, detail="拒绝来自非本机受信任来源的请求。")


def verify_desktop_shutdown_request(request: Request) -> None:
    """Enforce CSRF origin checks and optional per-launch shutdown token."""
    verify_local_csrf(request)
    expected_token = os.getenv(SHUTDOWN_TOKEN_ENV, "").strip()
    if expected_token:
        provided_token = request.headers.get(SHUTDOWN_TOKEN_HEADER, "")
        if not provided_token or not hmac.compare_digest(provided_token, expected_token):
            raise HTTPException(status_code=403, detail="桌面关闭凭证无效。")


def _is_loopback_hostname(hostname: str | None) -> bool:
    if not hostname:
        return False
    return hostname.lower() in {"127.0.0.1", "localhost", "::1"}
