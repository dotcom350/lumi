"""Wake by any name, confirmation of built-in wake words, and the multi-day forecast."""

import asyncio

import httpx
import respx

from app.services import wake_check as wc
from app.services.assistant import TOOLS

VOICE = "http://voice.test"


def test_name_is_found_at_the_start():
    assert wc.match("Lumi", "Lumi.") == (True, "")
    assert wc.match("Lumi", "Lumi, pon música de salsa.") == (True, "pon música de salsa")
    assert wc.match("Lumi", "Oye Lumi, ¿qué hora es?") == (True, "qué hora es")
    assert wc.match("Lumi", "Lumie") == (True, "")  # recogniser spelling
    assert wc.match("Nova", "Hey, nova apaga la luz")[0] is True
    assert wc.match("Oye casa", "oye casa sube el volumen") == (True, "sube el volumen")
    assert wc.match("María José", "Mariajosé pon la radio")[0] is True  # two words merged


def test_other_speech_is_not_the_name():
    assert wc.match("Lumi", "")[0] is False
    assert wc.match("Lumi", "Gracias.")[0] is False  # what Whisper hears in a keyboard click
    assert wc.match("Lumi", "La luz del salón")[0] is False
    assert wc.match("Lumi", "Ayer hablé con Lumi")[0] is False  # mentioned, not called
    assert wc.match("Alexa", "a la casa")[0] is False


def test_wake_check_endpoint(client, admin, device):
    auth = {"Authorization": f"Bearer {device['token']}"}
    client.patch("/api/admin/settings", json={"voice": {"wake_name": "Lumi"}}, headers=admin)
    try:
        with respx.mock:
            stt = respx.post(f"{VOICE}/stt").mock(return_value=httpx.Response(200, json={"text": "Lumi, pon música."}))
            r = client.post(f"/api/assistant/{device['id']}/wake-check", files={"file": ("w.wav", b"RIFF0000", "audio/wav")}, headers=auth)
        assert r.json() == {"match": True, "text": "Lumi, pon música.", "rest": "pon música"}
        body = stt.calls.last.request.read()
        assert b'name="model"\r\n\r\ntiny' in body and b"Lumi." in body  # fast local model, name as hint

        with respx.mock:
            respx.post(f"{VOICE}/stt").mock(return_value=httpx.Response(200, json={"text": "Gracias."}))
            r = client.post(f"/api/assistant/{device['id']}/wake-check", files={"file": ("w.wav", b"RIFF0000", "audio/wav")},
                            data={"word": "alexa"}, headers=auth)
        assert r.json()["match"] is False  # the keyboard was not "Alexa"

        with respx.mock:
            respx.post(f"{VOICE}/stt").mock(side_effect=httpx.ConnectError("down"))
            r = client.post(f"/api/assistant/{device['id']}/wake-check", files={"file": ("w.wav", b"RIFF0000", "audio/wav")},
                            data={"word": "alexa"}, headers=auth)
        assert r.json()["match"] is True and r.json()["unchecked"] is True  # engine down: trust the detector
    finally:
        client.patch("/api/admin/settings", json={"voice": {"wake_name": ""}}, headers=admin)


def test_weather_tool_offers_days():
    fn = next(t["function"] for t in TOOLS if t["function"]["name"] == "get_weather")
    assert "days" in fn["parameters"]["properties"]


def test_weather_forecast_for_several_days():
    from app.services.assistant import Assistant

    class Store:
        async def get(self):
            class G:
                weather_latitude, weather_longitude, temperature_unit, weather_location_name = 1.0, 2.0, "celsius", "Casa"

            class S:
                general = G()
            return S()

    class Weather:
        async def current(self, *a):
            days = [{"date": f"2026-12-{22 + i}", "max": 20 + i, "min": 10, "condition": "Despejado", "precipitation": 5} for i in range(10)]
            return {"temperature": 18, "unit": "°C", "description": "Despejado", "today": {"max": 20, "min": 10, "precipitation": 5},
                    "forecast": days}

    class Hub:
        async def to_displays(self, *a):
            pass

    a = Assistant.__new__(Assistant)
    a.store, a.weather, a.hub = Store(), Weather(), Hub()
    out = asyncio.run(a._t_weather("d1", days=3, language="es"))
    assert [d["weekday"] for d in out["forecast"]] == ["Tuesday", "Wednesday", "Thursday"]
    assert out["forecast"][2]["high"] == 22
    assert "forecast" not in asyncio.run(a._t_weather("d1", language="es"))


def test_generic_music_requests_vary_and_skip_recent_plays():
    from app.services.media import MediaService

    class History:
        async def recent(self, provider, limit):
            return [{"uri": "r1"}, {"uri": "r2"}]

    m = MediaService.__new__(MediaService)
    m.history = History()
    results = [{"uri": f"r{i}"} for i in range(1, 8)]
    m._variety = False
    assert asyncio.run(m._pick("radio", results, "uri"))["uri"] == "r1"  # a specific request: the best match
    m._variety = True
    picks = {asyncio.run(m._pick("radio", results, "uri"))["uri"] for _ in range(60)}
    assert len(picks) > 2 and not picks & {"r1", "r2"}  # different each time, never what just played
