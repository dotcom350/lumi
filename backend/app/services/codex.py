"""Local PKCE login and Responses/transcription transport for Lumi."""
import asyncio
import hashlib
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet

from . import chatgpt
from .chatgpt import ChatGPTError, _b64url, _claims

CLIENT = "app_EMoamEEZ73f0CkXaXp7hrann"
REDIRECT = "http://localhost:1455/auth/callback"
TOKEN = "https://auth.openai.com/oauth/token"
BASE = "https://chatgpt.com/backend-api"
SESSION = "codex_session"
API_KEY = "openai_api_key"
LOGIN = "Inicia sesión de nuevo con ChatGPT."
PROVIDERS = ("codex", "openai", "auto")
_lock = asyncio.Lock()
_listener = None
_error = ""


def _cipher(create=False):
    """Keep only a small wrapping key in the OS credential manager (Windows size limit)."""
    try:
        path = Path("/run/secrets/lumi_codex")
        if path.exists():
            return Fernet(path.read_bytes().strip())
        import keyring
        backend = keyring.get_keyring()
        if type(backend).__module__ not in {
            "keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.SecretService"
        }:
            raise ValueError()
        key = backend.get_password("Lumi", "codex")
        if not key and create:
            key = Fernet.generate_key().decode()
            backend.set_password("Lumi", "codex", key)
        return Fernet(key)
    except Exception:
        raise ChatGPTError("Desbloquea el llavero del sistema o configura el secreto lumi_codex.") from None


async def load(store):
    raw = await store.get_secret(SESSION)
    if raw:
        cipher = await asyncio.to_thread(_cipher)
        try:
            return json.loads(cipher.decrypt(raw.encode()))
        except Exception:
            raise ChatGPTError(LOGIN) from None


async def status(store):
    async with _lock:
        return await _status(store)


async def _status(store):
    try:
        s = await load(store) or {}
    except ChatGPTError as exc:
        return {"error": str(exc), "connected": False}
    return {"connected": bool(s), "email": s.get("email"), "plan": s.get("plan"),
            "pending": _listener is not None, "error": _error, "has_key": await store.has_secret(API_KEY)}


async def exchange(store, old=None, **params):
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(TOKEN, data={"client_id": CLIENT, **params})
    if response.status_code != 200:
        raise ChatGPTError("No se pudo obtener la sesión de ChatGPT.")
    data = response.json()
    old = old or {}
    claims = [_claims(data.get(k)) for k in ("id_token", "access_token")]
    def claim(name):
        for payload in claims:
            value = (payload.get("https://api.openai.com/auth") or {}).get(name)
            if value:
                return value
    session = dict(access=data["access_token"], refresh=data.get("refresh_token") or old.get("refresh"),
                   expiresAt=time.time() + int(data.get("expires_in") or 3600),
                   accountId=claim("chatgpt_account_id") or old.get("accountId"),
                   plan=claim("chatgpt_plan_type") or old.get("plan"),
                   email=next((c["email"] for c in claims if c.get("email")), old.get("email")))
    if not all(session[k] for k in ("accountId", "refresh", "access")):
        raise ChatGPTError("Sesión de ChatGPT incompleta.")
    cipher = await asyncio.to_thread(_cipher, True)
    await store.set_secret(SESSION, cipher.encrypt(json.dumps(session).encode()).decode())
    return session


async def logout(store):
    global _listener, _error
    async with _lock:
        if _listener:
            _listener.close()
        _listener, _error = None, ""
        await store.set_secret(SESSION, None)


async def start(store):
    global _listener, _error
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)

    def stop(error):
        global _listener, _error
        if _listener is server:
            server.close()
            timer.cancel()
            _listener, _error = None, error

    async def callback(reader, writer):
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            method, target, _ = request.split(b"\r\n", 1)[0].decode("ascii").split()
            url = urlsplit(target)
            q = parse_qs(url.query)
            code, message = 400, "Solicitud inválida."
            async with _lock:
                if (method == "GET" and url.path == "/auth/callback" and q.get("state") == [state]
                        and _listener is server):
                    stop("")
                    try:
                        if "error" in q:
                            raise ChatGPTError((q.get("error_description") or q["error"])[0][:200])
                        if len(q.get("code", [])) != 1:
                            raise ChatGPTError("Falta el código de autorización.")
                        await exchange(store, grant_type="authorization_code", code=q["code"][0],
                                       code_verifier=verifier, redirect_uri=REDIRECT)
                        code, message = 200, "Sesión iniciada."
                    except Exception as exc:
                        global _error
                        _error = str(exc) if isinstance(exc, ChatGPTError) else "Error de conexión con ChatGPT."
                        message = "No se pudo iniciar sesión. Consulta Lumi."
            writer.write((f"HTTP/1.1 {code} Result\r\nContent-Type: text/html; charset=utf-8\r\n"
                          "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
                          f"<p>{message} Ya puedes cerrar esta pestaña.</p>").encode())
            await writer.drain()
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            pass
        finally:
            writer.close()

    async with _lock:
        try:
            server = await asyncio.start_server(callback, os.getenv("LUMI_CALLBACK_BIND", "127.0.0.1"), 1455)
        except OSError:
            raise ChatGPTError("Puerto 1455 ocupado o no disponible.") from None
        _listener, _error = server, ""
        timer = asyncio.get_running_loop().call_later(300, stop, "Tiempo de inicio de sesión agotado.")
    params = dict(response_type="code", client_id=CLIENT, redirect_uri=REDIRECT,
                  scope="openid profile email offline_access", state=state,
                  code_challenge=_b64url(hashlib.sha256(verifier.encode()).digest()),
                  code_challenge_method="S256", id_token_add_organizations="true",
                  codex_cli_simplified_flow="true", originator="codex_cli_rs")
    return {"authorize_url": "https://auth.openai.com/oauth/authorize?" + urlencode(params, quote_via=quote)}


async def request(store, provider, send):
    async with _lock:
        session = await load(store) if provider != "openai" else None
    if not session:
        if provider == "codex":
            raise ChatGPTError(LOGIN)
        key = await store.get_secret(API_KEY)
        if not key:
            raise ChatGPTError("Inicia sesión o configura la clave de OpenAI.")
        return await send(chatgpt.API, {"Authorization": f"Bearer {key}"})
    for attempt in range(2):
        async with _lock:
            current = await load(store)
            if not current or current["accountId"] != session["accountId"]:
                raise ChatGPTError(LOGIN)
            if current["expiresAt"] < time.time() + 300 or (attempt and current["access"] == session["access"]):
                try:
                    current = await exchange(store, current, grant_type="refresh_token",
                                             refresh_token=current["refresh"], scope="openid profile email")
                except Exception:
                    await store.set_secret(SESSION, None)
                    raise ChatGPTError(LOGIN) from None
            session = current
        try:
            return await send(BASE, {"Authorization": "Bearer " + session["access"],
                                     "chatgpt-account-id": session["accountId"], "originator": "codex_cli_rs",
                                     "User-Agent": "Lumi/1.0"})
        except ChatGPTError as exc:
            if exc.status != 401:
                raise
    async with _lock:
        if await load(store) == session:
            await store.set_secret(SESSION, None)
    raise ChatGPTError(LOGIN)


async def respond(store, provider, model, messages, tools, reasoning):
    instructions, items = chatgpt._to_input(messages)
    for item in items:
        if item.get("role") in ("user", "assistant"):
            kind = "input_text" if item["role"] == "user" else "output_text"
            item.update(type="message", content=[{"type": kind, "text": item["content"]}])
    body = dict(model=model, instructions=instructions, input=items, tools=chatgpt._tools(tools, "functions"),
                tool_choice="auto", parallel_tool_calls=False, store=False, stream=True)
    if reasoning != "none":
        body["reasoning"] = {"effort": reasoning}

    async def send(base, headers):
        if base == BASE:
            base += "/codex"
            headers.update({"OpenAI-Beta": "responses=experimental", "session_id": str(uuid.uuid4())})
        return await chatgpt.stream_response(base, headers, body, 60)
    return await request(store, provider, send)


async def transcribe(store, provider, wav):
    async def send(base, headers):
        official = base == chatgpt.API
        async with httpx.AsyncClient(timeout=60) as client:
            res = await client.post(base + ("/audio/transcriptions" if official else "/transcribe"),
                                    headers=headers, files={"file": ("audio.wav", wav, "audio/wav")},
                                    data={"model": "gpt-4o-transcribe"} if official else {})
        if res.is_error:
            raise chatgpt._api_error(res)
        return res.json()["text"]
    return await request(store, provider, send)
