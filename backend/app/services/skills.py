"""Skills: your own voice commands backed by a webhook (n8n, Make, Home Assistant, any URL).

A skill has a name, a sentence saying when to use it, a URL (GET or POST, optional headers
and body) and a mapping of fields from the JSON it returns ("data.title" -> "Título").
The assistant gets one tool, ``run_skill``, listing the skills; when you ask for one it calls
the webhook and reads you the mapped fields. Headers (tokens, API keys) are stored encrypted
and never sent to the displays.

Paths: dots and indexes, ``items.0.title`` or ``items[0].title``; ``*`` takes every item of a
list (``items.*.title``). ``{input}`` in the URL or body is replaced by what you said with the
request (e.g. a city or a name), URL-encoded in the URL; ``{date}`` (YYYY-MM-DD) and ``{time}``
(HH:MM) are the house's local date and time.

Every answer also carries built-in variables for the prompt: {Fecha}, {Hora} and {Saludo}
("Buenos días" / "Buenas tardes" / "Buenas noches" by the local time), or {Date}, {Time} and
{Greeting} when the skill's content is in English.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Literal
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


FieldRole = Literal["", "subtitle", "reference", "text", "section", "hidden"]


class SkillField(BaseModel):
    path: str = Field(min_length=1, max_length=200)
    label: str = Field("", max_length=60)
    # Where the field goes on the reading screen ("" = guessed from its name).
    role: FieldRole = ""


class SkillIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: str = Field("", max_length=400)  # when to use it, e.g. "the latest news headline"
    url: str = Field(min_length=8, max_length=2000, pattern=r"^https?://")
    method: str = Field("GET", pattern=r"^(GET|POST)$")
    headers: dict[str, str] = Field(default_factory=dict)
    body: str = Field("", max_length=8000)  # JSON for POST; may contain {input}
    fields: list[SkillField] = Field(default_factory=list)
    # The skill's prompt: how the assistant must handle and say this skill's answer. It takes
    # precedence over the assistant's usual style (brevity, tone) whenever the skill runs.
    instructions: str = Field("", max_length=4000)
    enabled: bool = True
    # "reading": while the assistant reads the answer, the display shows it full screen, word by word.
    display: Literal["", "reading"] = ""
    reading_title: str = Field("", max_length=60)  # the heading on that screen, e.g. "Texto del día"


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


def _fill(text: str, value: str, url: bool, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now().astimezone()
    text = text.replace("{date}", now.strftime("%Y-%m-%d")).replace("{time}", now.strftime("%H:%M"))
    return text.replace("{input}", quote(value) if url else json.dumps(value)[1:-1])


async def call(skill: SkillIn, user_input: str = "", now: dt.datetime | None = None) -> tuple[Any, int]:
    """Run the webhook. Returns (JSON or text, HTTP status)."""
    url = _fill(skill.url, user_input, True, now)
    headers = {"Accept": "application/json", **skill.headers}
    content = None
    if skill.method == "POST":
        content = _fill(skill.body, user_input, False, now) if skill.body else "{}"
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


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for v in value.values() for t in _texts(v)]
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    return []


def _content_language(result: Any, prompt: str = "") -> str:
    """"Spanish" / "English" when the skill's text (or, failing that, its prompt) clearly is."""
    from .assistant import _guess_language

    text = " ".join(_texts(result))[:4000]
    if len(text.split()) < 4:
        text = f"{text} {prompt}"
    if len(text.split()) < 4:
        return ""
    return "Spanish" if _guess_language(text, "") == "es" else "English" if _guess_language(text, "") == "en" else ""


_GUESS: list[tuple[str, str]] = [
    ("hidden", r"url|link|enlace|fuente|source|^id$|_id$|actualiz|updated|success|status|code"),
    ("reference", r"refer|cita|vers[ií]culo|verse|cap[ií]tulo"),
    ("subtitle", r"t[ií]tulo|title|fecha|date|d[ií]a|headline|encabezado"),
    ("section", r"coment|comment|nota|note|reflex|explica|resumen|summary|detalle|detail|descrip"),
]


def _guess_role(f: SkillField) -> str:
    name = f"{f.label} {f.path}".lower()
    for role, pattern in _GUESS:
        if re.search(pattern, name):
            return role
    return ""


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n\n".join(t for t in (_as_text(v) for v in value) if t)
    if isinstance(value, dict):
        return "\n".join(f"{k}: {_as_text(v)}" for k, v in value.items())
    return str(value).strip()


def _nice_label(label: str) -> str:
    label = re.sub(r"[_\-.]+", " ", label).strip()
    return label[:1].upper() + label[1:]


def reading_panel(skill: SkillIn, data: Any, now: dt.datetime, lang: str) -> dict[str, Any] | None:
    """What the reading screen shows: heading, subtitle (or today's date), reference, the main text and
    labelled sections, each from the fields mapped to them (or guessed from the field names)."""
    from . import localtime

    panel: dict[str, Any] = {"kind": "reading", "id": uuid.uuid4().hex[:10], "title": skill.reading_title.strip() or skill.name,
                             "subtitle": "", "reference": "", "text": "", "sections": []}
    if isinstance(data, str) or not skill.fields:
        panel["text"] = _as_text(data)[:6000]
    else:
        rest: list[tuple[SkillField, str]] = []
        for f in skill.fields:
            value = _as_text(get_path(data, f.path))
            if not value:
                continue
            role = f.role or _guess_role(f)
            if role == "hidden":
                continue
            if role in ("subtitle", "reference", "text") and not panel[role]:
                panel[role] = value
            elif role == "section":
                panel["sections"].append({"label": _nice_label(f.label or f.path), "text": value})
            else:
                rest.append((f, value))
        for f, value in rest:  # the first unassigned field is the main text, the others are sections
            if not panel["text"]:
                panel["text"] = value
            else:
                panel["sections"].append({"label": _nice_label(f.label or f.path), "text": value})
        if not panel["text"] and panel["sections"]:
            panel["text"] = panel["sections"].pop(0)["text"]
    if not panel["text"]:
        return None
    if not panel["subtitle"]:
        panel["subtitle"] = localtime.date_text(now, "es" if lang == "es" else "en")
    return panel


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

    async def run(self, name: str, user_input: str = "", language: str = "es", now: dt.datetime | None = None,
                  clock: str = "12h") -> dict[str, Any]:
        """What the assistant gets: the mapped fields (or the raw answer when nothing is mapped)."""
        skill = await self.by_name(name)
        if not skill or not skill.enabled:
            raise SkillError(f"There is no skill called {name}")
        from . import localtime

        now = now or dt.datetime.now().astimezone()
        data, _ = await call(skill, user_input, now)
        out: dict[str, Any] = {"skill": skill.name}
        if skill.fields and not isinstance(data, str):
            out["result"] = map_fields(data, skill.fields)
        else:
            text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            out["result"] = text[:RAW_LIMIT]
        # Instructions may be written in any language: they say how to read it, not which language
        # to use. Text is read in the language it is written in, never translated.
        lang = _content_language(out["result"], skill.instructions)
        # Built-in variables, in the content's language: {Fecha} {Hora} {Saludo} / {Date} {Time} {Greeting}.
        out["variables"] = localtime.variables(now, "en" if lang == "English" else "es", clock)
        if lang:
            out["answer_language"] = (f"{lang}: this skill's content is in {lang}, so say your whole answer for it in {lang} "
                                      "(references, numbers, dates and your own words too), whatever language the conversation uses.")
        out["reading_rules"] = ("Read the text values in the language they are written in (Spanish text in Spanish, with "
                                "Spanish pronunciation; English text in English), never translated. Unless the skill prompt "
                                "says otherwise, the usual rule to answer briefly does NOT apply: read every field completely, in "
                                "order, word for word, and expand abbreviations as they are read aloud.")
        if skill.display == "reading" and (panel := reading_panel(skill, data, now, "en" if lang == "English" else "es")):
            out["_panel"] = panel
            out["on_screen"] = ("The display shows this text full screen and lights up each word as you say it: read it in "
                                "order, word for word, without skipping ahead or going back.")
        if skill.instructions:
            out["skill_prompt"] = skill.instructions
            out["priority"] = ("Follow skill_prompt exactly for this answer: it was written by the user for this skill and takes "
                               "precedence over your usual style, length and tone. {Name} in it refers to the field of that name in result, "
                               "or to the built-in value of that name in variables (date, time, greeting).")
        return out
