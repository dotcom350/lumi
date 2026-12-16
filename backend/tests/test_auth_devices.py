def test_health_public(client):
    assert client.get("/api/health").json()["ok"] is True


def test_admin_required(client):
    assert client.get("/api/admin/devices").status_code == 401
    assert client.get("/api/settings").status_code == 401


def test_wrong_password(client):
    assert client.post("/api/auth/login", json={"password": "nope"}).status_code == 401


def test_settings_roundtrip_and_validation(client, admin):
    r = client.patch("/api/admin/settings", json={"general": {"clock_format": "12h"}}, headers=admin)
    assert r.status_code == 200 and r.json()["general"]["clock_format"] == "12h"
    bad = client.patch("/api/admin/settings", json={"appearance": {"glass_intensity": 5}}, headers=admin)
    assert bad.status_code == 422
    unknown = client.patch("/api/admin/settings", json={"nope": {}}, headers=admin)
    assert unknown.status_code == 422
    assert client.get("/api/settings", headers=admin).json()["general"]["clock_format"] == "12h"


def test_pairing_gives_display_token_and_keeps_agent_token(client, admin, device):
    code = client.post(f"/api/admin/devices/{device['id']}/pairing-code", headers=admin).json()["code"]
    paired = client.post("/api/pair", json={"code": code})
    assert paired.status_code == 200
    display_token = paired.json()["token"]
    # Code is single-use
    assert client.post("/api/pair", json={"code": code}).status_code == 400
    for tok in (display_token, device["token"]):
        me = client.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).json()
        assert me["device"]["id"] == device["id"]


def test_device_cannot_control_other_device(client, admin, device):
    other = client.post("/api/admin/devices", json={"name": "Other"}, headers=admin).json()["device"]["id"]
    r = client.post(f"/api/media/{other}/control", json={"action": "pause"},
                    headers={"Authorization": f"Bearer {device['token']}"})
    assert r.status_code == 403


def test_control_without_playback_reports_conflict(client, device):
    r = client.post(f"/api/media/{device['id']}/control", json={"action": "pause"},
                    headers={"Authorization": f"Bearer {device['token']}"})
    assert r.status_code == 409
    assert "Nothing is playing" in r.json()["detail"]


def test_agent_rpc_roundtrip_drives_spotify(client, device):
    """A fake agent connects, reports Spotify state, and receives a real RPC."""
    import threading

    with client.websocket_connect(f"/ws/agent?token={device['token']}") as ws:
        ws.send_json({"type": "hello", "version": "test", "capabilities": {"spotify": True}})
        assert ws.receive_json()["type"] == "welcome"
        ws.send_json({"type": "spotify_state", "state": {"status": "playing", "volume": 40,
                      "track": {"name": "Song", "artists": ["A"], "album": "B"}}})

        result = {}

        def call():
            result["r"] = client.post(f"/api/media/{device['id']}/control", json={"action": "next"},
                                      headers={"Authorization": f"Bearer {device['token']}"})

        t = threading.Thread(target=call)
        t.start()
        rpc = ws.receive_json()
        assert rpc["type"] == "rpc" and rpc["method"] == "spotify.control"
        assert rpc["params"] == {"action": "next"}
        ws.send_json({"type": "rpc_result", "id": rpc["id"], "ok": True, "result": {"ok": True}})
        t.join(5)
        assert result["r"].status_code == 200
        assert result["r"].json()["provider"] == "spotify"


def test_display_ws_rejects_bad_token(client):
    from starlette.websockets import WebSocketDisconnect
    import pytest

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/display?token=bad") as ws:
            ws.receive_json()
