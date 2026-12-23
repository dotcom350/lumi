"""Live conversation: the display's socket is relayed to a (fake) Gemini Live session."""

import asyncio
import base64
import json
import threading

import httpx
import respx
import websockets

from app.services import gemini, gemini_live


class FakeGeminiLive:
    """Answers like Gemini Live: hears audio, calls get_time, then speaks."""

    def __init__(self):
        self.setup = None
        self.audio = 0
        self.tool_response = None
        self.loop = asyncio.new_event_loop()
        self.port = 0
        ready = threading.Event()

        async def serve():
            server = await websockets.serve(self.handle, "127.0.0.1", 0)
            self.port = server.sockets[0].getsockname()[1]
            ready.set()
            await asyncio.Future()

        threading.Thread(target=lambda: self.loop.run_until_complete(serve()), daemon=True).start()
        ready.wait(5)

    async def handle(self, ws):
        self.headers = dict(ws.request.headers)
        self.setup = json.loads(await ws.recv())["setup"]
        await ws.send(json.dumps({"setupComplete": {}}))
        async for raw in ws:
            m = json.loads(raw)
            if "realtimeInput" in m:
                self.audio += 1
                if self.audio == 2:
                    await ws.send(json.dumps({"serverContent": {"inputTranscription": {"text": "¿Qué hora es?"}}}))
                    await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "c1", "name": "get_time", "args": {}}]}}))
            elif "toolResponse" in m:
                self.tool_response = m["toolResponse"]
                pcm = base64.b64encode(b"\x01\x00" * 480).decode()
                await ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": pcm}}]}}}))
                await ws.send(json.dumps({"serverContent": {"outputTranscription": {"text": "Son las cinco."}}}))
                await ws.send(json.dumps({"serverContent": {"turnComplete": True}}))


def test_live_conversation_streams_both_ways_and_runs_tools(client, admin, device, monkeypatch):
    with respx.mock:
        respx.get(f"{gemini.GEMINI_API}/models").mock(return_value=httpx.Response(200, json={"models": [{"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]}]}))
        assert client.put("/api/admin/integrations/gemini/key", json={"value": "gm-key"}, headers=admin).status_code == 200
    fake = FakeGeminiLive()
    monkeypatch.setattr(gemini_live, "LIVE_URL", f"ws://127.0.0.1:{fake.port}")
    client.patch("/api/admin/settings", json={"voice": {"end_silence_ms": 1500}}, headers=admin)
    try:
        with client.websocket_connect(f"/ws/assistant/live?token={device['token']}") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(b"\x00\x00" * 1280)
            ws.send_bytes(b"\x00\x00" * 1280)
            got, audio = [], b""
            while True:
                msg = ws.receive()
                if msg.get("bytes"):
                    audio += msg["bytes"]
                    continue
                got.append(json.loads(msg["text"]))
                if got[-1]["type"] == "turn_complete":
                    break
            ws.send_text(json.dumps({"type": "end"}))
    finally:
        client.put("/api/admin/integrations/gemini/key", json={"value": ""}, headers=admin)
        client.patch("/api/admin/settings", json={"voice": {"end_silence_ms": 1300}}, headers=admin)

    assert fake.headers["x-goog-api-key"] == "gm-key"  # the key stays on the server
    setup = fake.setup
    assert setup["model"] == f"models/{gemini_live.LIVE_MODEL}"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert "thinkingConfig" not in setup["generationConfig"]  # it breaks tool calls in Gemini Live
    assert setup["realtimeInputConfig"]["automaticActivityDetection"]["silenceDurationMs"] == 1500
    assert any(d["name"] == "play_music" for d in setup["tools"][0]["functionDeclarations"])
    assert fake.tool_response["functionResponses"][0]["id"] == "c1"
    assert fake.tool_response["functionResponses"][0]["response"]["ok"] is True
    assert audio == b"\x01\x00" * 480
    types = [m["type"] for m in got]
    assert {"type": "heard", "text": "¿Qué hora es?"} in got and {"type": "action", "tool": "get_time", "args": {}, "ok": True} in got
    assert types.index("said") < types.index("turn_complete")


def test_live_without_key_says_so(client, device):
    with client.websocket_connect(f"/ws/assistant/live?token={device['token']}") as ws:
        msg = ws.receive_json()
    assert msg["type"] == "error" and "key" in msg["message"]
