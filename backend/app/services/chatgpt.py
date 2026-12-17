"""Sign in with ChatGPT: the assistant's brain on the user's own ChatGPT plan.

OpenAI's "ChatGPT plan usage" for open-source and locally hosted apps
(developers.openai.com/siwc/token-sharing-open-source):

* OAuth 2 + PKCE against auth.openai.com. The first sign-in registers this server
  dynamically (``client_id=dynamic_agent_client``); the callback returns the issued client id,
  which later sign-ins and refreshes use. No client secret or API key.
* The redirect must be the loopback ``http://127.0.0.1:<port>/auth/callback``. A callback on
  127.0.0.1 reaches the computer running the browser, not this server, so the admin pastes the
  address the browser shows after approving and the server finishes the exchange.
* Inference: ``POST https://api.openai.com/v1/responses`` with ``store: false`` and
  ``stream: true``. Audio input and the transcription API are not part of this flow, so speech
  recognition stays on the other engines.
* Access tokens last 1 hour; refresh tokens 30 days and rotate on every refresh.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

log = logging.getLogger("lumi.chatgpt")

SESSION_SECRET = "chatgpt_session"
HOST_SECRET = "chatgpt_host_id"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"
ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
REDIRECT_URI = "http://127.0.0.1:1455/auth/callback"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "Lumi"
USAGE_URL = "https://chatgpt.com/settings/usage"
LOGIN_TTL_S = 900
REAUTH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                 "refresh_token_invalidated", "refresh_token_reused"}


class ChatGPTError(RuntimeError):
    def __init__(self, message: str, code: str = "", param: str = "", status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.param = param
        self.status = status


_pending: dict[str, dict[str, Any]] = {}
_refresh_lock = asyncio.Lock()
_models_cache: tuple[float, list[dict[str, str]]] | None = None
# What this account's route accepts, learned from its 400 answers (see respond()).
_route: dict[str, Any] = {"tools": "functions", "drop": set(), "effort": {}}
# Plan models measured fastest for a voice turn (Dec 2026, Plus plan, median of 4 with Lumi's tools:
# tool round / plain answer). The first one the account lists is the automatic choice.
FAST_MODELS = (
    "gpt-5.6-luna",  # 1.44 s / 1.09 s
    "gpt-6.1-terra",  # 1.64 s / 1.19 s
    "gpt-6.2-sol",  # 1.70 s / 1.24 s
    "gpt-6-luna",  # 1.62 s / 1.87 s
)
_EFFORTS = re.compile(r"Supported values are:? (.+)", re.IGNORECASE)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _claims(jwt: str | None) -> dict[str, Any]:
    """JWT payload without signature check: the ID token comes straight from the token endpoint
    over TLS, which OpenID Connect accepts in place of the signature (Core 1.0, 3.1.3.7)."""
    try:
        payload = (jwt or "").split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


async def _host_id(store: Any) -> str:
    """Stable, opaque id for this server (one host per Lumi install)."""
    host = await store.get_secret(HOST_SECRET)
    if not host:
        host = f"urn:uuid:{uuid.uuid4()}"
        await store.set_secret(HOST_SECRET, host)
    return host


async def load_session(store: Any) -> dict[str, Any] | None:
    raw = await store.get_secret(SESSION_SECRET)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


async def _save(store: Any, session: dict[str, Any] | None) -> None:
    await store.set_secret(SESSION_SECRET, json.dumps(session) if session else None)


# ---------------------------------------------------------------------- sign-in
async def start_login(store: Any) -> dict[str, str]:
    """Authorization URL for the admin's browser (opens chatgpt.com sign-in and consent)."""
    now = time.time()
    for state in [s for s, p in _pending.items() if now - p["created"] > LOGIN_TTL_S]:
        _pending.pop(state, None)
    session = await load_session(store)
    client_id = (session or {}).get("client_id") or DYNAMIC_CLIENT
    verifier = _b64url(secrets.token_bytes(48))
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "resource": API,
        "state": state,
        "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
        "ext_agent_host_id": await _host_id(store),
    }
    if client_id == DYNAMIC_CLIENT:
        params["agent_name_hint"] = AGENT_NAME
    elif session and session.get("id_token"):
        params["id_token_hint"] = session["id_token"]
    _pending[state] = {"verifier": verifier, "nonce": nonce, "client_id": client_id, "created": now}
    return {"authorize_url": f"{AUTHORIZE_URL}?{urlencode(params)}", "redirect_uri": REDIRECT_URI}


def _parse_callback(pasted: str) -> dict[str, str]:
    text = (pasted or "").strip().strip("\"'")
    query = urlparse(text).query if "?" in text else text.lstrip("?")
    values = {k: v[0] for k, v in parse_qs(query).items() if v}
    if "error" in values:
        raise ChatGPTError(f"ChatGPT sign-in was not completed: {values.get('error_description') or values['error']}", values["error"])
    if not values.get("code") or not values.get("state"):
        raise ChatGPTError("Paste the full address the browser shows after you approve (it starts with http://127.0.0.1:1455/auth/callback?code=…)")
    return values


async def finish_login(store: Any, pasted: str) -> dict[str, Any]:
    """Exchange the code from the pasted callback address for the plan tokens."""
    values = _parse_callback(pasted)
    pending = _pending.pop(values["state"], None)
    if not pending or time.time() - pending["created"] > LOGIN_TTL_S:
        raise ChatGPTError("This sign-in link expired or was already used. Start again with “Continue with ChatGPT”.")
    client_id = values.get("client_id") or pending["client_id"]
    if client_id == DYNAMIC_CLIENT:
        raise ChatGPTError("ChatGPT did not finish registering Lumi (no client id in the callback). Start the sign-in again.")
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(TOKEN_URL, data={
            "grant_type": "authorization_code", "client_id": client_id, "code": values["code"],
            "code_verifier": pending["verifier"], "redirect_uri": REDIRECT_URI, "resource": API,
        })
    tokens = _token_response(resp)
    claims = _claims(tokens.get("id_token"))
    if claims.get("nonce") and claims["nonce"] != pending["nonce"]:
        raise ChatGPTError("The sign-in answer did not match this request (nonce). Start again.")
    if claims.get("iss") and claims["iss"] != ISSUER:
        raise ChatGPTError("The sign-in answer came from an unexpected issuer.")
    scope = tokens.get("scope") or values.get("scope") or ""
    if PLAN_SCOPE not in scope.split():
        raise ChatGPTError("You signed in, but did not allow Lumi to use your ChatGPT plan. Start again and allow plan usage.")
    session = _session(client_id, tokens, claims)
    await _save(store, session)
    global _models_cache
    _models_cache = None
    _route.update({"tools": "functions", "drop": set()})
    return status(session)


def _token_response(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code >= 400 or "access_token" not in data:
        err = data.get("error")
        code = str((err.get("code") if isinstance(err, dict) else err) or "")
        desc = data.get("error_description") or (err.get("message") if isinstance(err, dict) else "")
        raise ChatGPTError(f"ChatGPT sign-in failed (HTTP {resp.status_code}{': ' + str(desc or code) if (desc or code) else ''})", code, status=resp.status_code)
    return data


def _session(client_id: str, tokens: dict[str, Any], claims: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    old = old or {}
    return {
        "client_id": client_id,
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token") or old.get("refresh_token"),
        "id_token": tokens.get("id_token") or old.get("id_token"),
        "scope": tokens.get("scope") or old.get("scope", ""),
        "expires_at": time.time() + int(tokens.get("expires_in") or 3600),
        "email": claims.get("email") or old.get("email", ""),
        "name": claims.get("name") or old.get("name", ""),
        "connected_at": old.get("connected_at") or time.time(),
    }


def status(session: dict[str, Any] | None) -> dict[str, Any]:
    if not session:
        return {"connected": False}
    return {"connected": True, "email": session.get("email", ""), "name": session.get("name", ""),
            "plan_usage": PLAN_SCOPE in (session.get("scope") or "").split(), "usage_url": USAGE_URL,
            "connected_at": session.get("connected_at")}


async def access_token(store: Any) -> str | None:
    """A valid access token (refreshed when it is about to expire), or None when signed out."""
    session = await load_session(store)
    if not session:
        return None
    if session.get("expires_at", 0) - time.time() > 300:
        return session["access_token"]
    async with _refresh_lock:  # refresh tokens rotate: one refresh at a time
        session = await load_session(store)
        if not session:
            return None
        if session.get("expires_at", 0) - time.time() > 300:
            return session["access_token"]
        return await _refresh(store, session)


async def _refresh(store: Any, session: dict[str, Any]) -> str:
    if not session.get("refresh_token"):
        await _save(store, None)
        raise ChatGPTError("The ChatGPT session expired. Sign in again under Admin > Integrations.", "token_expired")
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(TOKEN_URL, data={
            "grant_type": "refresh_token", "client_id": session["client_id"],
            "refresh_token": session["refresh_token"], "resource": API,
        })
    try:
        tokens = _token_response(resp)
    except ChatGPTError as exc:
        if exc.code in REAUTH_ERRORS:
            await _save(store, None)
            raise ChatGPTError("The ChatGPT session ended (signed out or disconnected in ChatGPT). Sign in again under Admin > Integrations.", exc.code) from exc
        raise
    fresh = _session(session["client_id"], tokens, _claims(tokens.get("id_token")), old=session)
    await _save(store, fresh)
    return fresh["access_token"]


async def logout(store: Any) -> None:
    session = await load_session(store)
    await _save(store, None)
    global _models_cache
    _models_cache = None
    if session and session.get("refresh_token"):
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                await client.post(REVOKE_URL, data={"token": session["refresh_token"], "token_type_hint": "refresh_token",
                                                    "client_id": session["client_id"]})
        except httpx.HTTPError as exc:  # the local session is gone either way
            log.warning("could not revoke the ChatGPT token: %s", exc)


# ---------------------------------------------------------------------- models
async def list_models(token: str, fresh: bool = False) -> list[dict[str, str]]:
    """The plan's models for this account, in the server's order ({id, name})."""
    global _models_cache
    if _models_cache and not fresh and time.time() - _models_cache[0] < 600:
        return _models_cache[1]
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(f"{API}/models", headers={"Authorization": f"Bearer {token}"})
    if resp.status_code >= 400:
        raise _api_error(resp)
    data = resp.json()
    items = (data.get("models") or data.get("data") or []) if isinstance(data, dict) else data
    models = []
    for m in items:
        if not isinstance(m, dict) or m.get("visibility", "list") != "list":
            continue
        slug = str(m.get("slug") or m.get("id") or "")
        if slug:
            models.append({"id": slug, "name": str(m.get("display_name") or slug)})
    _models_cache = (time.time(), models)
    return models


def pick_model(models: list[dict[str, str]], chosen: str = "") -> str:
    """The chosen model while the plan offers it; else a fast variant (mini, nano…), else the
    fastest measured one, else the first listed."""
    ids = [m["id"] for m in models]
    if chosen and (chosen in ids or not ids):
        return chosen
    for word in ("mini", "spark", "fast", "nano", "flash"):
        hit = next((i for i in ids if word in i.lower()), None)
        if hit:
            return hit
    return next((m for m in FAST_MODELS if m in ids), ids[0] if ids else "")


# ---------------------------------------------------------------------- inference
def _api_error(resp: httpx.Response) -> ChatGPTError:
    code = param = message = ""
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            code, param, message = str(err.get("code") or err.get("type") or ""), str(err.get("param") or ""), str(err.get("message") or "")
        elif isinstance(data, dict):
            message = str(data.get("detail") or err or "")
    except ValueError:
        message = resp.text[:200]
    if resp.status_code == 429:
        return ChatGPTError("límite del plan alcanzado", status=429)
    if code == "subscription_sharing_usage_limit_exceeded":
        message = f"Your ChatGPT plan's usage limit is reached ({USAGE_URL})"
    elif code == "subscription_sharing_user_not_eligible":
        message = "This ChatGPT plan can't be used in other apps (Go, Plus, Pro or Business are needed)"
    return ChatGPTError(f"ChatGPT HTTP {resp.status_code}: {message or code}", code, param, resp.status_code)


def _to_input(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Chat-completions history -> Responses ``instructions`` + ``input`` items."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            instructions.append(str(m.get("content") or ""))
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id", ""), "output": str(m.get("content") or "")})
        elif role == "assistant":
            if m.get("content"):
                items.append({"role": "assistant", "content": str(m["content"])})
            for call in m.get("tool_calls") or []:
                raw = dict(call.get("_raw") or {})
                raw.pop("id", None)  # items are not stored (store: false); call_id links the result
                if not raw:
                    fn = call.get("function", {})
                    args = fn.get("arguments")
                    raw = {"name": fn.get("name", ""), "arguments": args if isinstance(args, str) else json.dumps(args or {})}
                items.append({**raw, "type": "function_call", "call_id": call.get("id", raw.get("call_id", ""))})
        else:
            items.append({"role": "user", "content": str(m.get("content") or "")})
    return "\n\n".join(i for i in instructions if i), items


def _tools(tools: list[dict[str, Any]] | None, style: str) -> list[dict[str, Any]]:
    fns = []
    for t in tools or []:
        fn = t.get("function", t)
        fns.append({"type": "function", "name": fn["name"], "description": fn.get("description", ""),
                    "parameters": fn.get("parameters") or {"type": "object", "properties": {}}, "strict": False})
    if style == "namespace" and fns:
        return [{"type": "namespace", "name": "lumi", "description": "Control the smart display: media, volume, timers, screens, weather, time.", "tools": fns}]
    return fns


def _to_message(output: list[dict[str, Any]], text: str) -> dict[str, Any]:
    parts: list[str] = []
    calls: list[dict[str, Any]] = []
    for item in output:
        kind = item.get("type")
        if kind == "message":
            for c in item.get("content") or []:
                if c.get("type") in ("output_text", "text") and c.get("text"):
                    parts.append(c["text"])
        elif kind == "function_call":
            calls.append({"id": item.get("call_id") or item.get("id", ""), "type": "function", "_raw": item,
                          "function": {"name": item.get("name", ""), "arguments": item.get("arguments") or "{}"}})
    msg: dict[str, Any] = {"role": "assistant", "content": "".join(parts) or (text if not calls else "")}
    if calls:
        msg["tool_calls"] = calls
    return msg


async def respond(token: str, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                  reasoning: str = "low", timeout: float = 25) -> dict[str, Any]:
    """One round on the Responses API; returns an assistant message in chat-completions shape."""
    instructions, items = _to_input(messages)
    for _ in range(4):
        body: dict[str, Any] = {"model": model, "input": items, "store": False, "stream": True}
        if instructions:
            body["instructions"] = instructions
        if tools:
            body["tools"] = _tools(tools, _route["tools"])
            if "parallel_tool_calls" not in _route["drop"]:
                body["parallel_tool_calls"] = True
        effort = _route["effort"].get((model, reasoning), reasoning)
        if effort and "reasoning" not in _route["drop"]:
            body["reasoning"] = {"effort": effort}
        try:
            return await _stream(token, body, timeout)
        except ChatGPTError as exc:
            # The plan route rejects some fields with a 400 naming them: drop it and retry once
            # per field (OpenAI's guidance), and learn it for the next requests.
            if exc.status != 400:
                raise
            param = exc.param.split(".")[0].split("[")[0]
            supported = _EFFORTS.search(str(exc)) if exc.param == "reasoning.effort" else None
            lowest = re.findall(r"'([a-z]+)'", supported.group(1)) if supported else []
            if lowest and _route["effort"].get((model, reasoning)) != lowest[0]:
                # e.g. "none" isn't offered on this model: its lowest effort, not the (slower) default
                _route["effort"][(model, reasoning)] = lowest[0]
            elif param == "tools" and _route["tools"] == "functions":
                _route["tools"] = "namespace"
            elif param in ("reasoning", "parallel_tool_calls") and param not in _route["drop"]:
                _route["drop"].add(param)
            else:
                raise
            log.info("ChatGPT plan route: adjusted %s after %s", param, exc)
    raise ChatGPTError("ChatGPT kept rejecting the request")


async def _stream(token: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    return await stream_response(API, {"Authorization": f"Bearer {token}"}, body, timeout)


async def stream_response(base: str, headers: dict[str, str], body: dict[str, Any], timeout: float):
    headers = {**headers, "Content-Type": "application/json", "Accept": "text/event-stream"}
    text: list[str] = []
    done: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10)) as client:
        async with client.stream("POST", f"{base}/responses", headers=headers, json=body) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                raise _api_error(resp)
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                kind = event.get("type", "")
                if kind == "response.output_text.delta":
                    text.append(str(event.get("delta") or ""))
                elif kind == "response.output_item.done" and isinstance(event.get("item"), dict):
                    done.append(event["item"])
                elif kind == "response.completed":
                    output = (event.get("response") or {}).get("output") or done
                    return _to_message(output, "".join(text))
                elif kind in ("response.failed", "response.incomplete", "error"):
                    err = (event.get("response") or {}).get("error") or event.get("error") or event
                    code = str(err.get("code") or kind) if isinstance(err, dict) else kind
                    msg = str(err.get("message") or code) if isinstance(err, dict) else code
                    if code == "subscription_sharing_usage_limit_exceeded":
                        msg = f"Your ChatGPT plan's usage limit is reached ({USAGE_URL})"
                    raise ChatGPTError(f"ChatGPT: {msg}", code)
    raise ChatGPTError("ChatGPT closed the stream before the answer was complete")
