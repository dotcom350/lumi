"""Skills: your own voice commands backed by a webhook (n8n, Make, Home Assistant, any URL).

A skill has a name, a sentence saying when to use it, a URL (GET or POST, optional headers
and body) and a mapping of fields from the JSON it returns ("data.title" -> "Título").
The assistant gets one tool, ``run_skill``, listing the skills; when you ask for one it calls
the webhook and reads you the mapped fields. Headers (tokens, API keys) are stored encrypted
and never sent to the displays.

Paths: dots and indexes, ``items.0.title`` or ``items[0].title``; ``*`` takes every item of a
list (``items.*.title``). ``{input}`` in the URL or body is replaced by what you said with the
request (e.g. a city or a name), URL-encoded in the URL.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from ..db import Database
from ..security import Vault

TIMEOUT_S = 15
MAX_BYTES = 1_000_000
RAW_LIMIT = 3000  # chars of unmapped JSON given to the assistant


class SkillField(BaseModel):
    path: str = Field(min_length=1, max_length=200)
    label: str = Field("", max_length=60)


class SkillIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: str = Field("", max_length=400)  # when to use it, e.g. "the latest news headline"
    url: str = Field(min_length=8, max_length=2000, pattern=r"^https?://")
    method: str = Field("GET", pattern=r"^(GET|POST)$")
    headers: dict[str, str] = Field(default_factory=dict)
    body: str = Field("", max_length=8000)  # JSON for POST; may contain {input}
    fields: list[SkillField] = Field(default_factory=list)
    instructions: str = Field("", max_length=400)  # how to say it, e.g. "read the title, then the date"
    enabled: bool = True


class SkillError(RuntimeError):
    pass


_SEG = re.compile(r"[^.\[\]]+")


def get_path(data: Any, path: str) -> Any:
    """Value at a dot path; ``*`` maps over a list. None when it isn't there."""
    parts = _SEG.findall(path.strip().lstrip("$").strip("."))
    return _walk(data, parts)


def _walk(data: Any, parts: list[str]) -> Any:
    for i, part in enumerate(parts):
        if part == "*":
            if not isinstance(data, list):
                return None
            return [v for v in (_walk(item, parts[i + 1:]) for item in data) if v is not None]
        if isinstance(data, list):
            try:
                data = data[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(data, dict):
            if part not in data:
                return None
            data = data[part]
        else:
            return None
    return data


def paths(data: Any, prefix: str = "", limit: int = 300) -> list[dict[str, Any]]:
    """Every leaf path in a JSON document with a sample value (for the admin's field picker)."""
    out: list[dict[str, Any]] = []

    def walk(node: Any, p: str) -> None:
        if len(out) >= limit:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{p}.{k}" if p else str(k))
        elif isinstance(node, list):
            for i, v in enumerate(node[:5]):
                walk(v, f"{p}.{i}" if p else str(i))
        else:
            out.append({"path": p, "sample": node if not isinstance(node, str) else node[:120]})

    walk(data, prefix)
    return out


def map_fields(data: Any, fields: list[SkillField]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for f in fields:
        result[f.label or f.path] = get_path(data, f.path)
    return result


def _fill(text: str, value: str, url: bool) -> str:
    return text.replace("{input}", quote(value) if url else json.dumps(value)[1:-1])


async def call(skill: SkillIn, user_input: str = "") -> tuple[Any, int]:
    """Run the webhook. Returns (JSON or text, HTTP status)."""
    url = _fill(skill.url, user_input, True)
    headers = {"Accept": "application/json", **skill.headers}
    content = None
    if skill.method == "POST":
        content = _fill(skill.body, user_input, False) if skill.body else "{}"
        headers.setdefault("Content-Type", "application/json")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True) as client:
            resp = await client.request(skill.method, url, headers=headers, content=content)
    except httpx.HTTPError as exc:
        raise SkillError(f"The webhook didn't answer: {exc}") from exc
    raw = resp.content[:MAX_BYTES]
    if resp.status_code >= 400:
        raise SkillError(f"The webhook answered HTTP {resp.status_code}: {raw[:200].decode(errors='ignore')}")
    try:
        return json.loads(raw), resp.status_code
    except ValueError:
        return raw.decode(errors="ignore").strip(), resp.status_code


def tool(skills: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The `run_skill` tool for the assistant, listing the enabled skills."""
    live = [s for s in skills if s["enabled"]]
    if not live:
        return None
    listing = "; ".join(f"\"{s['name']}\"" + (f": {s['description']}" if s["description"] else "") for s in live)
    return {"type": "function", "function": {
        "name": "run_skill",
        "description": ("Run one of the user's own skills (webhooks they set up) and tell them the result, reading the fields "
                        f"it returns naturally. Use it whenever a request matches one of them. Skills: {listing}."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "enum": [s["name"] for s in live]},
            "input": {"type": "string", "description": "Optional detail the user gave with the request (a city, a name, a date…)."},
        }, "required": ["name"]},
    }}


class SkillStore:
    def __init__(self, db: Database, vault: Vault) -> None:
        self.db = db
        self.vault = vault

    def _out(self, row: dict[str, Any], secrets: bool = False) -> dict[str, Any]:
        cfg = json.loads(row["config"])
        headers: dict[str, str] = {}
        if row.get("secret"):
            headers = json.loads(self.vault.decrypt(row["secret"]) or "{}")
        out = {"id": row["id"], **cfg}
        # The admin sees header names, not their values, unless the server itself needs them.
        out["headers"] = headers if secrets else {k: "" for k in headers}
        return out

    async def list(self, secrets: bool = False) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM skills ORDER BY created_at")
        return [self._out(r, secrets) for r in rows]

    async def get(self, skill_id: str, secrets: bool = False) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM skills WHERE id = ?", (skill_id,))
        return self._out(row, secrets) if row else None

    async def by_name(self, name: str) -> SkillIn | None:
        want = name.strip().lower()
        for s in await self.list(secrets=True):
            if s["name"].strip().lower() == want:
                return SkillIn(**{k: v for k, v in s.items() if k != "id"})
        return None

    async def save(self, data: SkillIn, skill_id: str | None = None) -> dict[str, Any]:
        """Create or update. A header sent with an empty value keeps its saved value."""
        headers = dict(data.headers)
        if skill_id:
            old = await self.get(skill_id, secrets=True)
            if not old:
                raise SkillError("Skill not found")
            for k, v in headers.items():
                if not v and old["headers"].get(k):
                    headers[k] = old["headers"][k]
        cfg = data.model_dump(exclude={"headers"})
        secret = self.vault.encrypt(json.dumps(headers)) if headers else None
        if skill_id:
            await self.db.execute("UPDATE skills SET name = ?, config = ?, secret = ? WHERE id = ?",
                                  (data.name, json.dumps(cfg), secret, skill_id))
        else:
            skill_id = uuid.uuid4().hex[:12]
            await self.db.execute("INSERT INTO skills(id, name, config, secret, created_at) VALUES(?,?,?,?,?)",
                                  (skill_id, data.name, json.dumps(cfg), secret, time.time()))
        return await self.get(skill_id)  # type: ignore[return-value]

    async def delete(self, skill_id: str) -> None:
        await self.db.execute("DELETE FROM skills WHERE id = ?", (skill_id,))

    async def run(self, name: str, user_input: str = "", language: str = "es") -> dict[str, Any]:
        """What the assistant gets: the mapped fields (or the raw answer when nothing is mapped)."""
        skill = await self.by_name(name)
        if not skill or not skill.enabled:
            raise SkillError(f"There is no skill called {name}")
        data, _ = await call(skill, user_input)
        out: dict[str, Any] = {"skill": skill.name}
        if skill.fields and not isinstance(data, str):
            out["result"] = map_fields(data, skill.fields)
        else:
            text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            out["result"] = text[:RAW_LIMIT]
        # Instructions may be written in any language: they say how to read it, not which language
        # to use. Text is read in the language it is written in, never translated.
        out["reading_rules"] = ("This is a reading, so the usual rule to answer briefly does NOT apply: read every field "
                                "completely, in order, word for word, from the first word to the last. Read it in the language it "
                                "is written in (Spanish text in Spanish, with Spanish pronunciation; English text in English); "
                                "don't translate, summarize, shorten or skip anything unless the skill's instructions say so. "
                                "Expand abbreviations as they would be read aloud.")
        if skill.instructions:
            out["how_to_say_it"] = skill.instructions
        return out
