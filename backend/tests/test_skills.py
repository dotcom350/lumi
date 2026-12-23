"""Skills: webhooks the assistant calls by name, reading back the JSON fields you mapped."""

import json

import httpx
import respx

from app.services import skills as sk

HOOK = "https://hooks.example.com/news"
NEWS = {"data": {"items": [{"title": "Lluvia en Miami", "date": "2026-12-22", "body": "Se esperan tormentas."},
                           {"title": "Navidad", "date": "2026-12-25"}]}, "count": 2}


def test_paths_and_mapping():
    assert sk.get_path(NEWS, "data.items.0.title") == "Lluvia en Miami"
    assert sk.get_path(NEWS, "data.items[1].date") == "2026-12-25"
    assert sk.get_path(NEWS, "$.count") == 2
    assert sk.get_path(NEWS, "data.items.*.title") == ["Lluvia en Miami", "Navidad"]
    assert sk.get_path(NEWS, "data.missing.x") is None and sk.get_path(NEWS, "data.items.9.title") is None
    found = {p["path"]: p["sample"] for p in sk.paths(NEWS)}
    assert found["data.items.0.title"] == "Lluvia en Miami" and found["count"] == 2
    fields = [sk.SkillField(path="data.items.0.title", label="Título"), sk.SkillField(path="data.items.0.date")]
    assert sk.map_fields(NEWS, fields) == {"Título": "Lluvia en Miami", "data.items.0.date": "2026-12-22"}


def _skill(**extra):
    return {"name": "Noticias", "description": "la última noticia", "url": HOOK + "?q={input}", "method": "GET",
            "headers": {"Authorization": "Bearer s3cret"},
            "fields": [{"path": "data.items.0.title", "label": "Título"}, {"path": "data.items.0.date", "label": "Fecha"}],
            "instructions": "Lee el título y luego la fecha.", **extra}


@respx.mock
def test_admin_creates_tests_and_hides_secrets(client, admin):
    hook = respx.get(url__startswith=HOOK).mock(return_value=httpx.Response(200, json=NEWS))
    r = client.post("/api/admin/skills/test", json={"skill": _skill(), "input": "Miami hoy"}, headers=admin)
    assert r.json()["ok"] is True and r.json()["mapped"] == {"Título": "Lluvia en Miami", "Fecha": "2026-12-22"}
    assert any(p["path"] == "data.items.1.title" for p in r.json()["paths"])
    assert str(hook.calls.last.request.url) == HOOK + "?q=Miami%20hoy"
    assert hook.calls.last.request.headers["authorization"] == "Bearer s3cret"

    created = client.post("/api/admin/skills", json=_skill(), headers=admin).json()
    try:
        assert created["headers"] == {"Authorization": ""}  # the token never goes back to the browser
        listed = client.get("/api/admin/skills", headers=admin).json()
        assert [s["name"] for s in listed] == ["Noticias"]
        # Saved again with the header left empty: the stored token is kept.
        client.put(f"/api/admin/skills/{created['id']}", json={**_skill(), "headers": {"Authorization": ""}}, headers=admin)
        r = client.post("/api/admin/skills/test", json={"skill": {**_skill(), "headers": {"Authorization": ""}}, "id": created["id"]}, headers=admin)
        assert r.json()["ok"] is True and hook.calls.last.request.headers["authorization"] == "Bearer s3cret"
        assert client.post("/api/admin/skills", json={**_skill(), "url": "ftp://x"}, headers=admin).status_code == 422
    finally:
        client.delete(f"/api/admin/skills/{created['id']}", headers=admin)
    assert client.get("/api/admin/skills", headers=admin).json() == []


@respx.mock
def test_assistant_runs_a_skill_and_reads_the_mapped_fields(client, admin, device):
    created = client.post("/api/admin/skills", json=_skill(method="POST", url=HOOK, body='{"city": "{input}"}'), headers=admin).json()
    hook = respx.post(HOOK).mock(return_value=httpx.Response(200, json=NEWS))
    seen = []

    def ollama(request):
        body = json.loads(request.read())
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "run_skill", "arguments": {"name": "Noticias", "input": "Miami"}}}]}})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Lluvia en Miami, del 22 de diciembre."}})

    respx.post("http://ollama.test/api/chat").mock(side_effect=ollama)
    try:
        r = client.post(f"/api/assistant/{device['id']}/text", json={"text": "dame las noticias de Miami", "speak": False},
                        headers={"Authorization": f"Bearer {device['token']}"})
    finally:
        client.delete(f"/api/admin/skills/{created['id']}", headers=admin)
    tool = next(t for t in seen[0]["tools"] if t["function"]["name"] == "run_skill")
    assert tool["function"]["parameters"]["properties"]["name"]["enum"] == ["Noticias"]
    assert "la última noticia" in tool["function"]["description"]
    assert json.loads(hook.calls.last.request.read()) == {"city": "Miami"}
    result = r.json()["actions"][0]["result"]
    assert result["ok"] is True and result["result"] == {"Título": "Lluvia en Miami", "Fecha": "2026-12-22"}
    assert result["skill_prompt"] == "Lee el título y luego la fecha."
    assert "precedence" in result["priority"]
    assert result["answer_language"].startswith("Spanish")  # the content is Spanish: so is the whole answer
    rules = result["reading_rules"]
    assert "language they are written in" in rules and "never translated" in rules and "completely" in rules
    assert r.json()["reply"] == "Lluvia en Miami, del 22 de diciembre."


def test_no_skills_no_tool(client, admin, device):
    assert sk.tool([]) is None
    assert sk.tool([{"name": "X", "description": "", "enabled": False}]) is None


def test_content_language():
    assert sk._content_language({"t": "Él soportó el castigo para que nosotros tuviéramos paz"}) == "Spanish"
    assert sk._content_language({"t": "The quick brown fox jumps over the lazy dog"}) == "English"
    assert sk._content_language({"ref": "Is. 53:5"}, "Di únicamente la referencia bíblica completa") == "Spanish"
    assert sk._content_language({"n": 3}) == ""
