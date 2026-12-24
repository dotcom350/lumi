import json

import httpx
import respx

from app.services.led_lights import change_body, clean_url

LIGHTS = "http://lights.test:8765"


def test_change_body_cleans_and_never_combines():
    assert change_body({"color": "azul", "effect": "strobe_rgb", "brightness": 140, "nope": 1}) == {"color": "azul", "brightness": 100}
    assert change_body({"scene": "Relax", "brightness": 20}) == {"scene": "Relax"}
    assert change_body({"effect": "", "color": None}) == {}
    assert clean_url("10.0.0.5:8765/") == "http://10.0.0.5:8765"


@respx.mock
def test_lights_from_the_display_and_the_assistant(client, admin, device):
    assert client.get("/api/lights", headers=admin).json() == {"configured": False}
    assert client.patch("/api/admin/settings", json={"lights": {"url": LIGHTS}}, headers=admin).status_code == 200
    assert client.put("/api/admin/integrations/lights/key", json={"value": "secret-key"}, headers=admin).json()["has_key"]

    seen = []

    def record(request):
        seen.append((request.method, request.url.raw_path.decode().split("?")[0], request.headers.get("x-api-key"), json.loads(request.content or b"null")))
        return httpx.Response(200, json={"connected": True, "power": True, "brightness": 40, "color": "#0000ff"})

    respx.get(f"{LIGHTS}/api/state").mock(side_effect=record)
    respx.put(f"{LIGHTS}/api/state").mock(side_effect=record)
    respx.put(f"{LIGHTS}/api/off").mock(side_effect=record)
    respx.put(f"{LIGHTS}/api/scenes/Cena%20larga/activate").mock(side_effect=record)
    respx.get(f"{LIGHTS}/api/effects").mock(return_value=httpx.Response(200, json={"effects": ["strobe_rgb"], "colors": ["azul"]}))
    respx.get(f"{LIGHTS}/api/scenes").mock(return_value=httpx.Response(200, json={"Relax": {"brightness": 25}}))
    respx.get(f"{LIGHTS}/api/timer").mock(return_value=httpx.Response(200, json={"active": False}))

    panel = client.get("/api/lights", headers=admin).json()
    assert panel["configured"] and panel["effects"] == ["strobe_rgb"] and "Relax" in panel["scenes"]

    r = client.put("/api/lights", json={"color": "azul", "brightness": 40}, headers=admin)
    assert r.status_code == 200 and r.json()["state"]["brightness"] == 40
    assert seen[-1] == ("PUT", "/api/state", "secret-key", {"color": "azul", "brightness": 40})

    from app.context import ctx

    out = client.portal.call(ctx().assistant.run_tool, device["id"], "lights", {"action": "off"}, "es")
    assert out["ok"] and seen[-1][:2] == ("PUT", "/api/off")
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "lights", {"action": "scene", "scene": "Cena larga"}, "es")
    assert out["ok"] and seen[-1][1] == "/api/scenes/Cena%20larga/activate"

    respx.put(f"{LIGHTS}/api/toggle").mock(return_value=httpx.Response(401, json={"error": "bad key"}))
    out = client.portal.call(ctx().assistant.run_tool, device["id"], "lights", {"action": "toggle"}, "es")
    assert out.get("error") or out.get("ok") is False or out.get("state") is None
    client.patch("/api/admin/settings", json={"lights": {"url": ""}}, headers=admin)


@respx.mock
def test_nova_does_everything_with_the_lights(client, admin, device):
    from app.context import ctx

    client.patch("/api/admin/settings", json={"lights": {"url": LIGHTS}}, headers=admin)
    calls = []

    def record(request):
        calls.append((request.method, request.url.raw_path.decode(), json.loads(request.content or b"null")))
        return httpx.Response(200, json={"connected": True, "power": True, "brightness": 50})

    for method in ("GET", "PUT", "DELETE"):
        respx.route(method=method, host="lights.test").mock(side_effect=record)
    run = lambda args: client.portal.call(ctx().assistant.run_tool, device["id"], "lights", args, "es")  # noqa: E731

    assert run({"action": "set", "effect": "fade_colors_slow", "speed": 80})["ok"]
    assert calls[-1][1:] == ("/api/state", {"effect": "fade_colors_slow", "speed": 80})
    assert run({"action": "set", "music": "disco"})["ok"]
    assert calls[-1][2] == {"music": "disco"}
    assert run({"action": "off", "transition": 10})["ok"]
    assert calls[-1][2] == {"power": False, "transition": 10}
    assert run({"action": "save_scene", "name": "Lectura", "color": "cálido", "brightness": 70})["ok"]
    assert ("PUT", "/api/scenes/Lectura", {"color": "cálido", "brightness": 70}) in calls
    assert run({"action": "delete_scene", "name": "Lectura"})["ok"] and calls[-1][:2] == ("DELETE", "/api/scenes/Lectura")
    assert run({"action": "sequence", "steps": [{"color": "rojo", "seconds": 1}, {"color": "azul", "seconds": 1}], "repeat": 0})["ok"]
    assert calls[-1] == ("PUT", "/api/sequence", {"steps": [{"color": "rojo", "seconds": 1.0}, {"color": "azul", "seconds": 1.0}], "repeat": 0})
    assert run({"action": "stop_sequence"})["ok"] and ("DELETE", "/api/sequence", None) in calls
    assert run({"action": "timer", "minutes": 30})["ok"] and calls[-1] == ("PUT", "/api/timer", {"minutes": 30})
    assert run({"action": "timer", "minutes": 5, "scene": "Noche"})["ok"] and calls[-1][2] == {"minutes": 5, "do": {"scene": "Noche"}}
    assert run({"action": "cancel_timer"})["ok"] and calls[-1][:2] == ("DELETE", "/api/timer")
    assert run({"action": "schedule", "name": "Mañana", "time": "07:00", "days": [1, 2, 3, 4, 5], "scene": "Cocinar"})["ok"]
    assert calls[-1] == ("PUT", "/api/schedules/Ma%C3%B1ana", {"time": "07:00", "enabled": True, "do": {"scene": "Cocinar"}, "days": [1, 2, 3, 4, 5]})
    assert not run({"action": "schedule", "name": "X", "time": "07:00"})["ok"]  # nothing to do
    # "enciende las luces en 5 minutos", "cada mañana a las 7"
    assert run({"action": "timer", "minutes": 5, "power": True})["ok"] and calls[-1][2] == {"minutes": 5, "do": {"power": True}}
    assert run({"action": "schedule", "time": "07:00", "power": True})["ok"]
    assert calls[-1] == ("PUT", "/api/schedules/on%2007%3A00", {"time": "07:00", "enabled": True, "do": {"power": True}})
    status = run({"action": "status"})
    assert status["ok"] and "state" in status and "schedules" in status and "timer" in status
    client.patch("/api/admin/settings", json={"lights": {"url": ""}}, headers=admin)


@respx.mock
def test_night_mode_can_turn_the_lights_off(client, admin):
    client.patch("/api/admin/settings", json={"lights": {"url": LIGHTS}}, headers=admin)
    off = respx.put(f"{LIGHTS}/api/off").mock(return_value=httpx.Response(200, json={"power": False}))
    assert client.post("/api/night", json={"on": True}, headers=admin).status_code == 200
    assert not off.called  # not chosen
    assert client.post("/api/night", json={"lights_off": True}, headers=admin).json()["night_lights_off"]
    assert client.post("/api/night", json={"on": True}, headers=admin).status_code == 200
    assert off.called
    client.post("/api/night", json={"clear": True, "lights_off": False}, headers=admin)
    client.patch("/api/admin/settings", json={"lights": {"url": ""}}, headers=admin)
