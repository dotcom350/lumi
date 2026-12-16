"""Meta Muse integration (brain + speech-to-text) and the artwork proxy, with the
network mocked by respx."""

import io
import json
import wave

import httpx
import pytest
import respx

META = "https://api.meta.ai/v1"


def _wav(rate=16000, seconds=0.5):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


@pytest.fixture()
def meta(client, admin):
    """Save a Meta key and select Muse for brain + STT; restore defaults afterwards."""
    with respx.mock:
        respx.get(f"{META}/models").mock(return_value=httpx.Response(200, json={"data": []}))
        r = client.put("/api/admin/integrations/meta/key", json={"value": "meta-test-key"}, headers=admin)
        assert r.status_code == 200, r.text
    r = client.patch("/api/admin/settings", json={"voice": {"llm_provider": "meta", "stt_provider": "meta"}}, headers=admin)
    assert r.status_code == 200, r.text
    yield
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "stt_provider": "whisper"}}, headers=admin)
    client.put("/api/admin/integrations/meta/key", json={"value": ""}, headers=admin)


@respx.mock
def test_meta_key_rejected(client, admin):
    respx.get(f"{META}/models").mock(return_value=httpx.Response(401, json={"error": {"message": "bad key"}}))
    r = client.put("/api/admin/integrations/meta/key", json={"value": "nope"}, headers=admin)
    assert r.status_code == 400 and "rejected" in r.json()["detail"]
    assert client.get("/api/admin/integrations", headers=admin).json()["meta"]["has_key"] is False


def test_meta_brain_runs_tools_with_openai_shape(client, device, meta):
    seen = []

    def chat(request):
        assert request.headers["authorization"] == "Bearer meta-test-key"
        payload = json.loads(request.read())
        seen.append(payload)
        assert payload["model"] == "muse-spark-1.3" and payload["reasoning_effort"] == "low"
        if len(seen) == 1:
            assert payload["tools"] and "tool_choice" not in payload
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "set_timer", "arguments": "{\"seconds\": 300, \"label\": \"tea\"}"}}]}}]})
        assistant = [m for m in payload["messages"] if m["role"] == "assistant" and m.get("tool_calls")]
        tool = [m for m in payload["messages"] if m["role"] == "tool"]
        assert assistant and assistant[0]["tool_calls"][0]["id"] == "call_1"  # replayed before the result
        assert tool and tool[0]["tool_call_id"] == "call_1" and json.loads(tool[0]["content"])["ok"] is True
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Timer set for five minutes."}}]})

    with respx.mock:
        respx.post(f"{META}/chat/completions").mock(side_effect=chat)
        auth = {"Authorization": f"Bearer {device['token']}"}
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "tea timer five minutes", "speak": False}, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["reply"] == "Timer set for five minutes."
    assert body["actions"][0]["tool"] == "set_timer"
    assert any(t["label"] == "tea" for t in client.get("/api/timers", headers=auth).json())


def test_meta_down_gives_graceful_reply(client, device, meta):
    with respx.mock:
        respx.post(f"{META}/chat/completions").mock(return_value=httpx.Response(503, text="overloaded"))
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué hora es?", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    body = r.json()
    assert body["ok"] is False and "modelo" in body["reply"]


def test_meta_speech_to_text_and_spanish_detection(client, device, meta):
    def asr(request):
        raw = request.read()
        assert b"muse-voice-transcribe-1.0" in raw and b"RIFF" in raw
        return httpx.Response(200, json={"sessionId": "s1", "transcript": "pon música de salsa", "turns": []})

    with respx.mock:
        respx.post(f"{META}/asr/transcribe").mock(side_effect=asr)
        respx.post(f"{META}/chat/completions").mock(return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Vale."}}]}))
        respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=b"RIFFfake"))
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", _wav(), "audio/wav")},
                        headers={"Authorization": f"Bearer {device['token']}"})
    body = r.json()
    assert body["transcript"] == "pon música de salsa" and body["language"] == "es"


def test_browser_audio_is_converted_then_meta_failure_falls_back_to_whisper(client, device, meta):
    with respx.mock:
        conv = respx.post("http://voice.test/wav").mock(return_value=httpx.Response(200, content=_wav()))
        respx.post(f"{META}/asr/transcribe").mock(return_value=httpx.Response(500, text="boom"))
        whisper = respx.post("http://voice.test/stt").mock(return_value=httpx.Response(200, json={"text": "next song", "language": "en"}))
        respx.post(f"{META}/chat/completions").mock(return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Skipping."}}]}))
        respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=b"RIFFfake"))
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.webm", b"\x1aE\xdf\xa3webm", "audio/webm")},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert conv.called and whisper.called
    assert r.json()["transcript"] == "next song"


def test_admin_ai_test_reports_meta(client, admin, meta):
    with respx.mock:
        respx.post(f"{META}/chat/completions").mock(return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "**Hi** there!"}}]}))
        r = client.post("/api/admin/integrations/ai/test", json={"language": "en"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "meta" and r.json()["reply"] == "Hi there!"


def test_meta_selected_without_key_uses_ollama(client, admin, device):
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "meta"}}, headers=admin)
    try:
        with respx.mock:
            ollama = respx.post("http://ollama.test/api/chat").mock(return_value=httpx.Response(200, json={"message": {"role": "assistant", "content": "Hello."}}))
            r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "hello", "speak": False},
                            headers={"Authorization": f"Bearer {device['token']}"})
        assert ollama.called and r.json()["reply"] == "Hello."
    finally:
        client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama"}}, headers=admin)


# ---------------------------------------------------------------------- artwork proxy
@pytest.fixture()
def public_hosts(monkeypatch):
    async def allow(host):
        if host == "internal.test":
            from fastapi import HTTPException
            raise HTTPException(400, "Host not allowed")

    monkeypatch.setattr("app.routers.api._reject_private_host", allow)


@respx.mock
def test_art_follows_redirects_and_accepts_http(client, admin, public_hosts):
    respx.get("http://radio.test/logo").mock(return_value=httpx.Response(301, headers={"location": "https://cdn.test/logo.png"}))
    respx.get("https://cdn.test/logo.png").mock(return_value=httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"}))
    r = client.get("/api/art", params={"url": "http://radio.test/logo"}, headers=admin)
    assert r.status_code == 200 and r.content == b"\x89PNG" and r.headers["content-type"] == "image/png"


@respx.mock
def test_art_refuses_redirect_to_private_host(client, admin, public_hosts):
    respx.get("https://evil.test/a.png").mock(return_value=httpx.Response(302, headers={"location": "http://internal.test/secret"}))
    inner = respx.get("http://internal.test/secret").mock(return_value=httpx.Response(200, content=b"x", headers={"content-type": "image/png"}))
    r = client.get("/api/art", params={"url": "https://evil.test/a.png"}, headers=admin)
    assert r.status_code == 400 and not inner.called


@respx.mock
def test_art_failures_are_remembered(client, admin, public_hosts):
    upstream = respx.get("https://dead.test/logo.png").mock(side_effect=httpx.ConnectError("tls"))
    first = client.get("/api/art", params={"url": "https://dead.test/logo.png"}, headers=admin)
    second = client.get("/api/art", params={"url": "https://dead.test/logo.png"}, headers=admin)
    assert first.status_code == 502 and second.status_code == 404
    assert upstream.call_count == 1
