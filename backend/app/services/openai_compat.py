"""OpenAI-compatible model gateways (OmniRoute and the like), cloud and optional.

Used as the assistant's language model: ``GET /models`` lists what the gateway offers
and ``POST /chat/completions`` runs one round with function calling (OpenAI shape).
Claude models are preferred when choosing automatically.
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

OMNI_SECRET = "omniroute_api_key"
_FAMILY = {"sonnet": 3.0, "opus": 2.5, "fable": 2.0, "haiku": 1.5}  # voice assistant: fast + capable first


class GatewayError(RuntimeError):
    pass


def clean_key(key: str | None) -> str:
    """A key as pasted: without quotes, a "Bearer " prefix or stray whitespace."""
    key = (key or "").strip().strip("\"'").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return "".join(key.split())


def _headers(key: str | None) -> dict[str, str]:
    key = clean_key(key)
    return {"Authorization": f"Bearer {key}"} if key else {}


def _message(resp: httpx.Response) -> str:
    detail = resp.text[:300]
    try:
        err = resp.json().get("error")
        detail = (err.get("message") if isinstance(err, dict) else err) or detail
    except (ValueError, AttributeError):
        pass
    return str(detail).strip()


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code in (401, 403):
        said = _message(resp)
        raise GatewayError(f"The gateway rejected the API key (HTTP {resp.status_code}{': ' + said if said else ''}). "
                           "Use an API key created in the gateway's own dashboard.")
    if resp.status_code >= 400:
        raise GatewayError(f"Gateway error HTTP {resp.status_code}: {_message(resp)}")


async def list_models(url: str, key: str | None, timeout: float = 15) -> list[str]:
    async with httpx.AsyncClient(timeout=timeout, headers=_headers(key)) as client:
        resp = await client.get(f"{url.rstrip('/')}/models")
    _raise_for(resp)
    data = resp.json()
    items = data.get("data", data) if isinstance(data, dict) else data
    ids = [str(m.get("id") if isinstance(m, dict) else m) for m in items or []]
    return [i for i in dict.fromkeys(ids) if i]


def _score(model_id: str) -> tuple[float, ...]:
    """Claude first; newest version; Sonnet > Opus > Fable > Haiku; no "thinking" variants."""
    m = model_id.lower()
    if "claude" not in m:
        return (0, 0, 0, 0)
    tail = m[m.index("claude"):]
    family = next((rank for name, rank in _FAMILY.items() if name in tail), 1.0)
    nums = re.findall(r"(?<![a-z])(\d+)(?:[.\-_](\d)(?!\d))?", tail.replace("claude", "", 1))
    version = 0.0
    for major, minor in nums:
        if len(major) <= 2:  # skip dates such as 20250514
            version = int(major) + (int(minor) / 10 if minor else 0)
            break
    slow = 1 if ("thinking" in m or "reason" in m) else 0
    effort = 1 if re.search(r"-(medium|high|xhigh)$", m) else 0  # plain variant first (faster replies)
    return (1, version, family, -slow, -effort)


def usable(model_id: str) -> bool:
    """Gateways list switched-off models too (e.g. "...-disabled")."""
    m = model_id.lower()
    return not any(word in m for word in ("disabled", "deprecated", "unavailable"))


def rank_models(ids: list[str]) -> list[str]:
    """Claude models best-first, then the rest alphabetically, switched-off ones last."""
    ok = [i for i in ids if usable(i)]
    claude = sorted((i for i in ok if "claude" in i.lower()), key=_score, reverse=True)
    others = sorted(i for i in ok if "claude" not in i.lower())
    return claude + others + sorted(i for i in ids if not usable(i))


def best_model(ids: list[str]) -> str | None:
    ranked = rank_models(ids)
    return ranked[0] if ranked else None


class ModelCache:
    """Which model to use when none is chosen (the gateway's list, cached for 10 minutes)."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, list[str]]] = {}

    async def models(self, url: str, key: str | None, fresh: bool = False) -> list[str]:
        hit = self._cache.get(url)
        if hit and not fresh and time.time() - hit[0] < 600:
            return hit[1]
        ids = rank_models(await list_models(url, key))
        self._cache[url] = (time.time(), ids)
        return ids


async def chat(url: str, key: str | None, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
               timeout: float = 90) -> dict[str, Any]:
    """One chat-completions round. Returns ``choices[0].message`` (OpenAI shape)."""
    body: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.3, "stream": False}
    if tools:
        body["tools"] = tools
    async with httpx.AsyncClient(timeout=timeout, headers=_headers(key)) as client:
        resp = await client.post(f"{url.rstrip('/')}/chat/completions", json=body)
    _raise_for(resp)
    try:
        choices = resp.json().get("choices") or []
    except ValueError as exc:
        raise GatewayError("The gateway answered with something other than JSON") from exc
    if not choices:
        raise GatewayError("The gateway returned no choices")
    return choices[0].get("message") or {}
