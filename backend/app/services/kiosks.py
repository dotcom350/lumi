"""Kiosk tablets: the Lumi Android app (served at /APP).

A tablet finds the server on the LAN, enrolls itself (POST /api/kiosk/enroll) and
then long-polls POST /api/kiosk/poll. The server answers with the state the tablet
must be in (locked or not, brightness, which device it shows) plus one-shot
commands (reload, update...). Changes made in the admin panel wake the waiting poll,
so they apply within a second.

A kiosk only gets a display token (the credential the display page uses) once it is
approved and assigned to a device. Its own kiosk token only allows polling, so an
unknown tablet on the network never sees anything but the waiting screen.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
import uuid
from typing import Any

from ..db import Database, dumps, loads
from ..security import new_token, token_hash

SETTINGS_KEY = "kiosk"  # row in the settings table (not a Settings section)
ONLINE_WINDOW_S = 75  # a poll returns at most every ~25 s while the app runs
COMMANDS = ("reload", "restart_app", "update", "release")
PIN_ITERATIONS = 20_000

DEFAULT_SETTINGS: dict[str, Any] = {
    "auto_approve": False,
    "default_device_id": None,
    "lock_on_enroll": True,
    "unlock_pin": None,  # {"salt": hex, "hash": hex}: PBKDF2-HMAC-SHA1, checked offline by the app
}


def pin_verifier(pin: str, salt: bytes | None = None) -> dict[str, Any]:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha1", pin.encode(), salt, PIN_ITERATIONS)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": PIN_ITERATIONS}


def pin_matches(pin: str, verifier: dict[str, Any] | None) -> bool:
    if not verifier or not pin:
        return False
    expected = pin_verifier(pin, bytes.fromhex(verifier["salt"]))["hash"]
    return secrets.compare_digest(expected, verifier["hash"])


class KioskGone(Exception):
    """The kiosk record was deleted while its poll was waiting."""


class KioskService:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._events: dict[str, asyncio.Event] = {}
        self._commands: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------------ settings
    async def settings(self) -> dict[str, Any]:
        row = await self.db.fetchone("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,))
        return {**DEFAULT_SETTINGS, **(loads(row["value"], {}) if row else {})}

    async def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = await self.settings()
        if "unlock_pin" in patch:
            pin = patch.pop("unlock_pin")
            current["unlock_pin"] = pin_verifier(pin) if pin else None
        for key in ("auto_approve", "lock_on_enroll"):
            if key in patch:
                current[key] = bool(patch[key])
        if "default_device_id" in patch:
            current["default_device_id"] = patch["default_device_id"] or None
        await self.db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (SETTINGS_KEY, dumps(current)),
        )
        for kiosk_id in [r["id"] for r in await self.db.fetchall("SELECT id FROM kiosks")]:
            await self._bump(kiosk_id)  # the PIN verifier travels with the state
        return current

    @staticmethod
    def public_settings(s: dict[str, Any]) -> dict[str, Any]:
        return {**{k: v for k, v in s.items() if k != "unlock_pin"}, "unlock_pin_set": bool(s.get("unlock_pin"))}

    # ------------------------------------------------------------------ enrollment
    async def enroll(self, install_id: str, name: str, info: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Register a tablet. Re-enrolling an install id (app data wiped, token lost)
        keeps its name and device but needs approval again, unless auto-approve is on:
        whoever knows an install id must not inherit an approved display."""
        s = await self.settings()
        token = new_token()
        now = time.time()
        existing = await self.db.fetchone("SELECT * FROM kiosks WHERE install_id = ?", (install_id,))
        auto = bool(s["auto_approve"])
        device_id = (existing or {}).get("device_id")
        if auto and not device_id:
            device_id = await self._default_device(s)
        if existing:
            await self._revoke_display_token(existing)
            await self.db.execute(
                "UPDATE kiosks SET token_hash = ?, info = ?, approved = ?, device_id = ?, rev = rev + 1, last_seen = ? WHERE id = ?",
                (token_hash(token), dumps(info), int(auto), device_id, now, existing["id"]),
            )
            kiosk_id = existing["id"]
        else:
            kiosk_id = uuid.uuid4().hex[:10]
            await self.db.execute(
                "INSERT INTO kiosks(id, install_id, token_hash, name, info, device_id, approved, locked, rev, last_seen, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,1,?,?)",
                (kiosk_id, install_id, token_hash(token), name, dumps(info), device_id, int(auto), int(bool(s["lock_on_enroll"])), now, now),
            )
        return await self.get(kiosk_id), token  # type: ignore[return-value]

    async def _default_device(self, s: dict[str, Any]) -> str | None:
        if s.get("default_device_id") and await self.db.fetchone("SELECT 1 FROM devices WHERE id = ?", (s["default_device_id"],)):
            return s["default_device_id"]
        row = await self.db.fetchone("SELECT id FROM devices ORDER BY created_at LIMIT 1")
        return row["id"] if row else None

    async def get(self, kiosk_id: str) -> dict[str, Any] | None:
        return await self.db.fetchone("SELECT * FROM kiosks WHERE id = ?", (kiosk_id,))

    async def by_token(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        return await self.db.fetchone("SELECT * FROM kiosks WHERE token_hash = ?", (token_hash(token),))

    # ------------------------------------------------------------------ polling
    async def poll(self, kiosk_id: str, report: dict[str, Any], wait: float) -> dict[str, Any]:
        """Record the tablet's report and answer with its desired state. Waits (up to
        `wait` s) when the tablet is already up to date, so admin changes arrive at once."""
        event = self._events.setdefault(kiosk_id, asyncio.Event())
        kiosk = await self._record(kiosk_id, report)
        if not self._needs_answer(kiosk, report) and wait > 0:
            try:
                await asyncio.wait_for(event.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            kiosk = await self.get(kiosk_id)
            if not kiosk:
                raise KioskGone
        return await self._answer(kiosk, report)

    async def _record(self, kiosk_id: str, report: dict[str, Any]) -> dict[str, Any]:
        kiosk = await self.get(kiosk_id)
        if not kiosk:
            raise KioskGone
        status = {k: report.get(k) for k in (
            "locked", "lock_mode", "device_owner", "default_home", "battery", "charging", "ip", "server_url",
            "app_version", "app_version_code", "model", "android", "webview", "screen_on", "error",
        ) if k in report}
        status["seen_at"] = time.time()
        sets, params = ["status = ?", "last_seen = ?"], [dumps(status), time.time()]
        # Unlocked on the tablet itself with the PIN (maybe offline): the admin panel follows.
        if report.get("unlocked_locally") and kiosk["locked"]:
            sets += ["locked = 0", "rev = rev + 1"]
        await self.db.execute(f"UPDATE kiosks SET {', '.join(sets)} WHERE id = ?", (*params, kiosk_id))
        return await self.get(kiosk_id)  # type: ignore[return-value]

    def _needs_answer(self, kiosk: dict[str, Any], report: dict[str, Any]) -> bool:
        if self._commands.get(kiosk["id"]):
            return True
        if report.get("rev") != kiosk["rev"]:
            return True
        assigned = kiosk["device_id"] if kiosk["approved"] else None
        return report.get("device_id") != assigned

    async def _answer(self, kiosk: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
        s = await self.settings()
        display_token = None
        device = None
        if kiosk["approved"] and kiosk["device_id"]:
            device = await self.db.fetchone("SELECT id, name, room FROM devices WHERE id = ?", (kiosk["device_id"],))
        if device:
            valid = kiosk["display_token_hash"] and await self.db.fetchone(
                "SELECT 1 FROM display_tokens WHERE token_hash = ? AND device_id = ?", (kiosk["display_token_hash"], device["id"])
            )
            # The tablet lost its token (reinstall, rotated device token) or shows another device.
            if not valid or report.get("device_id") != device["id"]:
                display_token = await self._issue_display_token(kiosk, device["id"])
        elif kiosk["display_token_hash"]:
            await self._revoke_display_token(kiosk)
        commands = self._commands.pop(kiosk["id"], [])
        return {
            "kiosk_id": kiosk["id"],
            "name": kiosk["name"],
            "approved": bool(kiosk["approved"]),
            "rev": kiosk["rev"],
            "lock": bool(kiosk["locked"]),
            "brightness": kiosk["brightness"],
            "device": dict(device) if device else None,
            "display_token": display_token,
            "commands": commands,
            "unlock_pin": s.get("unlock_pin"),
        }

    async def _issue_display_token(self, kiosk: dict[str, Any], device_id: str) -> str:
        await self._revoke_display_token(kiosk)
        token = new_token()
        h = token_hash(token)
        await self.db.execute("INSERT INTO display_tokens(token_hash, device_id, created_at) VALUES(?,?,?)", (h, device_id, time.time()))
        await self.db.execute("UPDATE kiosks SET display_token_hash = ? WHERE id = ?", (h, kiosk["id"]))
        kiosk["display_token_hash"] = h
        return token

    async def _revoke_display_token(self, kiosk: dict[str, Any]) -> None:
        if kiosk.get("display_token_hash"):
            await self.db.execute("DELETE FROM display_tokens WHERE token_hash = ?", (kiosk["display_token_hash"],))
            await self.db.execute("UPDATE kiosks SET display_token_hash = NULL WHERE id = ?", (kiosk["id"],))
            kiosk["display_token_hash"] = None

    # ------------------------------------------------------------------ admin
    async def list(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT k.*, d.name AS device_name FROM kiosks k LEFT JOIN devices d ON d.id = k.device_id ORDER BY k.created_at"
        )
        return [self.out(r) for r in rows]

    def out(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "approved": bool(row["approved"]),
            "locked": bool(row["locked"]),
            "brightness": row["brightness"],
            "device_id": row["device_id"],
            "device_name": row.get("device_name"),
            "info": loads(row["info"], {}),
            "status": loads(row["status"], {}),
            "online": bool(row["last_seen"] and row["last_seen"] > time.time() - ONLINE_WINDOW_S),
            "last_seen": row["last_seen"],
            "created_at": row["created_at"],
        }

    async def update(self, kiosk_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        kiosk = await self.get(kiosk_id)
        if not kiosk:
            raise KeyError(kiosk_id)
        sets: list[str] = []
        params: list[Any] = []
        if patch.get("name"):
            sets.append("name = ?")
            params.append(patch["name"])
        if "device_id" in patch:
            device_id = patch["device_id"] or None
            if device_id and not await self.db.fetchone("SELECT 1 FROM devices WHERE id = ?", (device_id,)):
                raise ValueError("Device not found")
            sets.append("device_id = ?")
            params.append(device_id)
        for key in ("approved", "locked"):
            if key in patch and patch[key] is not None:
                sets.append(f"{key} = ?")
                params.append(int(bool(patch[key])))
        if "brightness" in patch:
            sets.append("brightness = ?")
            params.append(patch["brightness"])
        if sets:
            # Unassigned, moved or no longer approved: the old display token stops working now,
            # not at the tablet's next poll (it may be offline).
            moved = "device_id" in patch and (patch["device_id"] or None) != kiosk["device_id"]
            if moved or patch.get("approved") is False:
                await self._revoke_display_token(kiosk)
            await self.db.execute(f"UPDATE kiosks SET {', '.join(sets)}, rev = rev + 1 WHERE id = ?", (*params, kiosk_id))
            self._wake(kiosk_id)
        return await self.get(kiosk_id)  # type: ignore[return-value]

    async def command(self, kiosk_id: str, kind: str) -> None:
        if kind not in COMMANDS:
            raise ValueError(f"Unknown command {kind}")
        if not await self.get(kiosk_id):
            raise KeyError(kiosk_id)
        self._commands.setdefault(kiosk_id, []).append({"id": uuid.uuid4().hex[:8], "type": kind})
        self._wake(kiosk_id)

    async def delete(self, kiosk_id: str) -> None:
        kiosk = await self.get(kiosk_id)
        if kiosk:
            await self._revoke_display_token(kiosk)
            await self.db.execute("DELETE FROM kiosks WHERE id = ?", (kiosk_id,))
        self._commands.pop(kiosk_id, None)
        self._wake(kiosk_id)

    async def unlock(self, kiosk_id: str) -> None:
        await self.db.execute("UPDATE kiosks SET locked = 0, rev = rev + 1 WHERE id = ?", (kiosk_id,))
        self._wake(kiosk_id)

    async def _bump(self, kiosk_id: str) -> None:
        await self.db.execute("UPDATE kiosks SET rev = rev + 1 WHERE id = ?", (kiosk_id,))
        self._wake(kiosk_id)

    def _wake(self, kiosk_id: str) -> None:
        event = self._events.pop(kiosk_id, None)
        if event:
            event.set()
