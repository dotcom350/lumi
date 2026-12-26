"""Camera alerts: the server watches the cameras that have alerts on and tells the house when
something chosen (a person, a car, a dog…) appears.

Each watched camera keeps its light stream open (the same one the displays show, so watching
costs no extra connection) and a picture is checked about once a second. A thing must be seen
in two pictures in a row (one odd picture is no alert), and a camera alerts at most once per
cooldown. An alert goes to every display (a card with the photo) and to Telegram, and the
last ones are kept for the Admin.

The same checks also feed the live boxes the displays draw over a camera (`latest`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections import deque
from typing import TYPE_CHECKING, Any

from .cameras import CameraError
from .detector import draw, label_es

if TYPE_CHECKING:
    from .assistant import Assistant

log = logging.getLogger("lumi.alerts")

CHECK_EVERY_S = 0.9
CONFIRM_FRAMES = 2
KEEP_ALERTS = 40


class CameraAlerts:
    def __init__(self, assistant: Assistant) -> None:
        self.a = assistant
        self.recent: deque[dict[str, Any]] = deque(maxlen=KEEP_ALERTS)
        self.latest: dict[str, tuple[float, float, list[dict[str, Any]]]] = {}  # camera -> (frame time, checked at, found)
        self._tasks: dict[str, asyncio.Task] = {}
        self._last_alert: dict[str, float] = {}
        self._supervisor: asyncio.Task | None = None

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._supervisor is None or self._supervisor.done():
            self._supervisor = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        for t in [self._supervisor, *self._tasks.values()]:
            if t:
                t.cancel()
        self._tasks.clear()

    async def _supervise(self) -> None:
        """Keep one watcher per camera with alerts on (cameras come and go in the Admin)."""
        while True:
            try:
                wanted = {c["id"] for c in await self.a.cameras.items() if c.get("enabled", True) and c.get("alerts")}
                if not self.a.detector.available:
                    wanted = set()
                for cid in list(self._tasks):
                    if cid not in wanted or self._tasks[cid].done():
                        self._tasks.pop(cid).cancel()
                for cid in wanted - set(self._tasks):
                    self._tasks[cid] = asyncio.create_task(self._watch(cid))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("alerts supervisor: %s", e)
            await asyncio.sleep(5)

    # ---------------------------------------------------------------- watching
    async def _watch(self, camera_id: str) -> None:
        cams = self.a.cameras
        try:
            feed = await cams.feed(camera_id, "low")
        except CameraError:
            return
        feed.viewers += 1
        feed.start()
        streak = 0
        last_frame = 0.0
        try:
            while True:
                await asyncio.sleep(CHECK_EVERY_S)
                if feed.frame_at <= last_frame:
                    if not feed.running():
                        feed.start()
                    continue
                last_frame = feed.frame_at
                jpg = feed.frame
                settings = await self.a.store.get()
                cam = next((c for c in settings.cameras.items if c["id"] == camera_id), None)
                if not cam:
                    return
                try:
                    found = await self.a.detector.detect(jpg, settings.cameras.min_score)
                except Exception as e:  # noqa: BLE001
                    log.warning("detection failed on %s: %s", camera_id, e)
                    await asyncio.sleep(10)
                    continue
                self.latest[camera_id] = (last_frame, time.monotonic(), found)
                wanted = set(cam.get("alert_labels") or ["person"])
                hits = [f for f in found if f["label"] in wanted]
                streak = streak + 1 if hits else 0
                now = time.time()
                if (streak >= CONFIRM_FRAMES
                        and now - self._last_alert.get(camera_id, 0) >= settings.cameras.alert_cooldown_s
                        and now >= settings.cameras.alerts_muted_until):
                    self._last_alert[camera_id] = now
                    streak = 0
                    asyncio.create_task(self.alert(cam, jpg, hits))
        except asyncio.CancelledError:
            raise
        finally:
            feed.viewers -= 1
            feed.last_viewer = time.monotonic()

    async def detections(self, camera_id: str) -> list[dict[str, Any]]:
        """What is in the camera's picture now (for the boxes drawn over the live view)."""
        latest = self.latest.get(camera_id)
        if latest and time.monotonic() - latest[1] < 1.5:
            return latest[2]
        # The freshest picture of any stream being watched (the light one or the sharp one).
        feeds = [f for k, f in self.a.cameras.feeds.items() if k.startswith(camera_id + ":") and f.frame]
        if not feeds:
            await self.a.cameras.get(camera_id)  # an unknown camera says so
            return []
        f = max(feeds, key=lambda x: x.frame_at)
        if time.monotonic() - f.frame_at > 3:
            return []
        if latest and latest[0] == f.frame_at:
            return latest[2]
        settings = await self.a.store.get()
        found = await self.a.detector.detect(f.frame, settings.cameras.min_score)
        self.latest[camera_id] = (f.frame_at, time.monotonic(), found)
        return found

    # ---------------------------------------------------------------- alerting
    async def alert(self, cam: dict[str, Any], jpg: bytes, hits: list[dict[str, Any]]) -> dict[str, Any]:
        settings = await self.a.store.get()
        spanish = settings.telegram.language == "es" or settings.general.language == "es"
        photo = await asyncio.to_thread(draw, jpg, hits, spanish)
        labels = sorted({h["label"] for h in hits}, key=lambda x: (x != "person", x))
        alert = {
            "id": uuid.uuid4().hex[:12],
            "camera_id": cam["id"],
            "camera": cam["name"],
            "labels": labels,
            "labels_es": [label_es(x) for x in labels],
            "score": max(h["score"] for h in hits),
            "at": time.time(),
        }
        self.recent.appendleft({**alert, "jpg": photo})
        log.info("camera alert on %s: %s", cam["name"], ", ".join(labels))
        with contextlib.suppress(Exception):
            await self.a.hub.to_all_displays({"type": "camera_alert", "alert": alert})
        with contextlib.suppress(Exception):
            await self.a.telegram.send_alert(alert, photo)
        return alert

    def photo(self, alert_id: str) -> bytes | None:
        return next((x["jpg"] for x in self.recent if x["id"] == alert_id), None)

    def list(self) -> list[dict[str, Any]]:
        return [{k: v for k, v in x.items() if k != "jpg"} for x in self.recent]
