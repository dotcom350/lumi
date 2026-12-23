"""NVIDIA build.nvidia.com (brain + Whisper over gRPC) and Google Gemini (brain, speech
recognition, voice), called directly. HTTP is mocked by respx; the gRPC call is faked."""

import base64
import io
import json
import wave

import grpc
import httpx
import pytest
import respx

from app.services import gemini, nvidia
from app.services.assistant import _strip_markup

NV_CHAT = f"{nvidia.NVIDIA_URL}/chat/completions"
GM_CHAT = f"{gemini.GEMINI_API}/models/{gemini.CHAT_MODEL}:generateContent"
GM_MODELS = {"models": [
    {"name": "models/gemini-3.5-flash-lite", "displayName": "Gemini 3.5 Flash-Lite", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.8-flash", "displayName": "Gemini 3.8 Flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.8-flash-lite-tts", "displayName": "TTS", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/text-embedding-005", "supportedGenerationMethods": ["embedContent"]},
]}


def _wav(rate=16000, seconds=0.5):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _reply(content=None, calls=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = calls
    return httpx.Response(200, json={"choices": [{"message": msg}]})


def _gm_reply(*parts):
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": list(parts)}}]})


@pytest.fixture()
def asr(monkeypatch):
    """Fake NVIDIA Whisper: records the calls, answers with `asr.text` or raises `asr.error`."""
    class Fake:
        text = "pon música de salsa en la sala"
        error = None
        calls = []

    async def transcribe(key, wav, language="multi", model=nvidia.ASR_MODEL):
        Fake.calls.append((key, wav[:4], language))
        if Fake.error:
            raise Fake.error
        return Fake.text

    monkeypatch.setattr(nvidia, "transcribe", transcribe)
    return Fake


@pytest.fixture()
def nv(client, admin, asr):
    r = client.put("/api/admin/integrations/nvidia/key", json={"value": " Bearer nvapi-test-key "}, headers=admin)
    assert r.status_code == 200, r.text
    assert asr.calls[-1][0] == "nvapi-test-key"  # cleaned, then checked with a short silent clip
    asr.calls.clear()
    r = client.patch("/api/admin/settings", json={"voice": {"llm_provider": "nvidia", "stt_provider": "nvidia", "tts_provider": "piper"}}, headers=admin)
    assert r.status_code == 200, r.text
    yield
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "stt_provider": "whisper", "tts_provider": "elevenlabs",
                                                        "nvidia_model": "", "gemini_voice_es": ""}}, headers=admin)
    client.put("/api/admin/integrations/nvidia/key", json={"value": ""}, headers=admin)
    client.put("/api/admin/integrations/gemini/key", json={"value": ""}, headers=admin)


def _save_gemini(client, admin):
    with respx.mock:
        respx.get(f"{gemini.GEMINI_API}/models").mock(return_value=httpx.Response(200, json=GM_MODELS))
        r = client.put("/api/admin/integrations/gemini/key", json={"value": "gm-key"}, headers=admin)
    assert r.status_code == 200, r.text


# --- NVIDIA ------------------------------------------------------------------------

def test_nvidia_key_checks(client, admin, asr):
    r = client.put("/api/admin/integrations/nvidia/key", json={"value": "sk-not-nvidia"}, headers=admin)
    assert r.status_code == 400 and "nvapi-" in r.json()["detail"]
    asr.error = nvidia.NvidiaError("NVIDIA rejected the API key (Unauthorized)")
    r = client.put("/api/admin/integrations/nvidia/key", json={"value": "nvapi-bad"}, headers=admin)
    assert r.status_code == 400 and "rejected" in r.json()["detail"]
    assert client.get("/api/admin/integrations", headers=admin).json()["nvidia"]["has_key"] is False


def test_grpc_errors_are_explained(monkeypatch):
    class Denied(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNAUTHENTICATED

        def details(self):
            return "Unauthorized"

    class Stub:
        def Recognize(self, request, metadata, timeout):  # noqa: N802 (gRPC naming)
            assert request.config.language_code == "multi" and request.audio[:4] == b"RIFF" and timeout == nvidia.ASR_TIMEOUT_S
            raise Denied()

    class Service:
        stub = Stub()

        class auth:  # noqa: N801
            @staticmethod
            def get_auth_metadata():
                return [("authorization", "Bearer nvapi-x")]

    monkeypatch.setattr(nvidia, "_service", lambda key, model: Service())
    with pytest.raises(nvidia.NvidiaError, match="rejected the API key"):
        nvidia._recognize("nvapi-x", _wav(), "multi", nvidia.ASR_MODEL)


def test_nvidia_hears_and_thinks(client, admin, device, nv, asr):
    """Speech → NVIDIA Whisper → Nemotron (tool round, OpenAI shape) → reply in Spanish."""
    seen = []

    def chat(request):
        assert request.headers["authorization"] == "Bearer nvapi-test-key"
        payload = json.loads(request.read())
        seen.append(payload)
        assert payload["model"] == nvidia.DEFAULT_MODEL
        if len(seen) == 1:
            return _reply(calls=[{"id": "c1", "type": "function", "function": {"name": "set_timer", "arguments": "{\"seconds\": 300, \"label\": \"pasta\"}"}}])
        assert [m for m in payload["messages"] if m["role"] == "tool"][0]["tool_call_id"] == "c1"
        return _reply("<think>user wants a timer</think>Listo, cinco minutos.")

    with respx.mock:
        respx.post(NV_CHAT).mock(side_effect=chat)
        respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=_wav()))
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", _wav(), "audio/wav")},
                        headers={"Authorization": f"Bearer {device['token']}"})
    body = r.json()
    assert r.status_code == 200, r.text
    assert asr.calls == [("nvapi-test-key", b"RIFF", "multi")]
    assert body["transcript"] == "pon música de salsa en la sala" and body["language"] == "es"
    assert body["reply"] == "Listo, cinco minutos." and body["actions"][0]["tool"] == "set_timer"


def test_failing_recogniser_hands_over_to_gemini(client, admin, device, nv, asr):
    _save_gemini(client, admin)
    asr.error = nvidia.NvidiaError("NVIDIA speech recognition failed (UNAVAILABLE)")

    def heard(request):
        payload = json.loads(request.read())
        audio = payload["contents"][0]["parts"][1]["inline_data"]
        assert audio["mime_type"] == "audio/wav" and base64.b64decode(audio["data"])[:4] == b"RIFF"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "next song please"}]}}]})

    with respx.mock:
        stt = respx.post(f"{gemini.GEMINI_API}/models/{gemini.STT_MODEL}:generateContent").mock(side_effect=heard)
        whisper = respx.post("http://voice.test/stt").mock(return_value=httpx.Response(200, json={"text": "wrong", "language": "en"}))
        respx.post(NV_CHAT).mock(return_value=_reply("Skipping."))
        respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=_wav()))
        r = client.post(f"/api/assistant/{device['id']}/utterance", files={"file": ("speech.wav", _wav(), "audio/wav")},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert stt.called and not whisper.called
    assert r.json()["transcript"] == "next song please" and r.json()["language"] == "en"


def test_failing_brain_hands_over_to_gemini(client, admin, device, nv):
    _save_gemini(client, admin)
    with respx.mock:
        respx.post(NV_CHAT).mock(return_value=httpx.Response(503, json={"detail": "busy"}))
        gm = respx.post(GM_CHAT).mock(return_value=_gm_reply({"text": "Son las cinco."}))
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué hora es?", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert r.json()["ok"] is True and r.json()["reply"] == "Son las cinco."
    assert gm.calls.last.request.headers["x-goog-api-key"] == "gm-key"
    body = json.loads(gm.calls.last.request.read())
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert "Son las cinco" not in json.dumps(body) and body["systemInstruction"]["parts"][0]["text"]


def test_gemini_reasons_and_keeps_its_thoughts_across_tools(client, admin, device, nv):
    """Gemini is the brain, called natively: it thinks, calls a tool, and gets its thought signature back."""
    _save_gemini(client, admin)
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "gemini", "gemini_reasoning": "high"}}, headers=admin)
    bodies = []

    def chat(request):
        bodies.append(json.loads(request.read()))
        if len(bodies) == 1:
            return _gm_reply({"text": "thinking...", "thought": True},
                             {"functionCall": {"name": "get_time", "args": {}}, "thoughtSignature": "sig-1"})
        return _gm_reply({"text": "Son las cinco."})

    with respx.mock:
        respx.post(GM_CHAT).mock(side_effect=chat)
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué hora es?", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "nvidia", "gemini_reasoning": "low"}}, headers=admin)
    assert r.json()["ok"] is True and "thinking" not in r.json()["reply"]
    assert bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "high"}
    assert any(d["name"] == "get_time" for d in bodies[0]["tools"][0]["functionDeclarations"])
    model_turn, tool_turn = bodies[-1]["contents"][-2:]
    assert model_turn["role"] == "model" and model_turn["parts"][0]["thoughtSignature"] == "sig-1"
    assert tool_turn["parts"][0]["functionResponse"]["name"] == "get_time"


def test_brain_is_not_retried_after_an_action(client, admin, device, nv):
    """A tool already ran: asking another model could run it twice."""
    _save_gemini(client, admin)
    rounds = []

    def chat(request):
        rounds.append(1)
        if len(rounds) == 1:
            return _reply(calls=[{"id": "c1", "type": "function", "function": {"name": "set_timer", "arguments": "{\"seconds\": 60, \"label\": \"eggs\"}"}}])
        return httpx.Response(500, json={"detail": "boom"})

    with respx.mock:
        respx.post(NV_CHAT).mock(side_effect=chat)
        gm = respx.post(GM_CHAT).mock(return_value=_gm_reply({"text": "again"}))
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "timer one minute", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert r.json()["ok"] is False and not gm.called and r.json()["actions"][0]["tool"] == "set_timer"


def test_stt_test_times_the_recogniser(client, admin, nv, asr):
    asr.text = "Oye, pon música de salsa en la sala y sube un poco el volumen."
    with respx.mock:
        respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=_wav()))
        r = client.post("/api/admin/integrations/stt/test", json={"language": "es"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "nvidia" and r.json()["text"] == asr.text and r.json()["latency_ms"] >= 0


def test_nvidia_models_fastest_first(client, admin, nv):
    ids = ["nvidia/nv-embedqa-e5-v5", "google/gemma-3-4b-it", "thinkingmachines/inkling-2-mini", nvidia.DEFAULT_MODEL, "nvidia/llama-3.1-nemoguard-8b-topic-control"]
    with respx.mock:
        respx.get(f"{nvidia.NVIDIA_URL}/models").mock(return_value=httpx.Response(200, json={"data": [{"id": i} for i in ids]}))
        r = client.get("/api/admin/integrations/nvidia/models", headers=admin)
    assert r.json()["models"] == [nvidia.DEFAULT_MODEL, "thinkingmachines/inkling-2-mini", "google/gemma-3-4b-it"]
    assert r.json()["recommended"] == nvidia.DEFAULT_MODEL


# --- Gemini ------------------------------------------------------------------------

@respx.mock
def test_gemini_key_rejected(client, admin):
    respx.get(f"{gemini.GEMINI_API}/models").mock(return_value=httpx.Response(400, json={"error": {
        "code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}))
    r = client.put("/api/admin/integrations/gemini/key", json={"value": "bad"}, headers=admin)
    assert r.status_code == 400 and "rejected the API key" in r.json()["detail"]


def test_gemini_speaks_with_the_voice_of_the_language(client, admin, nv):
    _save_gemini(client, admin)
    client.patch("/api/admin/settings", json={"voice": {"tts_provider": "gemini", "gemini_voice_es": "Orus"}}, headers=admin)
    pcm = b"\x01\x00" * 2400

    def tts(request):
        payload = json.loads(request.read())
        assert payload["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Orus"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(pcm).decode()}}]}}]})

    with respx.mock:
        respx.post(f"{gemini.GEMINI_API}/models/{gemini.TTS_MODEL}:generateContent").mock(side_effect=tts)
        r = client.post("/api/admin/integrations/tts/test", json={"text": "Hola", "language": "es"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "gemini"
    wav = client.get(r.json()["audio_url"], headers=admin).content
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 24000 and w.getnframes() == 2400
    voices = client.get("/api/admin/integrations/tts/voices", params={"provider": "gemini", "q": "warm"}, headers=admin).json()
    assert [v["id"] for v in voices] == ["Sulafat"]


def test_gemini_models_for_the_assistant(client, admin, nv):
    _save_gemini(client, admin)
    with respx.mock:
        respx.get(f"{gemini.GEMINI_API}/models").mock(return_value=httpx.Response(200, json=GM_MODELS))
        r = client.get("/api/admin/integrations/gemini/models", headers=admin)
    assert r.json()["models"] == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert r.json()["recommended"] == "gemini-3.5-flash-lite" and r.json()["tts_models"] == ["gemini-3.8-flash-lite-tts"]


def test_reasoning_is_not_spoken():
    assert _strip_markup("<think>\nplan\n</think>\n**Hola**") == "Hola"
    assert _strip_markup("Hola <think>never closed") == "Hola"


def test_magpie_voice_names_follow_the_reply_language():
    assert nvidia.tts_voice("", "es") == ("Magpie-Multilingual.ES-US.Diego", "es-US")
    assert nvidia.tts_voice("", "en") == ("Magpie-Multilingual.EN-US.Leo", "en-US")
    assert nvidia.tts_voice("Aria.Calm", "es") == ("Magpie-Multilingual.ES-US.Aria.Calm", "es-US")
    assert nvidia.tts_voice("EN-US.Ray", "es") == ("Magpie-Multilingual.ES-US.Ray", "es-US")
    assert {v["id"] for v in nvidia.voices()} >= {"Leo", "Diego", "Aria"}


def test_nvidia_voice_speaks_replies_and_falls_back_to_piper(client, admin, device, nv, monkeypatch):
    spoken = []

    async def speak(key, text, speaker, language):
        spoken.append((key, text, speaker, language))
        if text == "fail":
            raise nvidia.NvidiaError("NVIDIA voice failed (UNAVAILABLE)")
        return _wav(44100)

    monkeypatch.setattr(nvidia, "speak", speak)
    client.patch("/api/admin/settings", json={"voice": {"tts_provider": "nvidia", "nvidia_voice_es": "Isabela"}}, headers=admin)
    try:
        r = client.post("/api/admin/integrations/tts/test", json={"text": "Hola, señor.", "language": "es"}, headers=admin)
        assert r.json()["provider"] == "nvidia" and spoken[-1] == ("nvapi-test-key", "Hola, señor.", "Isabela", "es")
        r = client.post("/api/admin/integrations/tts/test", json={"text": "Hi.", "language": "en", "provider": "nvidia", "voice": "Ray"}, headers=admin)
        assert r.json()["provider"] == "nvidia" and spoken[-1][2:] == ("Ray", "en")
        voices = client.get("/api/admin/integrations/tts/voices?provider=nvidia&q=female", headers=admin).json()
        assert voices and all("female" in v["description"] for v in voices)

        with respx.mock:
            piper = respx.post("http://voice.test/tts").mock(return_value=httpx.Response(200, content=_wav()))
            r = client.post("/api/admin/integrations/tts/test", json={"text": "fail", "language": "en"}, headers=admin)
        assert piper.called and r.json()["provider"] == "piper"
    finally:
        client.patch("/api/admin/settings", json={"voice": {"tts_provider": "elevenlabs", "nvidia_voice_es": ""}}, headers=admin)
