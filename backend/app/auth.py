"""Authentication dependencies.

* Admin: password login -> opaque session token (hashed in SQLite), sent as
  `Authorization: Bearer <token>`.
* Devices (displays and agents): per-device token, sent as
  `Authorization: Bearer <token>` or `?token=` (WebSockets / media elements).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from .context import ctx
from .security import new_token, token_hash, verify_password

ADMIN_HASH_KEY = "admin_password_hash"


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.query_params.get("token", "")


async def admin_login(password: str) -> str | None:
    stored = await ctx().store.get_secret(ADMIN_HASH_KEY)
    if not stored or not verify_password(password, stored):
        return None
    token = new_token()
    expires = time.time() + ctx().cfg.session_ttl_hours * 3600
    await ctx().db.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (time.time(),))
    await ctx().db.execute("INSERT INTO admin_sessions(token_hash, expires_at) VALUES(?,?)", (token_hash(token), expires))
    return token


async def admin_logout(token: str) -> None:
    await ctx().db.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash(token),))


async def is_admin_token(token: str) -> bool:
    if not token:
        return False
    row = await ctx().db.fetchone(
        "SELECT 1 FROM admin_sessions WHERE token_hash = ? AND expires_at > ?", (token_hash(token), time.time())
    )
    return row is not None


async def require_admin(request: Request) -> str:
    token = _bearer(request)
    if not await is_admin_token(token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Admin authentication required")
    return token


@dataclass
class Principal:
    device: dict[str, Any] | None  # None for admin
    admin: bool

    @property
    def device_id(self) -> str | None:
        return self.device["id"] if self.device else None


async def require_device_or_admin(request: Request) -> Principal:
    token = _bearer(request)
    device = await ctx().hub.device_by_token(token)
    if device:
        return Principal(device=device, admin=False)
    if await is_admin_token(token):
        return Principal(device=None, admin=True)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Device or admin authentication required")


async def require_device(principal: Principal = Depends(require_device_or_admin)) -> Principal:
    if principal.device is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "A paired device token is required")
    return principal


def device_scope(principal: Principal, device_id: str) -> None:
    """Devices may only act on themselves, plus room-targeted voice commands which are
    resolved server-side. Admins may act on any device."""
    if principal.admin:
        return
    if principal.device_id != device_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed for this device")
