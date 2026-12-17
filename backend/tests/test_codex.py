import asyncio
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.services import codex
from app.services.speech import pcm_to_wav


class Store(dict):
    async def get_secret(self, key):
        return self.get(key)

    async def set_secret(self, key, value):
        self[key] = value

    async def has_secret(self, key):
        return bool(self.get(key))


async def callback(state):
    reader, writer = await asyncio.open_connection("127.0.0.1", 1455)
    writer.write(f"GET /auth/callback?code=test&state={state} HTTP/1.1\r\nHost: localhost:1455\r\n\r\n".encode())
    result = await reader.read()
    writer.close()
    return result


@pytest.mark.asyncio
async def test_login_chat_voice_and_logout(monkeypatch):
    store = Store()
    key = Fernet(Fernet.generate_key())
    monkeypatch.setattr(codex, "_cipher", lambda *args: key)
    url = (await codex.start(store))["authorize_url"]
    query = parse_qs(urlsplit(url).query)
    with pytest.raises(codex.ChatGPTError, match="1455"):
        await codex.start(store)
    assert b"400" in await callback("invalid")
    claims = {"email": "lumi@example.org", "https://api.openai.com/auth": {
        "chatgpt_account_id": "account", "chatgpt_plan_type": "plus"}}
    jwt = "x." + codex._b64url(json.dumps(claims).encode()) + ".x"
    wav = pcm_to_wav(bytes(32000), 16000)
    with respx.mock as mock:
        token = mock.post(codex.TOKEN).mock(side_effect=[
            httpx.Response(200, json=dict(access_token=jwt, refresh_token="secret-refresh")),
            httpx.Response(200, json=dict(access_token="renewed"))])
        assert b"200" in await callback(query["state"][0])
        verifier = parse_qs(token.calls[0].request.content)[b"code_verifier"][0]
        assert codex._b64url(hashlib.sha256(verifier).digest()) == query["code_challenge"][0]
        assert (await codex.status(store))["plan"] == "plus"
        assert "secret-refresh" not in store[codex.SESSION]
        sse = 'data: {"type":"response.output_text.delta","delta":"Hola"}\n\ndata: {"type":"response.completed"}\n\n'
        chat = mock.post(codex.BASE + "/codex/responses").mock(side_effect=[
            httpx.Response(401), httpx.Response(200, text=sse)])
        msg = await codex.respond(store, "auto", "gpt-5", [{"role": "user", "content": "Hola"}], [], "low")
        assert msg["content"] == "Hola"
        assert chat.calls.last.request.headers["authorization"] == "Bearer renewed"
        assert (await codex.load(store))["refresh"] == "secret-refresh"
        audio = mock.post(codex.BASE + "/transcribe").respond(200, json={"text": "Hola"})
        assert await codex.transcribe(store, "auto", wav) == "Hola"
        assert wav in audio.calls.last.request.content
        await codex.logout(store)
        assert not await codex.load(store)
        store[codex.API_KEY] = "test-key"
        official = mock.post(codex.chatgpt.API + "/audio/transcriptions").respond(200, json={"text": "Bien"})
        assert await codex.transcribe(store, "auto", wav) == "Bien"
        assert b"gpt-4o-transcribe" in official.calls.last.request.content
        await asyncio.sleep(0)  # allow the HTTPX stream finalizer to run before loop teardown


@pytest.mark.asyncio
async def test_refresh_lock_and_reauthentication(monkeypatch):
    store = Store()
    key = Fernet(Fernet.generate_key())
    monkeypatch.setattr(codex, "_cipher", lambda *args: key)
    session = dict(access="expired", refresh="old", accountId="id", expiresAt=0)
    store[codex.SESSION] = key.encrypt(json.dumps(session).encode()).decode()

    async def send(base, headers):
        return headers["Authorization"]

    async def rejected(base, headers):
        raise codex.ChatGPTError("Unauthorized", status=401)

    with respx.mock as mock:
        token = mock.post(codex.TOKEN).respond(200, json={"access_token": "new", "refresh_token": "rotated"})
        results = await asyncio.gather(*(codex.request(store, "auto", send) for _ in range(5)))
        assert results == ["Bearer new"] * 5
        assert token.call_count == 1
        assert (await codex.load(store))["refresh"] == "rotated"
        with pytest.raises(codex.ChatGPTError, match="Inicia sesión"):
            await codex.request(store, "auto", rejected)
        assert token.call_count == 2
        assert not await codex.load(store)
        store[codex.SESSION] = key.encrypt(json.dumps(session).encode()).decode()
        token.respond(400, json={"error": "invalid_grant"})
        with pytest.raises(codex.ChatGPTError, match="Inicia sesión"):
            await codex.request(store, "auto", send)
        assert not await codex.load(store)
