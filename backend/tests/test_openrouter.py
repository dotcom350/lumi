"""OpenRouter as NVIDIA's backup (same Whisper and Nemotron models, a free voice), quick spoken
confirmations of plain actions, the ChatGPT model choice and the refused-video memory.
HTTP is mocked by respx; NVIDIA's gRPC calls are faked."""

import io
import json
import wave

import httpx
import pytest
import respx

from app.services import chatgpt, nvidia, openrouter, streams
from app.services.assistant import _duration, _quick_reply, _speakable_title

OR_CHAT = f"{openrouter.API}/chat/completions"
NV_CHAT = f"{nvidia.NVIDIA_URL}/chat/completions"
OR_MODELS = {"data": [{"id": "nvidia/nemotron-3.5-lightning"}, {"id": "nvidia/nemotron-3.5-lightning:free"}, {"id": "openai/gpt-5"}]}


def _wav(rate=16000, seconds=0.5):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _utter(client, device):
    return client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", _wav(), "audio/wav")},
                       headers={"Authorization": f"Bearer {device['token']}"})


@pytest.fixture()
def rejected_nvidia(client, admin, monkeypatch):
    """NVIDIA chosen for everything, with a key NVIDIA now refuses; an OpenRouter key saved."""
    from app.context import ctx

    heard = []

    async def transcribe(key, wav, language="multi", model=nvidia.ASR_MODEL):
        heard.append(key)
        raise nvidia.NvidiaError("NVIDIA rejected the API key (Authorization failed)")

    async def speak(key, text, speaker, language):
        raise nvidia.NvidiaError("NVIDIA rejected the API key (Authorization failed)")

    monkeypatch.setattr(nvidia, "transcribe", transcribe)
    monkeypatch.setattr(nvidia, "speak", speak)
    monkeypatch.setattr(openrouter, "_models_cache", None)
    client.portal.call(ctx().store.set_secret, nvidia.NVIDIA_SECRET, "nvapi-revoked")
    with respx.mock:
        respx.get(f"{openrouter.API}/key").mock(return_value=httpx.Response(200, json={"data": {"is_free_tier": True, "usage": 0}}))
        r = client.put("/api/admin/integrations/openrouter/key", json={"value": " sk-or-v1-test "}, headers=admin)
    assert r.status_code == 200 and r.json()["free_tier"] is True, r.text
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "nvidia", "stt_provider": "nvidia", "tts_provider": "nvidia",
                                                        "user_title": "señor"}}, headers=admin)
    yield heard
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "stt_provider": "whisper", "tts_provider": "elevenlabs",
                                                        "user_title": ""}}, headers=admin)
    client.put("/api/admin/integrations/openrouter/key", json={"value": ""}, headers=admin)
    client.portal.call(ctx().store.set_secret, nvidia.NVIDIA_SECRET, None)
    ctx().speech._skip.clear()


def test_openrouter_serves_nvidias_models_when_the_key_is_rejected(client, admin, device, rejected_nvidia):
    rounds = []

    def chat(request):
        payload = json.loads(request.read())
        rounds.append(payload)
        assert request.headers["authorization"] == "Bearer sk-or-v1-test"
        assert payload["model"] == "nvidia/nemotron-3.5-lightning"  # NVIDIA's nemotron-3.5-lightning-30b-a3b
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "set_volume", "arguments": "{\"level\": 50}"}}]}}]})

    def speech(request):
        body = json.loads(request.read())
        assert body["model"] == "heygen/heygen-voice-1-turbo:free" and body["voice"] == "gareth"
        assert body["input"] == "Volumen al 50 por ciento, señor."
        return httpx.Response(200, content=b"\x01\x00" * 4410, headers={"content-type": "audio/pcm;rate=44100;channels=1"})

    with respx.mock:
        respx.get(f"{openrouter.API}/models").mock(return_value=httpx.Response(200, json=OR_MODELS))
        stt = respx.post(f"{openrouter.API}/audio/transcriptions").mock(
            return_value=httpx.Response(200, json={"text": "sube el volumen al cincuenta por ciento"}))
        nv_chat = respx.post(NV_CHAT).mock(return_value=httpx.Response(403, json={"detail": "Authorization failed"}))
        respx.post(OR_CHAT).mock(side_effect=chat)
        voice = respx.post(f"{openrouter.API}/audio/speech").mock(side_effect=speech)
        r = _utter(client, device)
        body = r.json()
        assert r.status_code == 200, r.text
        assert body["transcript"] == "sube el volumen al cincuenta por ciento" and body["language"] == "es"
        # The action is confirmed without a second model round.
        assert len(rounds) == 1 and body["reply"] == "Volumen al 50 por ciento, señor."
        assert body["tts_provider"] == "openrouter" and voice.called and nv_chat.called
        upload = stt.calls.last.request
        assert upload.headers["authorization"] == "Bearer sk-or-v1-test" and b"openai/whisper-large-v3" in upload.read()
        clip = client.get(body["audio_url"], headers={"Authorization": f"Bearer {device['token']}"}).content
        with wave.open(io.BytesIO(clip)) as w:
            assert w.getframerate() in (44100, 24000, 22050, 16000) and w.getnframes() > 0

        # NVIDIA refused its key: the next turns don't wait for the same refusal.
        r = _utter(client, device)
        assert r.json()["reply"] == "Volumen al 50 por ciento, señor."
    assert rejected_nvidia == ["nvapi-revoked"]


def test_without_credit_whisper_runs_locally_and_openrouter_is_skipped_after(client, admin, device, rejected_nvidia):
    with respx.mock:
        respx.get(f"{openrouter.API}/models").mock(return_value=httpx.Response(200, json=OR_MODELS))
        stt = respx.post(f"{openrouter.API}/audio/transcriptions").mock(return_value=httpx.Response(402, json={"error": {
            "code": 402, "message": "This request requires at least $0.50 in balance for audio."}}))
        whisper = respx.post("http://voice.test/stt").mock(return_value=httpx.Response(200, json={"text": "¿Qué hora es?", "language": "es", "elapsed": 1.2}))
        respx.post(NV_CHAT).mock(return_value=httpx.Response(403, json={"detail": "Authorization failed"}))
        respx.post(OR_CHAT).mock(return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Son las cinco, señor."}}]}))
        respx.post(f"{openrouter.API}/audio/speech").mock(return_value=httpx.Response(429, json={"error": {"message": "free limit"}}))
        piper = respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=_wav()))
        first = _utter(client, device).json()
        second = _utter(client, device).json()
    assert first["reply"] == second["reply"] == "Son las cinco, señor."
    assert stt.call_count == 1 and whisper.call_count == 2  # 402: skipped for the next turn
    assert piper.called and first["tts_provider"] == "piper"  # free voice over its daily limit


def test_openrouter_key_is_checked(client, admin):
    r = client.put("/api/admin/integrations/openrouter/key", json={"value": "nvapi-wrong-service"}, headers=admin)
    assert r.status_code == 400 and "sk-or-" in r.text
    with respx.mock:
        respx.get(f"{openrouter.API}/key").mock(return_value=httpx.Response(401, json={"error": {"message": "User not found."}}))
        r = client.put("/api/admin/integrations/openrouter/key", json={"value": "sk-or-v1-bad"}, headers=admin)
    assert r.status_code == 400 and "rejected" in r.text
    status = client.get("/api/admin/integrations", headers=admin).json()["openrouter"]
    assert status["has_key"] is False and status["stt_model"] == "openai/whisper-large-v3"


def test_same_model_maps_nvidia_ids():
    ids = [m["id"] for m in OR_MODELS["data"]]
    assert openrouter.same_model("nvidia/nemotron-3.5-lightning-30b-a3b", ids) == "nvidia/nemotron-3.5-lightning"
    assert openrouter.same_model("openai/gpt-5", ids) == "openai/gpt-5"
    assert openrouter.same_model("poolside/laguna-xs-2.1", ids) == openrouter.DEFAULT_CHAT_MODEL


# --- quick confirmations ---------------------------------------------------------

def _done(tool, args, result):
    return [{"tool": tool, "args": args, "result": {"ok": True, **result}}]


def test_plain_actions_are_confirmed_without_another_round():
    assert _quick_reply(_done("set_volume", {"level": 30}, {"volume": 30}), "es", "señor") == "Volumen al 30 por ciento, señor."
    assert _quick_reply(_done("set_volume", {"change": 10}, {"volume": 60}), "en", "señor") == "Volume at 60 percent, sir."
    assert _quick_reply(_done("media_control", {"action": "pause"}, {}), "es", "") == "En pausa."
    played = _done("play_youtube", {"query": "piano"}, {"playing": {"title": "Debussy - Clair de Lune (Official Video) [4K] | Relaxing 🎹"}})
    assert _quick_reply(played, "es", "señor") == "Reproduciendo Debussy - Clair de Lune, señor."
    assert _quick_reply(_done("set_timer", {"seconds": 90}, {"seconds": 90}), "es", "") == "Temporizador de un minuto y 30 segundos en marcha. ¿Lo dejo en pantalla completa?"
    # The model answers when there's something to explain or phrase.
    assert _quick_reply(_done("set_timer", {"seconds": 600, "label": "pasta"}, {"seconds": 600}), "es", "") is None
    assert _quick_reply([{"tool": "set_volume", "args": {}, "result": {"ok": False, "error": "offline"}}], "es", "") is None
    assert _quick_reply(_done("get_weather", {}, {"now": "20C"}), "es", "") is None
    assert _quick_reply(_done("set_volume", {}, {"volume": 5}) * 2, "es", "") is None
    assert _quick_reply(_done("play_music", {"query": "x"}, {"playing": {}}), "es", "") is None


def test_titles_and_durations_read_aloud():
    assert _speakable_title("Lo-fi beats 24/7 #study #chill 🎧") == "Lo-fi beats 24/7"
    assert len(_speakable_title("word " * 40)) <= 70
    assert _duration(3600, "es") == "una hora" and _duration(300, "en") == "5 minutes" and _duration(61, "en") == "1 minute and 1 second"


# --- ChatGPT ---------------------------------------------------------------------

def test_chatgpt_picks_the_fastest_measured_model():
    listed = [{"id": i, "name": i} for i in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-5.6-luna")]
    assert chatgpt.pick_model(listed) == "gpt-5.6-luna"
    assert chatgpt.pick_model(listed, "gpt-6.2-sol") == "gpt-6.2-sol"
    assert chatgpt.pick_model(listed, "gpt-4-gone") == "gpt-5.6-luna"  # no longer offered on the plan


def test_unsupported_effort_falls_back_to_the_lowest_not_the_default(monkeypatch):
    sent = []

    async def stream(token, body, timeout):
        sent.append(body.get("reasoning"))
        if body.get("reasoning", {}).get("effort") == "none":
            raise chatgpt.ChatGPTError("ChatGPT HTTP 400: Unsupported value: 'none' is not supported with the 'gpt-x' model. "
                                       "Supported values are: 'low', 'medium', 'high'.", param="reasoning.effort", status=400)
        return {"role": "assistant", "content": "ok"}

    monkeypatch.setattr(chatgpt, "_stream", stream)
    monkeypatch.setattr(chatgpt, "_route", {"tools": "functions", "drop": set(), "effort": {}})
    import asyncio

    asyncio.run(chatgpt.respond("t", "gpt-x", [{"role": "user", "content": "hi"}], reasoning="none"))
    asyncio.run(chatgpt.respond("t", "gpt-x", [{"role": "user", "content": "hi"}], reasoning="none"))
    assert sent == [{"effort": "none"}, {"effort": "low"}, {"effort": "low"}]
    assert "reasoning" not in chatgpt._route["drop"]


# --- YouTube ---------------------------------------------------------------------

def test_a_refused_video_is_not_extracted_again_right_away(monkeypatch):
    tries = []

    def resolve(video_id):
        tries.append(video_id)
        raise streams.StreamError("No playable stream for this video")

    monkeypatch.setattr(streams, "_resolve_sync", resolve)
    yt = streams.YouTubeStreams()
    import asyncio

    for _ in range(3):
        with pytest.raises(streams.StreamError, match="No playable stream"):
            asyncio.run(yt.resolve("y6TZHLAzg5o"))
    assert tries == ["y6TZHLAzg5o"]
