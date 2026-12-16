import httpx
import respx


@respx.mock
def test_tool_call_sets_timer_and_replies(client, device):
    calls = []

    def ollama(request):
        body = request.read()
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "set_timer", "arguments": {"seconds": 600, "label": "pasta"}}}]}})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "**Timer** set for ten minutes."}})

    respx.post("http://ollama.test/api/chat").mock(side_effect=ollama)
    respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=b"RIFFfake"))

    auth = {"Authorization": f"Bearer {device['token']}"}
    r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "set a timer for ten minutes"}, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"] == "Timer set for ten minutes."  # markdown stripped for speech
    assert body["actions"][0]["tool"] == "set_timer" and body["actions"][0]["result"]["ok"] is True
    timers = client.get("/api/timers", headers=auth).json()
    assert any(t["label"] == "pasta" and t["duration_s"] == 600 for t in timers)
    assert client.get(body["audio_url"], headers=auth).content == b"RIFFfake"


@respx.mock
def test_failed_tool_is_reported_not_faked(client, device):
    seen = {}

    def ollama(request):
        import json
        payload = json.loads(request.read())
        tool_msgs = [m for m in payload["messages"] if m["role"] == "tool"]
        if not tool_msgs:
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "media_control", "arguments": {"action": "next"}}}]}})
        seen["tool"] = json.loads(tool_msgs[0]["content"])
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Nothing is playing."}})

    respx.post("http://ollama.test/api/chat").mock(side_effect=ollama)
    r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "next song", "speak": False},
                    headers={"Authorization": f"Bearer {device['token']}"})
    assert r.status_code == 200
    assert seen["tool"]["ok"] is False and "Nothing is playing" in seen["tool"]["error"]


@respx.mock
def test_ollama_down_gives_graceful_spanish_reply(client, device):
    respx.post("http://ollama.test/api/chat").mock(side_effect=httpx.ConnectError("down"))
    r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué canción está sonando?", "speak": False},
                    headers={"Authorization": f"Bearer {device['token']}"})
    body = r.json()
    assert body["ok"] is False and body["language"] == "es"
    assert "modelo" in body["reply"]


def test_spanish_detection():
    from app.services.assistant import _guess_language, _is_noise
    assert _guess_language("Pon música de Michael Jackson", "en") == "es"
    assert _guess_language("Play the next song", "en") == "en"
    assert _is_noise("Thank you.") and not _is_noise("pause the music")
