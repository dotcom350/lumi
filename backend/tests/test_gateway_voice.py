"""OmniRoute (OpenAI-compatible gateway) brain, Fish Audio voices per language, the
automatic voice choice, the HLS playlist rewrite and the real sound levels. The
network is mocked by respx; the levels run the real ffmpeg."""

import asyncio
import base64
import json

import httpx
import pytest
import respx

from app.services import openai_compat
from app.services.levels import BANDS, FPS, LevelTracks
from app.services.speech import auto_voice
from app.services.streams import _rewrite_playlist

OMNI = "http://omni.test/v1"
FISH = "https://api.fish.audio"
MODELS = {"data": [{"id": "gpt-4o"}, {"id": "claude-haiku-4-5"}, {"id": "claude-sonnet-4-5-thinking"}, {"id": "claude-sonnet-4-5"}, {"id": "gemini-2.5-pro"}]}


# --- OmniRoute -------------------------------------------------------------------

def test_rank_prefers_newest_claude_sonnet():
    ids = ["gpt-4o", "claude-3-5-sonnet-20241022", "claude-haiku-4-5", "claude-opus-4-5-20251101", "claude-sonnet-4-5", "claude-sonnet-4-5-thinking", "gemini-2.5-pro"]
    ranked = openai_compat.rank_models(ids)
    assert ranked[0] == "claude-sonnet-4-5"
    assert ranked.index("claude-sonnet-4-5-thinking") > ranked.index("claude-sonnet-4-5")
    assert ranked.index("claude-3-5-sonnet-20241022") > ranked.index("claude-haiku-4-5")
    assert ranked[-2:] == ["gemini-2.5-pro", "gpt-4o"]  # the rest after every Claude model
    assert openai_compat.best_model(["gpt-4o"]) == "gpt-4o" and openai_compat.best_model([]) is None


@pytest.fixture()
def omni(client, admin):
    with respx.mock:
        respx.get(f"{OMNI}/models").mock(return_value=httpx.Response(200, json=MODELS))
        r = client.put("/api/admin/integrations/omniroute/key", json={"value": "omni-key", "url": OMNI}, headers=admin)
        assert r.status_code == 200, r.text
    r = client.patch("/api/admin/settings", json={"voice": {"llm_provider": "omniroute", "omniroute_url": OMNI, "omniroute_model": ""}}, headers=admin)
    assert r.status_code == 200, r.text
    yield
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "omniroute_url": "", "omniroute_model": ""}}, headers=admin)
    client.put("/api/admin/integrations/omniroute/key", json={"value": ""}, headers=admin)


@respx.mock
def test_omniroute_key_rejected(client, admin):
    respx.get(f"{OMNI}/models").mock(return_value=httpx.Response(401, json={"error": {"message": "Invalid API key"}}))
    r = client.put("/api/admin/integrations/omniroute/key", json={"value": "nope", "url": OMNI}, headers=admin)
    assert r.status_code == 400 and "rejected" in r.json()["detail"] and "Invalid API key" in r.json()["detail"]
    assert client.get("/api/admin/integrations", headers=admin).json()["omniroute"]["has_key"] is False


def test_omniroute_key_pasted_with_prefix_is_cleaned(client, admin):
    seen = []
    with respx.mock:
        def models(request):
            seen.append(request.headers["authorization"])
            return httpx.Response(200, json=MODELS)
        respx.get(f"{OMNI}/models").mock(side_effect=models)
        r = client.put("/api/admin/integrations/omniroute/key", json={"value": ' "Bearer sk-abc\n123" ', "url": OMNI}, headers=admin)
    assert r.status_code == 200, r.text
    assert seen == ["Bearer sk-abc123"]
    client.put("/api/admin/integrations/omniroute/key", json={"value": ""}, headers=admin)


def test_omniroute_models_claude_first(client, admin, omni):
    with respx.mock:
        respx.get(f"{OMNI}/models").mock(return_value=httpx.Response(200, json=MODELS))
        r = client.get("/api/admin/integrations/omniroute/models", headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recommended"] == "claude-sonnet-4-5"
    assert body["models"][:3] == ["claude-sonnet-4-5", "claude-sonnet-4-5-thinking", "claude-haiku-4-5"]
    status = client.get("/api/admin/integrations", headers=admin).json()["omniroute"]
    assert status["has_key"] is True and status["url"] == OMNI and status["llm"] == "omniroute"


def test_omniroute_brain_runs_tools_with_the_best_claude(client, admin, device, omni):
    seen = []

    def chat(request):
        assert request.headers["authorization"] == "Bearer omni-key"
        payload = json.loads(request.read())
        seen.append(payload)
        assert payload["model"] == "claude-sonnet-4-5"
        if len(seen) == 1:
            assert payload["tools"]
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_9", "type": "function", "function": {"name": "set_timer", "arguments": "{\"seconds\": 120, \"label\": \"eggs\"}"}}]}}]})
        tool = [m for m in payload["messages"] if m["role"] == "tool"]
        assert tool and tool[0]["tool_call_id"] == "call_9"
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Two minutes, starting now."}}]})

    with respx.mock:
        respx.get(f"{OMNI}/models").mock(return_value=httpx.Response(200, json=MODELS))
        respx.post(f"{OMNI}/chat/completions").mock(side_effect=chat)
        auth = {"Authorization": f"Bearer {device['token']}"}
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "egg timer two minutes", "speak": False}, headers=auth)
        assert r.status_code == 200, r.text
        assert r.json()["reply"] == "Two minutes, starting now." and r.json()["actions"][0]["tool"] == "set_timer"

        # A chosen model wins over the automatic pick; the admin test reports OmniRoute.
        client.patch("/api/admin/settings", json={"voice": {"omniroute_model": "gpt-4o"}}, headers=admin)
        respx.post(f"{OMNI}/chat/completions").mock(return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Hello!"}}]}))
        r = client.post("/api/admin/integrations/ai/test", json={"language": "en"}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "omniroute" and r.json()["model"] == "gpt-4o"


def test_omniroute_down_gives_graceful_reply(client, device, omni):
    with respx.mock:
        respx.get(f"{OMNI}/models").mock(return_value=httpx.Response(200, json=MODELS))
        respx.post(f"{OMNI}/chat/completions").mock(return_value=httpx.Response(502, json={"error": {"message": "upstream down"}}))
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué hora es?", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False


# --- Fish Audio ------------------------------------------------------------------

@pytest.fixture()
def fish(client, admin):
    with respx.mock:
        respx.get(f"{FISH}/apikey/self").mock(return_value=httpx.Response(200, json={"credit": 1}))
        r = client.put("/api/admin/integrations/fishaudio/key", json={"value": "fish-key"}, headers=admin)
        assert r.status_code == 200, r.text
    voice = {"tts_provider": "fishaudio", "fish_voice_en": "voice-en", "fish_voice_es": "voice-es", "fish_model": "s3-pro"}
    assert client.patch("/api/admin/settings", json={"voice": voice}, headers=admin).status_code == 200
    yield
    client.patch("/api/admin/settings", json={"voice": {"tts_provider": "elevenlabs", "fish_voice_en": "", "fish_voice_es": ""}}, headers=admin)
    client.put("/api/admin/integrations/fishaudio/key", json={"value": ""}, headers=admin)


@respx.mock
def test_fish_key_rejected(client, admin):
    respx.get(f"{FISH}/apikey/self").mock(return_value=httpx.Response(401))
    r = client.put("/api/admin/integrations/fishaudio/key", json={"value": "bad"}, headers=admin)
    assert r.status_code == 400
    assert client.get("/api/admin/integrations", headers=admin).json()["fishaudio"]["has_key"] is False


def test_fish_speaks_with_the_voice_of_the_language(client, admin, fish):
    calls = []

    def tts(request):
        body = json.loads(request.read())
        calls.append((request.headers["model"], body))
        assert request.headers["authorization"] == "Bearer fish-key" and body["format"] == "pcm"
        if len(calls) == 3:
            return httpx.Response(402, json={"message": "no credit"})
        return httpx.Response(200, content=b"\x00\x01" * 2400)

    with respx.mock:
        respx.post(f"{FISH}/v1/tts").mock(side_effect=tts)
        for lang, text in (("es", "Hola"), ("en", "Hello"), ("en", "Out of credit")):
            r = client.post("/api/admin/integrations/tts/test", json={"text": text, "language": lang}, headers=admin)
            assert r.status_code == 200, r.text
            assert r.json()["provider"] == "fishaudio"
        clip = client.get(r.json()["audio_url"], headers=admin)
    assert [(m, b["reference_id"], b["language"]) for m, b in calls] == [
        ("s3-pro", "voice-es", "es"), ("s3-pro", "voice-en", "en"), ("s3-pro", "voice-en", "en"), ("s3-pro-free", "voice-en", "en")]
    assert clip.status_code == 200 and clip.content[:4] == b"RIFF"


def test_fish_preview_overrides_the_voice(client, admin, fish):
    with respx.mock:
        route = respx.post(f"{FISH}/v1/tts").mock(return_value=httpx.Response(200, content=b"\x00\x00" * 100))
        r = client.post("/api/admin/integrations/tts/test", json={"text": "Hi", "language": "en", "provider": "fishaudio", "voice": "other-voice"}, headers=admin)
    assert r.status_code == 200 and json.loads(route.calls[0].request.read())["reference_id"] == "other-voice"


def test_fish_voice_library(client, admin, fish):
    items = {"items": [
        {"_id": "m1", "title": "Calm Butler", "languages": ["en"], "task_count": 900, "author": {"nickname": "ana"},
         "samples": [{"audio": "task/sample.mp3"}], "cover_image": "coverimage/m1"},
        {"title": "no id, skipped"},
    ]}
    with respx.mock:
        route = respx.get(f"{FISH}/model").mock(return_value=httpx.Response(200, json=items))
        r = client.get("/api/admin/integrations/tts/voices", params={"provider": "fishaudio", "q": "butler", "language": "en"}, headers=admin)
    assert r.status_code == 200, r.text
    params = route.calls[0].request.url.params
    assert params["title"] == "butler" and params["language"] == "en" and params["self"] == "false"
    [voice] = r.json()
    assert voice["id"] == "m1" and voice["name"] == "Calm Butler" and voice["author"] == "ana" and voice["uses"] == 900
    assert voice["preview_url"].startswith("https://") and voice["preview_url"].endswith("task/sample.mp3")


def test_elevenlabs_key_limited_to_speech(client, admin):
    """A key without "voices_read" is accepted and speaks with the default voice."""
    denied = httpx.Response(401, json={"detail": {"type": "authentication_error", "code": "unauthorized",
                                                  "message": "The API key you used is missing the permission voices_read to execute this operation."}})
    with respx.mock:
        respx.get("https://api.elevenlabs.io/v1/voices").mock(return_value=denied)
        respx.get("https://api.elevenlabs.io/v2/voices").mock(return_value=denied)
        tts = respx.post(url__regex=r"https://api\.elevenlabs\.io/v1/text-to-speech/.*").mock(return_value=httpx.Response(200, content=b"\x00\x00" * 200))
        r = client.put("/api/admin/integrations/elevenlabs/key", json={"value": "sk_limited"}, headers=admin)
        assert r.status_code == 200 and r.json()["limited"] is True
        client.patch("/api/admin/settings", json={"voice": {"tts_provider": "elevenlabs", "elevenlabs_voice_en": "", "elevenlabs_voice_es": "", "elevenlabs_voice_id": ""}}, headers=admin)
        r = client.post("/api/admin/integrations/tts/test", json={"text": "Hello", "language": "en"}, headers=admin)
        assert r.status_code == 200 and r.json()["provider"] == "elevenlabs"
        assert "onwK4e9ZLuTAKqWW03F9" in str(tts.calls[0].request.url)
        r = client.get("/api/admin/integrations/tts/voices", params={"provider": "elevenlabs"}, headers=admin)
        assert r.status_code == 403 and "Voices: Read" in r.json()["detail"]
    with respx.mock:
        respx.get("https://api.elevenlabs.io/v1/voices").mock(return_value=httpx.Response(401, json={"detail": {"message": "Invalid API key"}}))
        r = client.put("/api/admin/integrations/elevenlabs/key", json={"value": "sk_bad"}, headers=admin)
        assert r.status_code == 400
    client.put("/api/admin/integrations/elevenlabs/key", json={"value": ""}, headers=admin)


def test_auto_voice_by_language():
    voices = [
        {"id": "us", "gender": "female", "accent": "american", "languages": ["en"]},
        {"id": "uk", "gender": "male", "accent": "british", "languages": ["en"]},
        {"id": "mx", "gender": "male", "accent": "mexican", "languages": ["es", "en"]},
    ]
    assert auto_voice(voices, "en") == "uk"
    assert auto_voice(voices, "es") == "mx"
    assert auto_voice([{"id": "only", "gender": "", "accent": "", "languages": []}], "es") == "only"
    assert auto_voice([], "en") is None


# --- HLS and levels --------------------------------------------------------------

def test_hls_playlist_rewrite():
    src = "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:4.0,\nseg_00000.ts\n#EXTINF:4.0,\nseg_00001.ts\n"
    out = _rewrite_playlist(src, "abc123").splitlines()
    assert out[:2] == ["#EXTM3U", "#EXT-X-START:TIME-OFFSET=0"]
    assert "/api/hls/abc123/seg_00000.ts" in out and "/api/hls/abc123/seg_00001.ts" in out
    assert "seg_00000.ts" not in out


def test_levels_follow_the_music():
    """A 1 kHz tone then a 125 Hz tone: each band rises only while its note plays.
    Levels are served progressively; reading on from where the last read ended."""
    src = ["-f", "lavfi", "-i", "aevalsrc=if(lt(t\\,30)\\,sin(2*PI*1000*t)\\,sin(2*PI*125*t)):s=16000:d=60"]

    async def source():
        async def nothing():
            return None
        return src, (), nothing

    async def read_all():
        tracks = LevelTracks()
        data, start, reads = b"", 0, 0
        while True:
            r = await tracks.read("test", start, source)
            reads += 1
            assert r["fps"] == FPS and r["bands"] == BANDS and r["start"] == start
            data += base64.b64decode(r["data"])
            start = r["frames"]
            if r["done"]:
                return data, r["frames"], reads

    data, frames, reads = asyncio.run(read_all())
    assert abs(frames - 60 * FPS) <= 3 and len(data) == frames * BANDS

    def mean(band, a, b):
        return sum(data[k * BANDS + band] for k in range(int(a * FPS), int(b * FPS))) / ((b - a) * FPS)

    k1000, k125 = 4, 1
    assert mean(k1000, 5, 25) > mean(k1000, 35, 55) + 60
    assert mean(k125, 35, 55) > mean(k125, 5, 25) + 60
    assert mean(k1000, 5, 25) > 200 and mean(k125, 35, 55) > 200
