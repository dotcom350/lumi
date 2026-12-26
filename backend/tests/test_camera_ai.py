"""Object detection, camera alerts, "what's on the camera?" and the Telegram bot."""

import io
import json

import httpx
import pytest
import respx
from PIL import Image

from app.services import telegram as tg

TOKEN = "123:ABC"
TG = f"https://api.telegram.org/bot{TOKEN}"
GEMINI = "https://generativelanguage.googleapis.com/v1beta"


@pytest.fixture(autouse=True)
def clean_settings(client):
    """These tests share the database with the others: leave cameras and Telegram as they were."""
    yield
    from app.context import ctx

    a = ctx().assistant
    client.portal.call(a.store.update, {"recording": {"enabled": False, "away": False, "always": False, "when_schedule": False, "keep": "events"}})
    client.portal.call(a.store.update, {"cameras": {"items": [], "alerts_muted_until": 0, "guard": False, "guard_message": ""},
                                        "telegram": {"enabled": False, "chats": [], "alerts": True, "device_id": "", "language": "es"}})
    client.portal.call(a.store.set_secret, tg.TOKEN_SECRET, None)
    a.camera_alerts.recent.clear()
    a.camera_alerts.latest.clear()
    a.camera_alerts._last_alert.clear()
    a.camera_alerts._last_warning.clear()


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (90, 120, 160)).save(out, "JPEG")
    return out.getvalue()


PERSON = [{"label": "person", "label_es": "persona", "score": 0.9, "box": [0.1, 0.1, 0.3, 0.6]},
          {"label": "dog", "label_es": "perro", "score": 0.7, "box": [0.5, 0.5, 0.2, 0.2]}]


def setup_camera(client, monkeypatch, found=PERSON):
    """A camera in the settings, with a fixed picture and a detector that finds `found`."""
    from app.context import ctx

    a = ctx().assistant
    cam = {"id": "cam1", "name": "Entrada", "room": "Entrada", "protocol": "onvif", "host": "10.9.9.9:8000", "model": "X",
           "streams": [{"label": "640x360", "uri": "rtsp://10.9.9.9/2", "width": 640, "height": 360, "token": "P1"}],
           "ptz": False, "audio": False, "enabled": True, "quality": "auto", "alerts": True, "alert_labels": ["person"]}
    client.portal.call(a.store.update, {"cameras": {"items": [cam]}})

    async def snapshot(camera_id):
        return jpeg()

    async def detect(jpg, min_score=0.5):
        return [f for f in found if f["score"] >= min_score]

    monkeypatch.setattr(a.cameras, "snapshot", snapshot)
    monkeypatch.setattr(type(a.detector), "available", property(lambda self: True))
    monkeypatch.setattr(a.detector, "detect", detect)
    return a, cam


def link_telegram(client, a, chats=({"id": 42, "name": "David"},)):
    client.portal.call(a.store.set_secret, tg.TOKEN_SECRET, TOKEN)
    client.portal.call(a.store.update, {"telegram": {"enabled": True, "chats": list(chats), "language": "es", "alerts": True}})


def test_boxes_are_drawn_on_alert_photos():
    from app.services.detector import draw, label_es

    out = draw(jpeg(), PERSON)
    assert out[:2] == b"\xff\xd8" and Image.open(io.BytesIO(out)).size == (64, 48)
    assert label_es("person") == "persona" and label_es("zebra") == "zebra"


@respx.mock
def test_an_alert_reaches_the_displays_and_telegram(client, admin, monkeypatch):
    a, cam = setup_camera(client, monkeypatch)
    link_telegram(client, a)
    sent = []
    respx.post(f"{TG}/sendPhoto").mock(side_effect=lambda r: (sent.append(r.content), httpx.Response(200, json={"ok": True, "result": {}}))[1])

    alert = client.portal.call(a.camera_alerts.alert, cam, jpeg(), PERSON[:1])
    assert alert["camera"] == "Entrada" and alert["labels"] == ["person"] and alert["labels_es"] == ["persona"]
    assert sent and b"Alerta \xc2\xb7 Entrada" in sent[0] and b"Detectado: persona" in sent[0]
    assert b"42" in sent[0] and b"look:cam1" in sent[0]

    listed = client.get("/api/camera-alerts", headers=admin).json()
    assert listed[0]["id"] == alert["id"] and "jpg" not in listed[0]
    photo = client.get(f"/api/camera-alerts/{alert['id']}.jpg", headers=admin)
    assert photo.status_code == 200 and photo.content[:2] == b"\xff\xd8"

    # Alerts off in Telegram: nothing is sent there
    client.portal.call(a.store.update, {"telegram": {"alerts": False}})
    client.portal.call(a.camera_alerts.alert, cam, jpeg(), PERSON[:1])
    assert len(sent) == 1


def test_live_boxes_for_the_displays(client, admin, monkeypatch):
    import time

    a, cam = setup_camera(client, monkeypatch)
    a.camera_alerts.latest["cam1"] = (1.0, time.monotonic(), PERSON)
    out = client.get("/api/cameras/cam1/detections", headers=admin).json()
    assert out["available"] and [o["label"] for o in out["objects"]] == ["person", "dog"]


@respx.mock
def test_ask_nova_what_is_on_the_camera(client, admin, device, monkeypatch):
    a, cam = setup_camera(client, monkeypatch)
    from app.services import gemini

    client.portal.call(a.store.set_secret, gemini.GEMINI_SECRET, "gkey")
    asked = []

    def answer(request):
        body = json.loads(request.content)
        asked.append(body)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Hay una persona en la puerta con un perro."}]}}]})

    respx.post(url__regex=rf"{GEMINI}/models/.*:generateContent").mock(side_effect=answer)
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "look", "camera": "entrada", "question": "¿hay alguien?"}, "es")
    assert out["ok"] and out["description"] == "Hay una persona en la puerta con un perro."
    assert {"what": "persona", "count": 1} in out["objects"] and out["camera"] == "Entrada"
    parts = asked[0]["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/jpeg" and "¿hay alguien?" in parts[1]["text"]

    # Without Gemini: what the detector saw
    client.portal.call(a.store.set_secret, gemini.GEMINI_SECRET, None)
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "look"}, "es")
    assert out["description"] == "En Entrada se ve: 1 persona, 1 perro."


@respx.mock
def test_the_bot_links_a_chat_with_a_code_and_answers_only_linked_chats(client, admin, monkeypatch):
    from app.context import ctx

    a = ctx().assistant
    messages = []

    def sent(request):
        messages.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    respx.post(f"{TG}/getMe").mock(return_value=httpx.Response(200, json={"ok": True, "result": {"username": "lumi_casa_bot", "first_name": "Lumi"}}))
    respx.post(f"{TG}/sendMessage").mock(side_effect=sent)
    respx.post(f"{TG}/sendChatAction").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))

    r = client.put("/api/admin/telegram/token", json={"value": TOKEN}, headers=admin).json()
    assert r["has_token"] and r["bot"]["username"] == "lumi_casa_bot" and r["enabled"]
    respx.post("https://api.telegram.org/bot9:bad/getMe").mock(return_value=httpx.Response(401, json={"ok": False, "description": "Unauthorized"}))
    bad = client.put("/api/admin/telegram/token", json={"value": "9:bad"}, headers=admin)
    assert bad.status_code == 400 and "Unauthorized" in bad.json()["detail"]

    stranger = {"message": {"chat": {"id": 7}, "from": {"first_name": "X"}, "text": "enciende las luces"}}
    client.portal.call(a.telegram._handle, stranger)
    assert messages[-1]["chat_id"] == 7 and "privado" in messages[-1]["text"]

    code = client.post("/api/admin/telegram/link", headers=admin).json()["code"]
    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {"first_name": "David", "last_name": "R"}, "text": f"/start {code}"}})
    assert "vinculado" in messages[-2]["text"] and messages[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "sec"
    status = client.get("/api/admin/telegram", headers=admin).json()
    assert status["chats"] == [{"id": 42, "name": "David R"}]
    # The code works once
    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 8}, "from": {}, "text": code}})
    assert "caducó" in messages[-1]["text"]

    # Anything else from a linked chat goes to Nova
    async def handle_text(device_id, text, language=None, speak=True, follow_up=False, prefer=None, via=None):
        assert speak is False and text == "enciende las luces" and prefer == "chatgpt"
        return {"reply": "Listo, luces encendidas.", "actions": []}

    monkeypatch.setattr(a, "handle_text", handle_text)
    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {}, "text": "enciende las luces"}})
    assert messages[-1] == {"chat_id": 42, "text": "Listo, luces encendidas.", "disable_web_page_preview": True}

    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {}, "text": "/ayuda"}})
    assert "/camaras" in messages[-1]["text"]

    assert client.delete("/api/admin/telegram/chats/42", headers=admin).json()["chats"] == []


@respx.mock
def test_bot_buttons_mute_alerts_and_toggle_a_camera(client, admin, monkeypatch):
    a, cam = setup_camera(client, monkeypatch)
    link_telegram(client, a)
    edits = []
    respx.post(f"{TG}/editMessageText").mock(side_effect=lambda r: (edits.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {}}))[1])
    respx.post(f"{TG}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))

    def press(data):
        client.portal.call(a.telegram._handle, {"callback_query": {"id": "q", "data": data, "message": {"chat": {"id": 42}, "message_id": 5}}})

    press("mute:1")
    s = client.portal.call(a.store.get)
    assert s.cameras.alerts_muted_until > 0 and "Silenciadas hasta" in edits[-1]["text"]
    press("mute:0")
    assert client.portal.call(a.store.get).cameras.alerts_muted_until == 0
    press("a:cam:cam1")
    assert client.portal.call(a.store.get).cameras.items[0]["alerts"] is False
    assert "Entrada: alertas desactivadas" in json.dumps(edits[-1]["reply_markup"], ensure_ascii=False)


def test_the_detection_history_keeps_what_appeared(client, admin, monkeypatch):
    a, cam = setup_camera(client, monkeypatch)
    al = a.camera_alerts
    client.portal.call(al.note, "cam1", jpeg(), PERSON[:1])
    client.portal.call(al.note, "cam1", jpeg(), PERSON[:1])  # still there: no new event
    client.portal.call(al.note, "cam1", jpeg(), PERSON)  # the dog arrives
    events = client.get("/api/cameras/cam1/events", headers=admin).json()
    assert [e["labels"] for e in events] == [["dog"], ["person"]] and events[0]["labels_es"] == ["perro"]
    photo = client.get(f"/api/cameras/cam1/events/{events[0]['id']}.jpg", headers=admin)
    assert photo.status_code == 200 and photo.content[:2] == b"\xff\xd8"
    al.events.clear()
    al._present.clear()


@respx.mock
def test_bot_timers_skills_and_prompts(client, admin, device, monkeypatch):
    from app.context import ctx

    a = ctx().assistant
    link_telegram(client, a)
    client.portal.call(a.store.update, {"telegram": {"device_id": device["id"]}})
    messages, edits = [], []
    respx.post(f"{TG}/sendMessage").mock(side_effect=lambda r: (messages.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {"message_id": 9}}))[1])
    respx.post(f"{TG}/editMessageText").mock(side_effect=lambda r: (edits.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {}}))[1])
    respx.post(f"{TG}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    respx.post(f"{TG}/sendChatAction").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))

    def press(data):
        client.portal.call(a.telegram._handle, {"callback_query": {"id": "q", "data": data, "message": {"chat": {"id": 42}, "message_id": 5}}})

    # A 10 minute timer from a button, listed, then canceled
    press("ts:600")
    assert "Temporizador" in edits[-1]["text"] and "quedan" in edits[-1]["text"]
    cancel = next(b["callback_data"] for row in edits[-1]["reply_markup"]["inline_keyboard"] for b in row if b["callback_data"].startswith("tc:"))
    press(cancel)
    assert "No hay alarmas" in edits[-1]["text"] and "Cancelado" in edits[-1]["text"]

    # «New alarm»: the next message is said to Nova as a full sentence, with GPT preferred
    said = []

    async def handle_text(device_id, text, language=None, speak=True, follow_up=False, prefer=None, via=None):
        said.append((text, prefer, speak))
        return {"reply": "Alarma puesta para las 7:30.", "actions": []}

    monkeypatch.setattr(a, "handle_text", handle_text)
    press("ask:alarm")
    assert "¿A qué hora" in messages[-1]["text"]
    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {}, "text": "mañana a las 7:30"}})
    assert said[-1] == ("Pon una alarma mañana a las 7:30", "chatgpt", False)
    assert any(m["text"] == "Alarma puesta para las 7:30." for m in messages)

    # The AI choice: Nova's own model
    client.portal.call(a.store.update, {"telegram": {"ai": "nova"}})
    client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {}, "text": "hola"}})
    assert said[-1] == ("hola", None, False)

    # The menu has everything
    buttons = []
    for section in ("menu", "sec", "home", "asst"):  # everything is one section away
        press(section)
        buttons += [b["callback_data"] for row in edits[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert {"cams", "recs", "lights", "music", "timers", "skills", "weather", "alerts", "night"} <= set(buttons)
    press("skills")
    assert "skills" in edits[-1]["text"].lower()


def test_a_preferred_brain_goes_first(client, device, monkeypatch):
    from app.context import ctx
    from app.services.assistant import Brain

    a = ctx().assistant
    tried = []

    async def cloud(name, v):
        return Brain("chatgpt", "gpt-x", key="k") if name == "chatgpt" else None

    async def converse(device_id, text, language, actions, brain, follow_up):
        tried.append(brain.provider)
        return "ok"

    monkeypatch.setattr(a, "_cloud_brain", cloud)
    monkeypatch.setattr(a, "_converse", converse)
    out = client.portal.call(lambda: a.handle_text(device["id"], "hola", language="es", speak=False, prefer="chatgpt"))
    assert tried[0] == "chatgpt" and out["reply"] == "ok"


def test_music_commands_go_to_the_display_that_is_playing(client, admin, device, monkeypatch):
    from app.context import ctx

    a = ctx().assistant
    other = client.post("/api/admin/devices", json={"name": "Cocina", "room": "Cocina"}, headers=admin).json()["device"]["id"]
    playing = {other: {"provider": "spotify", "title": "Vivir Mi Vida", "artist": "Marc Anthony", "status": "playing"}}
    controlled = []

    async def control(target, action, value=None):
        controlled.append((target, action))
        return {"ok": True}

    class Dev:
        def __init__(self, id, name, online=True):
            self.id, self.name, self.room, self.online = id, name, name, online

    async def list_devices():
        return [Dev(device["id"], "Sala"), Dev(other, "Cocina")]

    monkeypatch.setattr(a.media, "now_playing", lambda d: playing.get(d))
    monkeypatch.setattr(a.media, "control", control)
    monkeypatch.setattr(a.hub, "list_devices", list_devices)

    out = client.portal.call(a.run_tool, device["id"], "media_control", {"action": "pause"}, "es")
    assert out["ok"] and controlled[-1] == (other, "pause")
    out = client.portal.call(a.run_tool, device["id"], "now_playing", {}, "es")
    assert out["now_playing"]["title"] == "Vivir Mi Vida" and out["display"] == "Cocina"
    note = client.portal.call(a._displays_note, device["id"])
    assert "«Sala»" in note and "«Cocina»" in note and "Vivir Mi Vida" in note and "connected" in note
    # Named: that one, even if it plays nothing
    monkeypatch.setattr(a.hub, "resolve_target", lambda room, default: _same(device["id"]))
    client.portal.call(a.run_tool, device["id"], "media_control", {"action": "pause", "room": "Sala"}, "es")
    assert controlled[-1] == (device["id"], "pause")
    client.delete(f"/api/admin/devices/{other}", headers=admin)


async def _same(x):
    return x


@respx.mock
def test_anti_intruder_mode_warns_a_person_out_loud_in_english(client, admin, device, monkeypatch):
    import asyncio
    import time as _time

    from app.services import camera_alerts as ca

    a, cam = setup_camera(client, monkeypatch)
    link_telegram(client, a)
    sent = []
    respx.post(f"{TG}/sendPhoto").mock(side_effect=lambda r: (sent.append(r.content), httpx.Response(200, json={"ok": True, "result": {}}))[1])
    said, spoken = [], []

    async def to_all(msg):
        if msg.get("type") == "say":
            said.append(msg)

    flashed = []

    async def configured():
        return True

    async def state(lang="en"):
        return {"power": True, "color": "warm_white", "brightness": 40}

    async def sequence(steps, repeat=0, lang="en"):
        flashed.append(steps)

    monkeypatch.setattr(a.lights, "configured", configured)
    monkeypatch.setattr(a.lights, "state", state)
    monkeypatch.setattr(a.lights, "sequence", sequence)
    a.camera_alerts._flash_until = 0.0

    class Clip:
        id = "clip1"

    async def synthesize(text, language, settings, **kw):
        spoken.append((text, language))
        return Clip()

    monkeypatch.setattr(a.hub, "to_all_displays", to_all)
    monkeypatch.setattr(a.speech, "synthesize", synthesize)
    # Alerts off for this camera: the guard watches it anyway
    client.portal.call(a.store.update, {"cameras": {"items": [{**cam, "alerts": False}]}})

    class Feed:
        viewers, frame, last_viewer = 0, jpeg(), 0.0
        frame_at = 0.0

        def start(self):
            pass

        def running(self):
            return True

    feed = Feed()

    async def get_feed(camera_id, quality):
        return feed

    monkeypatch.setattr(a.cameras, "feed", get_feed)
    monkeypatch.setattr(ca, "CHECK_EVERY_S", 0.01)

    async def watch_for(seconds):
        task = asyncio.create_task(a.camera_alerts._watch("cam1"))
        end = _time.monotonic() + seconds
        while _time.monotonic() < end:
            feed.frame_at = _time.monotonic()
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.05)

    # Off: nothing is said
    client.portal.call(watch_for, 0.3)
    assert not said

    # On, from Nova
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "guard_on"}, "es")
    assert out["anti_intruder_mode"] == "on" and out["cameras_watched"] == ["Entrada"]
    client.portal.call(watch_for, 0.4)
    assert said and said[0]["type"] == "say" and said[0]["audio_url"] == "/api/assistant/clips/clip1"
    from app.services.intruder import LINES

    assert said[0]["text"] in LINES and spoken[0][1] == "en"
    # Police lights: red and blue, then back to how they were
    async def flashed_once():
        for _ in range(40):
            if flashed:
                return
            await asyncio.sleep(0.05)

    client.portal.call(flashed_once)
    steps = flashed[0]
    assert steps[0]["effect"] == "fade_red_blue" and steps[0]["speed"] == 100 and steps[0]["seconds"] == 40
    assert steps[-1]["color"] == "warm_white" and steps[-1]["brightness"] == 40
    assert len(said) == 1  # warned again only after guard_repeat_s
    async def settle():
        for _ in range(100):
            if sent:
                return
            await asyncio.sleep(0.05)

    client.portal.call(settle)
    assert sent and b"Intruso" in sent[0] and b"ordenaron salir" in sent[0]

    # A custom warning
    client.portal.call(a.store.update, {"cameras": {"guard_message": "Leave now, I can see you."}})
    a.camera_alerts._last_warning.clear()
    client.portal.call(watch_for, 0.3)
    assert said[-1]["text"] == "Leave now, I can see you."

    # Telegram button turns it off; Nova too
    respx.post(f"{TG}/editMessageText").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    respx.post(f"{TG}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    client.portal.call(a.telegram._handle, {"callback_query": {"id": "q", "data": "guard", "message": {"chat": {"id": 42}, "message_id": 5}}})
    assert client.portal.call(a.store.get).cameras.guard is False
    client.portal.call(a.run_tool, device["id"], "cameras", {"action": "guard_on"}, "es")
    client.portal.call(a.run_tool, device["id"], "cameras", {"action": "guard_off"}, "es")
    assert client.portal.call(a.store.get).cameras.guard is False



# --------------------------------------------------------------------------- recordings
def _piece(live, start, size=60_000):
    import time as _t

    live.mkdir(parents=True, exist_ok=True)
    p = live / (_t.strftime("%Y%m%d-%H%M%S", _t.gmtime(start)) + ".mp4")
    p.write_bytes(b"\0" * size)
    return p


def test_the_schedule_window_crosses_midnight():
    import datetime as _dt

    from app.services.recorder import in_window

    mon_23 = _dt.datetime(2026, 12, 21, 23, 0)  # a Monday
    tue_03 = _dt.datetime(2026, 12, 22, 3, 0)
    tue_12 = _dt.datetime(2026, 12, 22, 12, 0)
    assert in_window(mon_23, "22:00", "06:00", [])
    assert in_window(tue_03, "22:00", "06:00", [])
    assert not in_window(tue_12, "22:00", "06:00", [])
    assert in_window(tue_03, "22:00", "06:00", [0])  # belongs to Monday night
    assert not in_window(tue_03, "22:00", "06:00", [1])
    assert in_window(tue_12, "09:00", "17:00", [1]) and not in_window(tue_12, "09:00", "17:00", [2])


def test_only_pieces_around_something_are_kept(client, tmp_path):
    import time as _t

    from app.context import ctx
    from app.services.recorder import SEGMENT_S, Recorder

    a = ctx().assistant
    rec = Recorder(a, tmp_path)
    live = tmp_path / "cam1" / ".live"
    t0 = int(_t.time()) - 30 * 3600
    t0 -= t0 % SEGMENT_S
    for i in range(5):
        _piece(live, t0 + i * SEGMENT_S)
    rec.events["cam1"] = [{"t": t0 + 650, "kind": "object", "labels": ["person"]}]

    kept = client.portal.call(rec.settle, "cam1")
    # 0: nothing near (deleted) · 1: the minutes before · 2: the person · 3: the minutes after · 4: still being written
    assert sorted(kept) == [f"cam1_{t0 + i * SEGMENT_S}" for i in (1, 2, 3)]
    assert [p.name for p in live.iterdir()] == [_t.strftime("%Y%m%d-%H%M%S", _t.gmtime(t0 + 4 * SEGMENT_S)) + ".mp4"]
    items = rec.list()
    assert [m["start"] for m in items] == [t0 + 3 * SEGMENT_S, t0 + 2 * SEGMENT_S, t0 + SEGMENT_S]
    middle = rec.get(f"cam1_{t0 + 2 * SEGMENT_S}")
    assert middle["labels"] == ["person"] and middle["events"][0]["t"] == t0 + 650 and not middle["context"]
    assert rec.get(f"cam1_{t0 + SEGMENT_S}")["context"] is True
    assert rec.video(middle["id"]).stat().st_size == 60_000

    # Recording stopped: the last piece is decided too (two pieces after the person: deleted)
    client.portal.call(rec.settle, "cam1", True)
    assert len(rec.list()) == 3 and not list(live.iterdir())

    # Delete, and nothing outside the recordings can be named
    assert rec.delete(middle["id"]) and rec.get(middle["id"]) is None
    assert rec.delete("../../etc_123456789") is False and rec.video("x/../y_1234567890") is None

    # Old ones go after the days chosen; the oldest first over the space limit
    assert rec.cleanup(days=365, max_gb=1) == 0
    assert rec.cleanup(days=365, max_gb=60_000 * 1.5 / 1024**3) == 1
    assert len(rec.list()) == 1
    assert rec.cleanup(days=1, max_gb=100) == 1 and rec.list() == []


def test_keep_everything_and_broken_pieces(client, tmp_path):
    import time as _t

    from app.context import ctx
    from app.services.recorder import SEGMENT_S, Recorder

    a = ctx().assistant
    client.portal.call(a.store.update, {"recording": {"keep": "all"}})
    rec = Recorder(a, tmp_path)
    live = tmp_path / "cam1" / ".live"
    t0 = int(_t.time()) - 3 * 3600
    _piece(live, t0)
    _piece(live, t0 + SEGMENT_S, size=1000)  # the camera dropped: too small to be anything
    _piece(live, t0 + 2 * SEGMENT_S)
    client.portal.call(rec.settle, "cam1", True)
    assert [m["start"] for m in rec.list()] == [t0 + 2 * SEGMENT_S, t0]


def test_when_it_records_and_what_it_notes(client, monkeypatch, tmp_path):
    from app.context import ctx
    from app.services.recorder import Recorder

    a = ctx().assistant
    rec = Recorder(a, tmp_path)
    s = lambda: client.portal.call(a.store.get)  # noqa: E731
    assert client.portal.call(rec.why, s()) == ""
    client.portal.call(a.store.update, {"recording": {"enabled": True}})
    assert client.portal.call(rec.why, s()) == ""  # nothing asks for it yet
    client.portal.call(a.store.update, {"cameras": {"guard": True}})
    assert client.portal.call(rec.why, s()) == "guard"
    client.portal.call(a.store.update, {"cameras": {"guard": False}, "recording": {"away": True}})
    assert client.portal.call(rec.why, s()) == "away"
    client.portal.call(a.store.update, {"recording": {"away": False, "when_schedule": True, "schedule_from": "00:00", "schedule_to": "00:00"}})
    assert client.portal.call(rec.why, s()) == "schedule"
    client.portal.call(a.store.update, {"recording": {"when_schedule": False, "always": True}})
    assert client.portal.call(rec.why, s()) == "always"

    assert rec.mark("cam1", ["person"]) is False  # not recording: nothing to keep
    monkeypatch.setattr(Recorder, "recording", property(lambda self: {"cam1"}))
    assert rec.mark("cam1", ["person"], at=1000.0) is True
    assert rec.mark("cam1", ["person"], at=1003.0) is False  # the same thing again so soon
    assert rec.mark("cam1", ["motion"], "motion", at=1004.0) is True
    assert [e["labels"] for e in rec.events["cam1"]] == [["person"], ["motion"]]


def test_motion_is_part_of_the_picture_changing():
    from app.services.camera_alerts import _motion

    def pic(box=None, fill=(90, 120, 160)):
        img = Image.new("RGB", (320, 180), fill)
        if box:
            img.paste((250, 250, 250), box)
        out = io.BytesIO()
        img.save(out, "JPEG")
        return out.getvalue()

    small, changed = _motion(None, pic())
    assert changed == 0.0
    _, changed = _motion(small, pic((100, 40, 180, 140)))
    assert 0.06 < changed < 0.6  # someone walking in
    _, changed = _motion(small, pic(fill=(250, 250, 250)))
    assert changed > 0.6  # the whole picture: a light, not motion


def test_recordings_api_plays_downloads_and_deletes(client, admin):
    import time as _t

    from app.context import ctx
    from app.services.recorder import SEGMENT_S

    rec = ctx().assistant.recorder
    live = rec.root / "cam9" / ".live"
    t0 = int(_t.time()) - 5 * 3600
    _piece(live, t0, size=200_000)
    rec.events["cam9"] = [{"t": t0 + 30, "kind": "object", "labels": ["person"]}]
    client.portal.call(rec.settle, "cam9", True)
    rid = f"cam9_{t0}"

    r = client.get("/api/admin/recordings", headers=admin).json()
    assert r["items"][0]["id"] == rid and r["items"][0]["labels"] == ["person"] and "used_bytes" in r["status"]
    assert client.get("/api/admin/recordings").status_code == 401

    part = client.get(f"/api/admin/recordings/{rid}.mp4", headers={**admin, "Range": "bytes=100-199"})
    assert part.status_code == 206 and part.headers["content-range"] == "bytes 100-199/200000" and len(part.content) == 100
    whole = client.get(f"/api/admin/recordings/{rid}.mp4?download=1", headers=admin)
    assert whole.status_code == 200 and len(whole.content) == 200_000 and "attachment" in whole.headers["content-disposition"]
    assert client.get(f"/api/admin/recordings/{rid}.mp4", headers={**admin, "Range": "bytes=999999-"}).status_code == 416

    assert client.delete(f"/api/admin/recordings/{rid}", headers=admin).json() == {"ok": True}
    assert client.get(f"/api/admin/recordings/{rid}.mp4", headers=admin).status_code == 404
    assert SEGMENT_S == 300


@respx.mock
def test_bot_sections_away_and_recordings(client, admin, device, monkeypatch, tmp_path):
    import time as _t

    from app.context import ctx
    from app.services.recorder import Recorder

    a = ctx().assistant
    link_telegram(client, a)
    messages, edits, photos, videos = [], [], [], []
    respx.post(f"{TG}/sendMessage").mock(side_effect=lambda r: (messages.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {"message_id": 9}}))[1])
    respx.post(f"{TG}/editMessageText").mock(side_effect=lambda r: (edits.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {}}))[1])
    respx.post(f"{TG}/sendPhoto").mock(side_effect=lambda r: (photos.append(r.content), httpx.Response(200, json={"ok": True, "result": {"message_id": 10}}))[1])
    respx.post(f"{TG}/sendVideo").mock(side_effect=lambda r: (videos.append(r.content), httpx.Response(200, json={"ok": True, "result": {}}))[1])
    respx.post(f"{TG}/answerCallbackQuery").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    respx.post(f"{TG}/sendChatAction").mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))

    def press(data):
        client.portal.call(a.telegram._handle, {"callback_query": {"id": "q", "data": data, "message": {"chat": {"id": 42}, "message_id": 5}}})

    def say(text):
        client.portal.call(a.telegram._handle, {"message": {"chat": {"id": 42}, "from": {}, "text": text}})

    say("/menu")
    keys = [b["callback_data"] for row in messages[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert keys[:4] == ["sec", "home", "asst", "ask:nova"] and "away:1" in keys
    press("sec")
    sec = [b["callback_data"] for row in edits[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert {"cams", "recs", "alerts", "guard:sec", "rect:sec", "away:t"} <= set(sec)
    press("home")
    assert "lights" in json.dumps(edits[-1]["reply_markup"])
    press("asst")
    assert "timers" in json.dumps(edits[-1]["reply_markup"])

    # "I've left home" and back
    say("/salgo")
    assert client.portal.call(a.store.get).recording.away is True and "nadie en casa" in messages[-1]["text"]
    say("/llegue")
    assert client.portal.call(a.store.get).recording.away is False
    press("rect:sec")
    assert client.portal.call(a.store.get).recording.enabled is True

    # Recordings: list, open one, a clip, delete
    rec = Recorder(a, tmp_path)
    monkeypatch.setattr(a, "recorder", rec)
    t0 = int(_t.time()) - 2 * 3600
    _piece(tmp_path / "cam1" / ".live", t0)
    rec.events["cam1"] = [{"t": t0 + 20, "kind": "object", "labels": ["person"]}]
    client.portal.call(rec.settle, "cam1", True)
    rid = f"cam1_{t0}"
    press("recs")
    listed = json.dumps(edits[-1]["reply_markup"], ensure_ascii=False)
    assert f"rv:{rid}" in listed and "persona" in listed and "Guardadas: 1" in edits[-1]["text"]
    press(f"rv:{rid}")
    shown = (photos[-1] if photos else b"") + json.dumps(messages[-1]).encode()
    assert f"rc:{rid}".encode() in shown and f"rd:{rid}".encode() in shown

    async def clip(rec_id, at=None, seconds=40):
        return b"MP4"

    monkeypatch.setattr(rec, "clip", clip)
    press(f"rc:{rid}")
    assert videos and b"MP4" in videos[-1]
    press(f"rd:{rid}")
    assert f"rdy:{rid}" in json.dumps(messages[-1]["reply_markup"])
    press(f"rdy:{rid}")
    assert rec.list() == []


@respx.mock
def test_alerts_come_with_what_the_ai_sees(client, admin, monkeypatch):
    a, cam = setup_camera(client, monkeypatch)
    link_telegram(client, a)
    sent, texts = [], []
    respx.post(f"{TG}/sendPhoto").mock(side_effect=lambda r: (sent.append(r.content), httpx.Response(200, json={"ok": True, "result": {"message_id": 77}}))[1])
    respx.post(f"{TG}/sendMessage").mock(side_effect=lambda r: (texts.append(json.loads(r.content)), httpx.Response(200, json={"ok": True, "result": {}}))[1])

    async def describe(c, jpg, labels, spanish):
        assert spanish and labels == ["persona"]
        return "Un hombre con sudadera gris y gorra negra camina hacia la puerta con una mochila."

    monkeypatch.setattr(a.camera_alerts.intruder, "describe", describe)
    alert = client.portal.call(a.camera_alerts.alert, cam, jpeg(), PERSON[:1])
    assert alert["description"].startswith("Un hombre")
    assert texts[-1]["reply_parameters"]["message_id"] == 77 and "sudadera gris" in texts[-1]["text"]
    assert texts[-1]["text"].startswith("Lo que se ve:")


def test_talking_back_to_an_intruder(client, monkeypatch):
    from app.context import ctx
    from app.services import intruder as intr

    a = ctx().assistant
    talk = a.camera_alerts.intruder
    assert intr.is_echo("I can see you get out of here", "Hey! I can see you. Get out of here right now.")
    assert not intr.is_echo("I live here, this is my house", "I can see you. Get out of here right now.")
    quiet = b"\0" * 44 + b"\0\0" * 16000
    import array as _arr

    voice = b"\0" * 44 + _arr.array("h", [6000, -6000] * 8000).tobytes()
    assert not intr.loud_enough(quiet) and intr.loud_enough(voice)

    heard = iter(["I live here, this is my house", ""])
    spoken = []

    async def listen(cam, seconds=8):
        return voice

    async def transcribe_for(audio, name, ctype, settings):
        return {"text": next(heard)}

    async def answer(history):
        assert history[-1] == {"role": "user", "content": "I live here, this is my house"}
        return "The owner has been notified and can confirm that. Until then, leave now."

    async def speak(reply, said):
        spoken.append((said, reply))

    monkeypatch.setattr(intr, "speech_seconds", lambda text: 0.0)
    monkeypatch.setattr(talk, "listen", listen)
    monkeypatch.setattr(a.speech, "transcribe_for", transcribe_for)
    monkeypatch.setattr(talk, "answer", answer)
    cam = {"id": "camX", "name": "Sala", "audio": True}
    out = client.portal.call(talk.converse, cam, "I can see you. Leave now.", speak)
    assert out == spoken == [("I live here, this is my house", "The owner has been notified and can confirm that. Until then, leave now.")]
    assert "camX" not in talk.talking
    # A camera without a microphone: no listening
    assert client.portal.call(talk.converse, {"id": "c2", "name": "x", "audio": False}, "hi", speak) == []


def test_nova_away_and_recordings(client, device):
    from app.context import ctx

    a = ctx().assistant
    client.portal.call(a.store.update, {"cameras": {"guard": True}})
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "away_on"}, "es")
    assert out["away"] is True and client.portal.call(a.store.get).recording.away is True
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "away_off"}, "es")
    s = client.portal.call(a.store.get)
    assert out["away"] is False and not s.recording.away and not s.cameras.guard  # home: anti-intruder off too
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "record_on"}, "es")
    assert out["recording_enabled"] is True and out["days_kept"] == 7
    out = client.portal.call(a.run_tool, device["id"], "cameras", {"action": "recordings"}, "es")
    assert "recordings_last_3_days" in out
