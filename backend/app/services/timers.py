"""Persistent countdown timers (survive restarts)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from ..db import Database

log = logging.getLogger("lumi.timers")

OnFire = Callable[[dict[str, Any]], Awaitable[None]]


class TimerService:
    def __init__(self, db: Database, on_fire: OnFire) -> None:
        self.db = db
        self.on_fire = on_fire
        self._tasks: dict[str, asyncio.Task] = {}

    async def restore(self) -> None:
        for t in await self.db.fetchall("SELECT * FROM timers"):
            self._schedule(t)

    async def create(self, device_id: str, seconds: float, label: str = "", kind: str = "timer") -> dict[str, Any]:
        """`kind`: "timer" (a countdown) or "alarm" (rings at a time of day, up to a week ahead)."""
        limit = 8 * 24 * 3600 if kind == "alarm" else 24 * 3600
        if seconds <= 0 or seconds > limit:
            raise ValueError("Timers must be between 1 second and 24 hours" if kind != "alarm" else "Alarms can be set up to a week ahead")
        now = time.time()
        timer = {
            "id": uuid.uuid4().hex[:10],
            "device_id": device_id,
            "label": label[:60],
            "duration_s": seconds,
            "ends_at": now + seconds,
            "created_at": now,
            "kind": "alarm" if kind == "alarm" else "timer",
        }
        await self.db.execute(
            "INSERT INTO timers(id, device_id, label, duration_s, ends_at, created_at, kind) VALUES(:id,:device_id,:label,:duration_s,:ends_at,:created_at,:kind)",
            timer,
        )
        self._schedule(timer)
        return timer

    async def list(self, device_id: str | None = None) -> list[dict[str, Any]]:
        if device_id:
            return await self.db.fetchall("SELECT * FROM timers WHERE device_id = ? ORDER BY ends_at", (device_id,))
        return await self.db.fetchall("SELECT * FROM timers ORDER BY ends_at")

    async def cancel(self, timer_id: str) -> bool:
        task = self._tasks.pop(timer_id, None)
        if task:
            task.cancel()
        row = await self.db.fetchone("SELECT id FROM timers WHERE id = ?", (timer_id,))
        await self.db.execute("DELETE FROM timers WHERE id = ?", (timer_id,))
        return row is not None

    def _schedule(self, timer: dict[str, Any]) -> None:
        async def run() -> None:
            try:
                await asyncio.sleep(max(0.0, timer["ends_at"] - time.time()))
                await self.db.execute("DELETE FROM timers WHERE id = ?", (timer["id"],))
                self._tasks.pop(timer["id"], None)
                await self.on_fire(timer)
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("timer %s failed", timer["id"])

        self._tasks[timer["id"]] = asyncio.create_task(run())

    def shutdown(self) -> None:
        for t in self._tasks.values():
            t.cancel()
