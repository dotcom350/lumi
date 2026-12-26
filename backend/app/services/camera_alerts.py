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
from .intruder import Intruder
from .recorder import EVENT_LABELS

if TYPE_CHECKING:
    from .assistant import Assistant

log = logging.getLogger("lumi.alerts")

CHECK_EVERY_S = 0.9
CONFIRM_FRAMES = 2
KEEP_ALERTS = 40
FLASH_S = 40  # police lights: the strip's own red and blue effect this long, then back to how they were
MOTION_PIXELS = 0.06  # share of the picture that changed: unusual motion (for recordings)
KEEP_EVENTS = 40  # per camera: what appeared, for the detection view
GONE_AFTER_S = 20  # a thing unseen this long and seen again is a new event


class CameraAlerts:
    def __init__(self, assistant: Assistant) -> None:
        self.a = assistant
        self.recent: deque[dict[str, Any]] = deque(maxlen=KEEP_ALERTS)
        self._last_warning: dict[str, float] = {}
        self.intruder = Intruder(assistant)
        self._small: dict[str, Any] = {}
        self._moving: dict[str, int] = {}
        self._flash_until = 0.0
        self._restore: dict[str, Any] = {"power": False}
        self.latest: dict[str, tuple[float, float, list[dict[str, Any]]]] = {}  # camera -> (frame time, checked at, found)
        self._tasks: dict[str, asyncio.Task] = {}
        self._last_alert: dict[str, float] = {}
        self._supervisor: asyncio.Task | None = None
        self.events: dict[str, deque[dict[str, Any]]] = {}
        self._present: dict[str, dict[str, float]] = {}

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
                guard = (await self.a.store.get()).cameras.guard
                recording = self.a.recorder.recording
                wanted = {c["id"] for c in await self.a.cameras.items()
                          if c.get("enabled", True) and (c.get("alerts") or guard or c["id"] in recording)}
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
        streak = guard_streak = 0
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
                await self.note(camera_id, jpg, found)
                now = time.time()
                people = [f for f in found if f["label"] == "person"]
                guard_streak = guard_streak + 1 if people else 0
                await self._for_recording(camera_id, jpg, found, settings)
                if (settings.cameras.guard and guard_streak >= CONFIRM_FRAMES and camera_id not in self.intruder.talking
                        and now - self._last_warning.get(camera_id, 0) >= settings.cameras.guard_repeat_s):
                    self._last_warning[camera_id] = now
                    asyncio.create_task(self.warn_intruder(cam, jpg, people))
                wanted = set(cam.get("alert_labels") or ["person"]) if cam.get("alerts") else set()
                hits = [f for f in found if f["label"] in wanted]
                streak = streak + 1 if hits else 0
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

    async def _for_recording(self, camera_id: str, jpg: bytes, found: list[dict[str, Any]], settings: Any) -> None:
        """While a camera records: people, vehicles, animals and unusual motion keep its pieces."""
        rec = self.a.recorder
        if camera_id not in rec.recording:
            self._small.pop(camera_id, None)
            return
        seen = sorted({f["label"] for f in found if f["label"] in EVENT_LABELS})
        if seen:
            rec.mark(camera_id, seen, "object")
        if not settings.recording.motion:
            return
        try:
            small, changed = await asyncio.to_thread(_motion, self._small.get(camera_id), jpg)
        except Exception:  # noqa: BLE001
            return
        self._small[camera_id] = small
        # A part of the picture moving, twice in a row (not the whole picture: lights, night vision)
        moving = MOTION_PIXELS <= changed <= 0.6
        self._moving[camera_id] = self._moving.get(camera_id, 0) + 1 if moving else 0
        if self._moving[camera_id] >= 2:
            rec.mark(camera_id, ["motion"], "motion")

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
        await self.note(camera_id, f.frame, found)
        return found

    async def note(self, camera_id: str, jpg: bytes, found: list[dict[str, Any]]) -> None:
        """Remember when something appears (not every picture it stays in): the detection history."""
        now = time.time()
        present = self._present.setdefault(camera_id, {})
        new = sorted({f["label"] for f in found if now - present.get(f["label"], 0) > GONE_AFTER_S})
        for f in found:
            present[f["label"]] = now
        if not new:
            return
        shown = [f for f in found if f["label"] in new]
        try:
            thumb = await asyncio.to_thread(_thumb, jpg, shown)
        except Exception:  # noqa: BLE001
            thumb = b""
        self.events.setdefault(camera_id, deque(maxlen=KEEP_EVENTS)).appendleft({
            "id": uuid.uuid4().hex[:12], "camera_id": camera_id, "labels": new,
            "labels_es": [label_es(x) for x in new], "count": len(shown),
            "score": max(f["score"] for f in shown), "at": now, "jpg": thumb,
        })

    def history(self, camera_id: str) -> list[dict[str, Any]]:
        return [{k: v for k, v in e.items() if k != "jpg"} for e in self.events.get(camera_id, [])]

    def event_photo(self, camera_id: str, event_id: str) -> bytes | None:
        return next((e["jpg"] for e in self.events.get(camera_id, []) if e["id"] == event_id and e["jpg"]), None)

    # ---------------------------------------------------------------- alerting
    async def warn_intruder(self, cam: dict[str, Any], jpg: bytes, people: list[dict[str, Any]]) -> str:
        """Anti-intruder mode: every display tells the person, out loud and in English, to leave."""
        settings = await self.a.store.get()
        log.warning("anti-intruder: person on %s, warning out loud", cam["name"])
        if settings.cameras.guard_lights:
            asyncio.create_task(self.police_lights())
        text = await self.intruder.line(cam, jpg)
        await self.say(text)
        # The owner sees who it was, once per alert cooldown (not every warning)
        now = time.time()
        if now - self._last_alert.get(cam["id"], 0) >= settings.cameras.alert_cooldown_s:
            self._last_alert[cam["id"]] = now
            asyncio.create_task(self.alert(cam, jpg, people, guard=True))
        # Then listen through the camera: if they answer, the house answers back
        asyncio.create_task(self._talk(cam, text))
        return text

    async def say(self, text: str) -> None:
        """Out loud on every display, in English."""
        settings = await self.a.store.get()
        msg: dict[str, Any] = {"type": "say", "text": text, "tone": "error"}
        try:
            clip = await self.a.speech.synthesize(text, "en", settings)
            msg["audio_url"] = f"/api/assistant/clips/{clip.id}"
        except Exception as e:  # noqa: BLE001 - still shown on screen
            log.warning("anti-intruder voice failed: %s", e)
        with contextlib.suppress(Exception):
            await self.a.hub.to_all_displays(msg)

    async def _talk(self, cam: dict[str, Any], said: str) -> None:
        async def speak(reply: str, heard: str) -> None:
            self._last_warning[cam["id"]] = time.time()
            await self.say(reply)
            with contextlib.suppress(Exception):
                await self.a.telegram.notify_talk(cam["name"], heard, reply)

        try:
            await self.intruder.converse(cam, said, speak)
        except Exception as e:  # noqa: BLE001
            log.warning("talking to the intruder failed: %s", e)
        finally:
            self._last_warning[cam["id"]] = time.time()

    async def police_lights(self) -> bool:
        """Red and blue, changing, for about 40 s; then the lights go back to how they were."""
        lights = self.a.lights
        try:
            if not await lights.configured():
                return False
            now = time.monotonic()
            if now >= self._flash_until:  # not flashing yet: remember how they were
                st = await lights.state()
                before = st if isinstance(st, dict) else {}
                if before.get("power") is False:
                    self._restore = {"power": False}
                elif before.get("effect"):
                    self._restore = {"effect": before["effect"], "brightness": before.get("brightness")}
                elif before.get("color"):
                    self._restore = {"color": before["color"], "brightness": before.get("brightness")}
                else:
                    self._restore = {"power": False}
            # The strip's own red-and-blue effect (it runs on the strip itself, as fast as it goes);
            # quick colour changes sent one by one are more than the strip keeps up with.
            await lights.sequence([
                {"power": True, "effect": "fade_red_blue", "speed": 100, "brightness": 100, "seconds": FLASH_S},
                {**self._restore, "seconds": 0.1},
            ])
            self._flash_until = now + FLASH_S
            return True
        except Exception as e:  # noqa: BLE001 - the voice warning matters more
            log.warning("anti-intruder lights failed: %s", e)
            return False

    async def stop_police_lights(self) -> None:
        """The mode was turned off while flashing: stop now and put the lights back."""
        if time.monotonic() >= self._flash_until:
            return
        self._flash_until = 0.0
        with contextlib.suppress(Exception):
            await self.a.lights.stop_sequence()
            await self.a.lights.change(self._restore)

    async def alert(self, cam: dict[str, Any], jpg: bytes, hits: list[dict[str, Any]], guard: bool = False) -> dict[str, Any]:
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
            "guard": guard,
        }
        entry = {**alert, "jpg": photo}
        self.recent.appendleft(entry)
        log.info("camera alert on %s: %s", cam["name"], ", ".join(labels))
        with contextlib.suppress(Exception):
            await self.a.hub.to_all_displays({"type": "camera_alert", "alert": alert})
        # The photo goes at once; what the AI sees in it follows a few seconds later
        spanish_tg = settings.telegram.language == "es"
        describing = asyncio.create_task(self.intruder.describe(cam, jpg, alert["labels_es" if spanish_tg else "labels"], spanish_tg))
        sent: list[tuple[int, int]] = []
        with contextlib.suppress(Exception):
            sent = await self.a.telegram.send_alert(alert, photo) or []
        description = ""
        with contextlib.suppress(Exception):
            description = await describing
        if description:
            entry["description"] = alert["description"] = description
            with contextlib.suppress(Exception):
                await self.a.telegram.send_description(sent, description)
        return alert

    def photo(self, alert_id: str) -> bytes | None:
        return next((x["jpg"] for x in self.recent if x["id"] == alert_id), None)

    def list(self) -> list[dict[str, Any]]:
        return [{k: v for k, v in x.items() if k != "jpg"} for x in self.recent]


def _thumb(jpg: bytes, found: list[dict[str, Any]]) -> bytes:
    """A small picture with boxes, for the history."""
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(draw(jpg, found)))
    img.thumbnail((480, 480))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=78)
    return out.getvalue()


def _motion(before: Any, jpg: bytes) -> tuple[Any, float]:
    """A tiny grey copy of the picture, and the share of it that changed since the last one."""
    import io

    from PIL import Image, ImageChops

    small = Image.open(io.BytesIO(jpg)).convert("L").resize((64, 36))
    if before is None or before.size != small.size:
        return small, 0.0
    diff = ImageChops.difference(small, before).point(lambda v: 255 if v > 28 else 0)
    changed = sum(diff.histogram()[255:]) / (64 * 36)
    return small, changed
