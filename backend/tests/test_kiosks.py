"""Kiosk tablets: enrollment, approval, display token hand-off, lock state and commands."""

import secrets


def _enroll(client, install_id=None, **extra):
    body = {"install_id": install_id or secrets.token_hex(16), "model": "Galaxy Tab A8", "android": "14", "app_version": "1.0.0", **extra}
    r = client.post("/api/kiosk/enroll", json=body)
    assert r.status_code == 200, r.text
    return r.json(), body["install_id"]


def _poll(client, token, **report):
    r = client.post("/api/kiosk/poll?wait=0", json=report, headers={"Authorization": f"Bearer {token}"})
    return r


def _kiosk(client, admin, kiosk_id):
    return next(k for k in client.get("/api/admin/kiosks", headers=admin).json()["kiosks"] if k["id"] == kiosk_id)


def test_hello_is_public(client):
    r = client.get("/api/kiosk/hello")
    assert r.status_code == 200
    assert r.json()["lumi"] is True


def test_pending_kiosk_is_locked_but_gets_no_display_token(client, admin):
    enrolled, _ = _enroll(client)
    assert enrolled["approved"] is False
    state = _poll(client, enrolled["token"]).json()
    assert state["lock"] is True
    assert state["approved"] is False
    assert state["device"] is None and state["display_token"] is None
    k = _kiosk(client, admin, enrolled["kiosk_id"])
    assert k["online"] is True and k["approved"] is False


def test_approve_and_assign_hands_over_a_working_display_token(client, admin, device):
    enrolled, _ = _enroll(client)
    token = enrolled["token"]
    r = client.patch(f"/api/admin/kiosks/{enrolled['kiosk_id']}", json={"approved": True, "device_id": device["id"]}, headers=admin)
    assert r.status_code == 200, r.text
    state = _poll(client, token).json()
    assert state["device"]["id"] == device["id"]
    display = state["display_token"]
    assert display
    me = client.get("/api/me", headers={"Authorization": f"Bearer {display}"}).json()
    assert me["device"]["id"] == device["id"]

    # Already showing that device: no new token.
    again = _poll(client, token, rev=state["rev"], device_id=device["id"]).json()
    assert again["display_token"] is None

    # Unassigning revokes the display token immediately.
    client.patch(f"/api/admin/kiosks/{enrolled['kiosk_id']}", json={"device_id": None}, headers=admin)
    assert client.get("/api/me", headers={"Authorization": f"Bearer {display}"}).status_code == 401
    assert _poll(client, token, device_id=device["id"]).json()["device"] is None


def test_lost_display_token_is_reissued(client, admin, device):
    enrolled, _ = _enroll(client)
    client.patch(f"/api/admin/kiosks/{enrolled['kiosk_id']}", json={"approved": True, "device_id": device["id"]}, headers=admin)
    first = _poll(client, enrolled["token"]).json()["display_token"]
    # The app was reinstalled / its storage cleared: it reports no device.
    second = _poll(client, enrolled["token"], device_id=None).json()["display_token"]
    assert second and second != first
    assert client.get("/api/me", headers={"Authorization": f"Bearer {first}"}).status_code == 401


def test_lock_and_commands_reach_the_tablet(client, admin):
    enrolled, _ = _enroll(client)
    kid, token = enrolled["kiosk_id"], enrolled["token"]
    client.patch(f"/api/admin/kiosks/{kid}", json={"locked": False, "brightness": 40}, headers=admin)
    state = _poll(client, token).json()
    assert state["lock"] is False and state["brightness"] == 40
    assert client.post(f"/api/admin/kiosks/{kid}/command", json={"type": "reload"}, headers=admin).status_code == 200
    assert client.post(f"/api/admin/kiosks/{kid}/command", json={"type": "format_disk"}, headers=admin).status_code == 422
    cmds = _poll(client, token, rev=state["rev"]).json()["commands"]
    assert [c["type"] for c in cmds] == ["reload"]
    assert _poll(client, token, rev=state["rev"]).json()["commands"] == []


def test_local_unlock_with_pin_or_admin_password(client, admin):
    enrolled, _ = _enroll(client)
    kid, token = enrolled["kiosk_id"], enrolled["token"]
    auth = {"Authorization": f"Bearer {token}"}
    r = client.put("/api/admin/kiosks/settings", json={"unlock_pin": "2468"}, headers=admin)
    assert r.json()["unlock_pin_set"] is True and "unlock_pin" not in r.json()
    pin = _poll(client, token).json()["unlock_pin"]
    assert pin["salt"] and pin["hash"]  # verifier only, for offline unlock

    assert client.post("/api/kiosk/unlock", json={"secret": "1111"}, headers=auth).status_code == 403
    assert client.post("/api/kiosk/unlock", json={"secret": "2468"}, headers=auth).status_code == 200
    assert _kiosk(client, admin, kid)["locked"] is False
    client.patch(f"/api/admin/kiosks/{kid}", json={"locked": True}, headers=admin)
    assert client.post("/api/kiosk/unlock", json={"secret": "test-password-123"}, headers=auth).status_code == 200
    client.put("/api/admin/kiosks/settings", json={"unlock_pin": ""}, headers=admin)


def test_offline_local_unlock_is_reported(client, admin):
    enrolled, _ = _enroll(client)
    _poll(client, enrolled["token"], unlocked_locally=True)
    assert _kiosk(client, admin, enrolled["kiosk_id"])["locked"] is False


def test_reenrolling_needs_approval_again_and_kicks_old_token(client, admin, device):
    enrolled, install_id = _enroll(client)
    client.patch(f"/api/admin/kiosks/{enrolled['kiosk_id']}", json={"approved": True, "device_id": device["id"]}, headers=admin)
    display = _poll(client, enrolled["token"]).json()["display_token"]
    again, _ = _enroll(client, install_id)
    assert again["kiosk_id"] == enrolled["kiosk_id"] and again["approved"] is False
    assert _poll(client, enrolled["token"]).status_code == 401
    assert client.get("/api/me", headers={"Authorization": f"Bearer {display}"}).status_code == 401


def test_auto_approve_assigns_default_device(client, admin, device):
    client.put("/api/admin/kiosks/settings", json={"auto_approve": True, "default_device_id": device["id"]}, headers=admin)
    try:
        enrolled, _ = _enroll(client)
        assert enrolled["approved"] is True
        state = _poll(client, enrolled["token"]).json()
        assert state["device"]["id"] == device["id"] and state["display_token"]
    finally:
        client.put("/api/admin/kiosks/settings", json={"auto_approve": False, "default_device_id": None}, headers=admin)


def test_deleted_kiosk_gets_401_and_admin_routes_need_auth(client, admin):
    enrolled, _ = _enroll(client)
    assert client.get("/api/admin/kiosks").status_code == 401
    assert client.delete(f"/api/admin/kiosks/{enrolled['kiosk_id']}", headers=admin).status_code == 200
    assert _poll(client, enrolled["token"]).status_code == 401
    assert client.post("/api/kiosk/poll?wait=0", json={}).status_code == 401
