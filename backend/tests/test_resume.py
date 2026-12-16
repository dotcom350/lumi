"""What a display plays survives a reload/reboot, and a server restart doesn't steal playback."""

from contextlib import contextmanager


def _display_token(client, admin, device):
    code = client.post(f"/api/admin/devices/{device['id']}/pairing-code", headers=admin).json()["code"]
    return client.post("/api/pair", json={"code": code}).json()["token"]


def _state(**over):
    state = {"provider": "local", "status": "playing", "uri": "/api/local/stream/abc", "item_id": "abc",
             "title": "Song", "subtitle": "Artist", "artwork": None, "position_ms": 42_000, "volume": 70}
    return {**state, **over}


@contextmanager
def _display(client, token):
    with client.websocket_connect(f"/ws/display?token={token}") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        yield ws, snap


def _report(ws, state):
    ws.send_json({"type": "player_state", "state": state})
    assert ws.receive_json()["type"] == "media"


def test_reload_picks_up_where_it_was(client, admin, device):
    token = _display_token(client, admin, device)
    with _display(client, token) as (ws, snap):
        assert snap["playback_owner"] is True and snap["resume"] is None
        _report(ws, _state())
    # page reload / device reboot
    with _display(client, token) as (ws, snap):
        resume = snap["resume"]
    assert resume["action"] == "load" and resume["resume"] is True
    assert resume["provider"] == "local" and resume["uri"] == "/api/local/stream/abc"
    assert resume["meta"]["id"] == "abc" and resume["meta"]["title"] == "Song"
    assert 42_000 <= resume["start_ms"] < 50_000  # where it was when the display went away


def test_youtube_direct_mode_and_radio_live_edge_are_kept(client, admin, device):
    token = _display_token(client, admin, device)
    with _display(client, token) as (ws, _):
        _report(ws, _state(provider="youtube", uri="Cr8K88UcO0s", mode="direct", item_id=None, position_ms=90_000))
    with _display(client, token) as (ws, snap):
        assert snap["resume"]["mode"] == "direct" and snap["resume"]["start_ms"] >= 90_000
        _report(ws, None)  # switching source: the display stops the video first, then loads the station
        _report(ws, _state(provider="radio", uri="https://radio.test/live", position_ms=600_000))
    with _display(client, token) as (ws, snap):
        assert snap["resume"]["provider"] == "radio" and snap["resume"]["start_ms"] == 0


def test_stop_or_pause_is_not_resumed(client, admin, device):
    token = _display_token(client, admin, device)
    with _display(client, token) as (ws, _):
        _report(ws, _state())
        _report(ws, None)  # the user closed it (or another source took over)
    with _display(client, token) as (ws, snap):
        assert snap["resume"] is None
        _report(ws, _state(status="paused"))
    with _display(client, token) as (ws, snap):
        assert snap["resume"] is None


def test_dropped_stream_keeps_the_last_good_record(client, admin, device):
    token = _display_token(client, admin, device)
    with _display(client, token) as (ws, _):
        _report(ws, _state())
        _report(ws, _state(status="error"))  # e.g. the server restarting under the stream
    with _display(client, token) as (ws, snap):
        assert snap["resume"] and snap["resume"]["uri"] == "/api/local/stream/abc"


def test_display_still_playing_claims_playback_back(client, admin, device):
    """After a server restart the silent display may reconnect first; the playing one takes over."""
    a_token = _display_token(client, admin, device)
    b_token = _display_token(client, admin, device)
    with _display(client, a_token) as (a, snap_a), _display(client, b_token) as (b, snap_b):
        assert snap_a["playback_owner"] is True and snap_b["playback_owner"] is False
        b.send_json({"type": "claim_playback"})
        assert b.receive_json() == {"type": "playback_owner", "owner": True}
        assert a.receive_json() == {"type": "playback_owner", "owner": False}
        _report(b, _state())  # b is the owner now: its reports count
        assert a.receive_json()["type"] == "media"


def test_history_recent_lists_every_provider(client, device):
    from app.context import ctx

    c = ctx()
    client.portal.call(c.history.record, "radio", "https://radio.test/a", "Radio A", "Miami", None, "station")
    client.portal.call(c.history.record, "youtube", "vid1", "Video 1", "Channel", None, "video")
    items = client.get("/api/history/recent?limit=5", headers={"Authorization": f"Bearer {device['token']}"}).json()
    assert [i["title"] for i in items[:2]] == ["Video 1", "Radio A"]
