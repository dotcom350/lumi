"""Kiosk tablet API: discovery probe, enrollment, long-poll and admin control."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import ADMIN_HASH_KEY, _bearer, require_admin
from ..config import VERSION
from ..context import ctx
from ..security import verify_password
from ..services.kiosks import COMMANDS, KioskGone, pin_matches

router = APIRouter(prefix="/api/kiosk")
admin_router = APIRouter(prefix="/api/admin/kiosks")

POLL_WAIT_MAX_S = 30.0
_attempts: dict[str, list[float]] = {}


def _limit(bucket: str, request: Request, max_hits: int, window_s: float = 300) -> None:
    key = f"{bucket}:{request.client.host if request.client else '?'}"
    hits = [t for t in _attempts.get(key, []) if t > time.time() - window_s]
    if len(hits) >= max_hits:
        raise HTTPException(429, "Too many attempts, try again in a few minutes")
    hits.append(time.time())
    _attempts[key] = hits


async def require_kiosk(request: Request) -> dict[str, Any]:
    kiosk = await ctx().kiosks.by_token(_bearer(request))
    if not kiosk:
        raise HTTPException(401, "Unknown kiosk")
    return kiosk


# ---------------------------------------------------------------------- tablet side
@router.get("/hello")
async def hello() -> dict[str, Any]:
    """Discovery probe: the app scans the LAN for this exact answer."""
    name = (await ctx().store.get()).general.assistant_name
    return {"lumi": True, "kiosk_api": 1, "version": VERSION, "name": name}


class EnrollBody(BaseModel):
    install_id: str = Field(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=128)
    android: str = Field(default="", max_length=32)
    app_version: str = Field(default="", max_length=32)


@router.post("/enroll")
async def enroll(body: EnrollBody, request: Request) -> dict[str, Any]:
    _limit("enroll", request, 20)
    name = body.name.strip() or body.model.strip() or "Tablet"
    info = {"model": body.model, "android": body.android, "app_version": body.app_version,
            "ip": request.client.host if request.client else None}
    kiosk, token = await ctx().kiosks.enroll(body.install_id, name, info)
    return {"kiosk_id": kiosk["id"], "token": token, "approved": bool(kiosk["approved"])}


@router.post("/poll")
async def poll(report: dict[str, Any], wait: float = 25, kiosk: dict[str, Any] = Depends(require_kiosk)) -> dict[str, Any]:
    try:
        return await ctx().kiosks.poll(kiosk["id"], report, max(0.0, min(wait, POLL_WAIT_MAX_S)))
    except KioskGone as exc:
        raise HTTPException(401, "Kiosk removed") from exc


class UnlockBody(BaseModel):
    secret: str = Field(min_length=1, max_length=256)


@router.post("/unlock")
async def unlock(body: UnlockBody, request: Request, kiosk: dict[str, Any] = Depends(require_kiosk)) -> dict[str, Any]:
    """Unlock from the tablet itself with the kiosk PIN or the admin password."""
    _limit("unlock", request, 8)
    c = ctx()
    s = await c.kiosks.settings()
    stored = await c.store.get_secret(ADMIN_HASH_KEY)
    ok = pin_matches(body.secret, s.get("unlock_pin")) or bool(stored and await asyncio.to_thread(verify_password, body.secret, stored))
    if not ok:
        await asyncio.sleep(0.5)
        raise HTTPException(403, "Wrong PIN or password")
    await c.kiosks.unlock(kiosk["id"])
    return {"ok": True}


# ---------------------------------------------------------------------- admin side
class KioskSettingsBody(BaseModel):
    auto_approve: bool | None = None
    lock_on_enroll: bool | None = None
    default_device_id: str | None = None
    unlock_pin: str | None = Field(default=None, pattern=r"^(\d{4,12})?$")  # "" clears it


@admin_router.get("")
async def list_kiosks(_: str = Depends(require_admin)) -> dict[str, Any]:
    k = ctx().kiosks
    return {"kiosks": await k.list(), "settings": k.public_settings(await k.settings())}


@admin_router.put("/settings")
async def kiosk_settings(body: KioskSettingsBody, _: str = Depends(require_admin)) -> dict[str, Any]:
    k = ctx().kiosks
    return k.public_settings(await k.update_settings(body.model_dump(exclude_unset=True)))


class KioskPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    device_id: str | None = None
    approved: bool | None = None
    locked: bool | None = None
    brightness: int | None = Field(default=None, ge=1, le=100)


@admin_router.patch("/{kiosk_id}")
async def update_kiosk(kiosk_id: str, body: KioskPatch, _: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        await ctx().kiosks.update(kiosk_id, body.model_dump(exclude_unset=True))
    except KeyError as exc:
        raise HTTPException(404, "Kiosk not found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return next(k for k in await ctx().kiosks.list() if k["id"] == kiosk_id)


class KioskCommand(BaseModel):
    type: Literal[COMMANDS]  # type: ignore[valid-type]


@admin_router.post("/{kiosk_id}/command")
async def kiosk_command(kiosk_id: str, body: KioskCommand, _: str = Depends(require_admin)) -> dict[str, Any]:
    try:
        await ctx().kiosks.command(kiosk_id, body.type)
    except KeyError as exc:
        raise HTTPException(404, "Kiosk not found") from exc
    return {"ok": True}


@admin_router.delete("/{kiosk_id}")
async def delete_kiosk(kiosk_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    await ctx().kiosks.delete(kiosk_id)
    return {"ok": True}
