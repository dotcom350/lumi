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
