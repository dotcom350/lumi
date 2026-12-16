"""Sign in with ChatGPT: OAuth with dynamic registration, the pasted loopback callback, token
refresh, and the brain on the Responses API (streamed). OpenAI is mocked by respx."""

import base64
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from app.services import chatgpt

MODELS = {"models": [
    {"slug": "gpt-6.2-sol", "display_name": "GPT-6.2", "visibility": "list"},
    {"slug": "gpt-6.2-sol-mini", "display_name": "GPT-6.2 mini", "visibility": "list"},
    {"slug": "internal-eval", "display_name": "Hidden", "visibility": "hide"},
]}


def _jwt(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def _tokens(nonce, scope=chatgpt.SCOPES, access="at-1", refresh="rt-1"):
    return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 3600, "scope": scope,
            "id_token": _jwt({"iss": chatgpt.ISSUER, "nonce": nonce, "email": "me@example.com", "name": "Me"})}


def _sse(*events):
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def _done(*output):
    return {"type": "response.completed", "response": {"status": "completed", "output": list(output)}}


def _text(t):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": t}]}


def _login(client, admin, scope=chatgpt.SCOPES):
    url = client.post("/api/admin/integrations/chatgpt/login", headers=admin).json()["authorize_url"]
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    callback = f"{chatgpt.REDIRECT_URI}?code=the-code&scope={scope.replace(' ', '+')}&state={q['state']}&client_id=oaiapp_123"
    return q, callback


@pytest.fixture(autouse=True)
def _fresh_route(client, admin):
    chatgpt._route.update({"tools": "functions", "drop": set(), "effort": {}})
    chatgpt._models_cache = None
    chatgpt._pending.clear()
    yield
    from app.context import ctx

    client.portal.call(chatgpt._save, ctx().store, None)  # the test database is shared: sign out
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "ollama", "chatgpt_model": ""}}, headers=admin)


@pytest.fixture()
def signed_in(client, admin):
    q, callback = _login(client, admin)
    with respx.mock:
        respx.post(chatgpt.TOKEN_URL).mock(return_value=httpx.Response(200, json=_tokens(q["nonce"])))
        respx.get(f"{chatgpt.API}/models").mock(return_value=httpx.Response(200, json=MODELS))
        r = client.post("/api/admin/integrations/chatgpt/callback", json={"url": callback}, headers=admin)
    assert r.status_code == 200, r.text
    return r.json()


def test_sign_in_registers_lumi_and_uses_the_loopback_callback(client, admin):
    q, callback = _login(client, admin)
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "Lumi"
    assert q["redirect_uri"] == "http://127.0.0.1:1455/auth/callback" and q["resource"] == "https://api.openai.com/v1"
    assert set(q["scope"].split()) >= {"offline_access", "resource.invoke", "chatgpt.tokens.use.direct", "openid"}
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert q["ext_agent_host_id"].startswith("urn:uuid:")

    with respx.mock:
        token = respx.post(chatgpt.TOKEN_URL).mock(return_value=httpx.Response(200, json=_tokens(q["nonce"])))
        respx.get(f"{chatgpt.API}/models").mock(return_value=httpx.Response(200, json=MODELS))
        r = client.post("/api/admin/integrations/chatgpt/callback", json={"url": callback}, headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] and body["email"] == "me@example.com" and body["plan_usage"]
    assert [m["id"] for m in body["models"]] == ["gpt-6.2-sol", "gpt-6.2-sol-mini"]  # hidden ones dropped
    assert body["recommended"] == "gpt-6.2-sol-mini"
    sent = parse_qs(token.calls[0].request.content.decode())
    assert sent["client_id"] == ["oaiapp_123"] and sent["grant_type"] == ["authorization_code"]
    assert sent["redirect_uri"] == [chatgpt.REDIRECT_URI] and sent["code_verifier"][0] and sent["resource"] == [chatgpt.API]

    status = client.get("/api/admin/integrations", headers=admin).json()["chatgpt"]
    assert status["connected"] and status["email"] == "me@example.com" and "access_token" not in json.dumps(status)

    # The next sign-in reuses the issued client id (no new registration).
    q2, _ = _login(client, admin)
    assert q2["client_id"] == "oaiapp_123" and "agent_name_hint" not in q2 and q2["ext_agent_host_id"] == q["ext_agent_host_id"]


def test_sign_in_needs_plan_permission_and_a_live_link(client, admin):
    q, callback = _login(client, admin, scope="openid profile email offline_access")
    with respx.mock:
        respx.post(chatgpt.TOKEN_URL).mock(return_value=httpx.Response(200, json=_tokens(q["nonce"], scope="openid profile email offline_access")))
        r = client.post("/api/admin/integrations/chatgpt/callback", json={"url": callback}, headers=admin)
    assert r.status_code == 400 and "plan" in r.json()["detail"]
    # Same link again: already used.
    r = client.post("/api/admin/integrations/chatgpt/callback", json={"url": callback}, headers=admin)
    assert r.status_code == 400 and "expired" in r.json()["detail"]
    r = client.post("/api/admin/integrations/chatgpt/callback", json={"url": "http://127.0.0.1:1455/auth/callback?error=access_denied"}, headers=admin)
    assert r.status_code == 400 and "access_denied" in r.json()["detail"]


def test_chatgpt_brain_calls_tools_over_the_responses_api(client, admin, device, signed_in):
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "chatgpt", "chatgpt_model": "gpt-6.2-sol-mini"}}, headers=admin)
    bodies = []

    def responses(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:  # the plan route rejects a field: Lumi drops it and retries
            return httpx.Response(400, json={"error": {"code": "subscription_sharing_unsupported_capability", "param": "reasoning", "message": "no"}})
        if len(bodies) == 2:
            call = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_time", "arguments": "{}"}
            return _sse({"type": "response.output_item.done", "item": call}, _done(call))
        return _sse({"type": "response.output_text.delta", "delta": "Son las "}, _done(_text("Son las cinco.")))

    with respx.mock:
        respx.post(f"{chatgpt.API}/responses").mock(side_effect=responses)
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "¿Qué hora es?", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["reply"] == "Son las cinco." and [a["tool"] for a in out["actions"]] == ["get_time"]
    first, second, third = bodies
    assert first["reasoning"] == {"effort": "low"} and "reasoning" not in second
    for b in bodies:
        assert b["store"] is False and b["stream"] is True and b["model"] == "gpt-6.2-sol-mini"
        assert "Lumi" in b["instructions"] and not any(i.get("role") == "system" for i in b["input"])
    assert any(t["type"] == "function" and t["name"] == "get_time" for t in second["tools"])
    echoed = [i for i in third["input"] if i.get("type") == "function_call"]
    assert echoed == [{"type": "function_call", "call_id": "call_1", "name": "get_time", "arguments": "{}"}]
    result = next(i for i in third["input"] if i.get("type") == "function_call_output")
    assert result["call_id"] == "call_1" and json.loads(result["output"])["ok"] is True


def test_usage_limit_is_explained(client, admin, device, signed_in):
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "chatgpt"}}, headers=admin)
    limit = {"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}}
    with respx.mock:
        respx.post(f"{chatgpt.API}/responses").mock(return_value=_sse(limit))
        respx.get(f"{chatgpt.API}/models").mock(return_value=httpx.Response(200, json=MODELS))
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "hola", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    # No other cloud brain is set up here, so the reply explains the problem instead of hanging.
    assert r.status_code == 200 and r.json()["ok"] is False


def test_tokens_refresh_and_rotate(client, admin, signed_in):
    from app.context import ctx

    store = ctx().store
    session = client.portal.call(chatgpt.load_session, store)
    session["expires_at"] = time.time() - 10
    client.portal.call(chatgpt._save, store, session)
    with respx.mock:
        refresh = respx.post(chatgpt.TOKEN_URL).mock(return_value=httpx.Response(200, json={
            "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 3600, "scope": chatgpt.SCOPES}))
        assert client.portal.call(chatgpt.access_token, store) == "at-2"
    sent = parse_qs(refresh.calls[0].request.content.decode())
    assert sent["grant_type"] == ["refresh_token"] and sent["client_id"] == ["oaiapp_123"] and sent["refresh_token"] == ["rt-1"]
    assert "scope" not in sent
    saved = client.portal.call(chatgpt.load_session, store)
    assert saved["refresh_token"] == "rt-2" and saved["email"] == "me@example.com"

    # A revoked session asks to sign in again and is cleared.
    saved["expires_at"] = time.time() - 10
    client.portal.call(chatgpt._save, store, saved)
    with respx.mock:
        respx.post(chatgpt.TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
        with pytest.raises(chatgpt.ChatGPTError, match="Sign in again"):
            client.portal.call(chatgpt.access_token, store)
    assert client.portal.call(chatgpt.load_session, store) is None


def test_sign_out_revokes_and_switches_the_brain(client, admin, signed_in):
    client.patch("/api/admin/settings", json={"voice": {"llm_provider": "chatgpt"}}, headers=admin)
    with respx.mock:
        revoke = respx.post(chatgpt.REVOKE_URL).mock(return_value=httpx.Response(200))
        r = client.delete("/api/admin/integrations/chatgpt", headers=admin)
    assert r.status_code == 200 and not r.json()["connected"]
    assert parse_qs(revoke.calls[0].request.content.decode())["token"] == ["rt-1"]
    assert client.get("/api/settings", headers=admin).json()["voice"]["llm_provider"] != "chatgpt"
    assert client.get("/api/admin/integrations", headers=admin).json()["chatgpt"]["connected"] is False
