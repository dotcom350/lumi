"""Local time (the house's zone, not the server's), skill time variables, alarms and the timer screen."""

import asyncio
import datetime as dt
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import aiosqlite

from app.services import localtime
from app.services.assistant import TOOLS

MIAMI = ZoneInfo("America/New_York")


class _G:
    timezone = ""
    weather_latitude, weather_longitude, temperature_unit, language = 25.7, -80.2, "fahrenheit", "en"
    clock_format = "12h"


class _S:
    general = _G()


class Store:
    async def get(self):
        return _S()


class Weather:
    calls = 0

    async def current(self, *a):
        Weather.calls += 1
        return {"timezone": "America/New_York"}


class Hub:
    def __init__(self):
        self.sent = []

    async def to_displays(self, device_id, msg):
        self.sent.append(msg)


class Timers:
    def __init__(self):
        self.items = []

    async def create(self, device_id, seconds, label="", kind="timer"):
        import time
        t = {"id": f"t{len(self.items)}", "device_id": device_id, "label": label, "duration_s": seconds,
             "ends_at": time.time() + seconds, "created_at": time.time(), "kind": kind}
        self.items.append(t)
        return t

    async def list(self, device_id=None):
        return list(self.items)


def _assistant():
    from app.services.assistant import Assistant

    a = Assistant.__new__(Assistant)
    a.store, a.weather, a.hub, a.timers = Store(), Weather(), Hub(), Timers()
    return a


def test_zone_comes_from_the_weather_location_when_not_set():
    tz = asyncio.run(localtime.zone(_S(), Weather()))
    assert str(tz) == "America/New_York"
    assert str(localtime.cached_zone(_S())) == "America/New_York"


def test_greeting_by_hour():
    at = lambda h: dt.datetime(2026, 12, 23, h, 0, tzinfo=MIAMI)  # noqa: E731
    assert localtime.greeting(at(7)) == "Buenos días"
    assert localtime.greeting(at(15)) == "Buenas tardes"
    assert localtime.greeting(at(21)) == "Buenas noches"
    assert localtime.greeting(at(2)) == "Buenas noches"
    assert localtime.greeting(at(7), "en") == "Good morning"
    assert localtime.greeting(at(20), "en") == "Good evening"


def test_skill_variables():
    t = dt.datetime(2026, 12, 23, 8, 5, tzinfo=MIAMI)
    v = localtime.variables(t, "es", "12h")
    assert v["Saludo"] == "Buenos días"
    assert "23 de diciembre de 2026" in v["Fecha"]
    assert v["Fecha"].startswith("miércoles")
    assert v["Hora"].startswith("8:05")
    assert localtime.variables(t, "es", "24h")["Hora"] == "08:05"


def test_time_tool_answers_in_the_house_zone():
    out = asyncio.run(_assistant()._t_time("d1", language="es"))
    assert out["timezone"] == "America/New_York"
    expected = dt.datetime.now(MIAMI)
    assert out["iso"].startswith(expected.strftime("%Y-%m-%dT"))
    assert out["iso"].endswith(expected.strftime("%z")[:3] + ":" + expected.strftime("%z")[3:])


def test_alarm_tools_exist():
    names = {t["function"]["name"] for t in TOOLS}
    assert {"set_alarm", "list_timers", "stop_alarm", "set_timer", "cancel_timer"} <= names


def test_set_alarm_rings_at_the_next_local_time_and_shows_on_screen():
    a = _assistant()
    now = dt.datetime.now(MIAMI)
    target = (now + dt.timedelta(hours=2)).strftime("%H:%M")
    out = asyncio.run(a._t_set_alarm("d1", time=target, label="Pastilla", language="es"))
    assert "error" not in out, out
    alarm = a.timers.items[0]
    assert alarm["kind"] == "alarm" and alarm["label"] == "Pastilla"
    assert 1.9 * 3600 < alarm["duration_s"] <= 2 * 3600
    assert a.hub.sent[-1]["type"] == "timers" and a.hub.sent[-1]["added"] == alarm["id"]

    # A time already past today means tomorrow.
    past = (now - dt.timedelta(hours=1)).strftime("%H:%M")
    asyncio.run(a._t_set_alarm("d1", time=past))
    assert 22 * 3600 < a.timers.items[1]["duration_s"] <= 23 * 3600

    assert "error" in asyncio.run(a._t_set_alarm("d1", time="25:00"))
    assert "error" in asyncio.run(a._t_set_alarm("d1", time="7:00", date="2020-01-01"))


def test_list_and_stop_alarm():
    a = _assistant()
    asyncio.run(a._t_set_timer("d1", 300, "pasta"))
    asyncio.run(a._t_set_alarm("d1", time=(dt.datetime.now(MIAMI) + dt.timedelta(hours=3)).strftime("%H:%M")))
    items = asyncio.run(a._t_list_timers("d1", language="es"))["items"]
    assert items[0]["kind"] == "timer" and items[0]["minutes_left"] in (4, 5)
    assert items[1]["kind"] == "alarm" and "rings_at" in items[1]
    asyncio.run(a._t_stop_alarm("d1"))
    assert a.hub.sent[-1] == {"type": "alarm_stop"}


def test_old_timers_table_gets_the_kind_column():
    from app.db import Database

    path = Path(tempfile.mkdtemp()) / "old.db"

    async def go():
        async with aiosqlite.connect(path) as c:
            await c.execute("CREATE TABLE timers (id TEXT PRIMARY KEY, device_id TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', "
                            "duration_s REAL NOT NULL, ends_at REAL NOT NULL, created_at REAL NOT NULL)")
            await c.commit()
        db = Database(str(path))
        await db.connect()
        cols = {r[1] for r in await db.conn.execute_fetchall("PRAGMA table_info(timers)")}
        await db.close()
        return cols

    assert "kind" in asyncio.run(go())


def test_display_can_snooze_and_tool_lists_it(client, device):
    h = {"Authorization": f"Bearer {device['token']}"}
    r = client.post("/api/timers/snooze", json={"minutes": 5, "label": "Despertar"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "alarm"
    listed = client.get("/api/timers", headers=h).json()
    assert any(t["kind"] == "alarm" and t["label"] == "Despertar" for t in listed)
    client.delete(f"/api/timers/{r.json()['id']}", headers=h)


def test_show_timers_full_screen():
    a = _assistant()

    async def sent(device_id, msg):
        a.hub.sent.append(msg)
        return 1
    a.hub.to_displays = sent
    assert asyncio.run(a._t_show_timers("d1", full_screen=True)) == {"full_screen": True}
    assert a.hub.sent[-1] == {"type": "timer_screen", "full": True}
    assert "then_ask" in asyncio.run(a._t_set_timer("d1", 60))
