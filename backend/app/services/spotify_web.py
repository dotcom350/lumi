"""Spotify Web API adapter (catalog search, playlists, queue).

librespot handles playback and Spotify Connect, but it does not provide catalog
search, the user's playlists or the queue. Those come from the official Web API,
using an OAuth Authorization Code + PKCE flow with the user's own Spotify developer
app (client id only, no client secret). Only the refresh token is stored, encrypted.

Limitations, stated plainly:
  * Spotify requires redirect URIs to be HTTPS, or a loopback address such as
    http://127.0.0.1:<port>. Set LUMI_PUBLIC_URL to match what you register.
  * Development-mode apps only work for users added in the developer dashboard.
  * Playback itself still needs Spotify Premium.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from .settings_store import SettingsStore

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "user-read-playback-state user-modify-playback-state playlist-read-private user-library-read user-read-currently-playing"
SECRET_KEY = "spotify_refresh_token"


class SpotifyNotLinked(RuntimeError):
    pass


class SpotifyWeb:
    def __init__(self, store: SettingsStore, client_id: str, public_url: str) -> None:
        self.store = store
        self.client_id = client_id
        self.redirect_uri = public_url.rstrip("/") + "/api/integrations/spotify/callback"
        self._verifiers: dict[str, tuple[str, float]] = {}
        self._access: tuple[str, float] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    async def linked(self) -> bool:
        return await self.store.has_secret(SECRET_KEY)

    # ------------------------------------------------------------------ OAuth
    def authorize_url(self) -> str:
        if not self.configured:
            raise SpotifyNotLinked("Set LUMI_SPOTIFY_CLIENT_ID to enable Spotify search")
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        now = time.time()
        self._verifiers = {k: v for k, v in self._verifiers.items() if v[1] > now}
        self._verifiers[state] = (verifier, now + 600)
        return AUTH_URL + "?" + urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "scope": SCOPES,
                "state": state,
            }
        )

    async def complete(self, code: str, state: str) -> None:
        entry = self._verifiers.pop(state, None)
        if not entry or entry[1] < time.time():
            raise SpotifyNotLinked("Login session expired, please try again")
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect_uri,
                    "client_id": self.client_id,
                    "code_verifier": entry[0],
                },
            )
        if resp.status_code != 200:
            raise SpotifyNotLinked(f"Spotify token exchange failed: {resp.text[:200]}")
        data = resp.json()
        await self.store.set_secret(SECRET_KEY, data["refresh_token"])
        self._access = (data["access_token"], time.time() + data["expires_in"] - 60)

    async def unlink(self) -> None:
        await self.store.set_secret(SECRET_KEY, None)
        self._access = None

    async def _token(self) -> str:
        if self._access and self._access[1] > time.time():
            return self._access[0]
        refresh = await self.store.get_secret(SECRET_KEY)
        if not refresh or not self.configured:
            raise SpotifyNotLinked("Spotify account is not linked in the admin dashboard")
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.post(
                TOKEN_URL,
                data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": self.client_id},
            )
        if resp.status_code != 200:
            if resp.status_code in (400, 401):
                await self.unlink()
            raise SpotifyNotLinked("Spotify authorization expired; link the account again")
        data = resp.json()
        if data.get("refresh_token"):
            await self.store.set_secret(SECRET_KEY, data["refresh_token"])
        self._access = (data["access_token"], time.time() + data["expires_in"] - 60)
        return self._access[0]

    async def _get(self, path: str, params: dict | None = None) -> Any:
        token = await self._token()
        async with httpx.AsyncClient(timeout=15) as c:
            resp = await c.get(API + path, params=params, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 204:
            return None
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------ API
    async def me(self) -> dict[str, Any]:
        data = await self._get("/me")
        return {"name": data.get("display_name"), "product": data.get("product"), "id": data.get("id")}

    async def search(self, query: str, types: str = "track,artist,album,playlist", limit: int = 8) -> list[dict[str, Any]]:
        data = await self._get("/search", {"q": query, "type": types, "limit": limit})
        out: list[dict[str, Any]] = []
        for t in (data.get("tracks") or {}).get("items", []) or []:
            if not t:
                continue
            out.append(
                {
                    "provider": "spotify",
                    "kind": "track",
                    "uri": t["uri"],
                    "title": t["name"],
                    "subtitle": ", ".join(a["name"] for a in t["artists"]),
                    "artwork": _img(t["album"].get("images")),
                    "duration_s": t["duration_ms"] / 1000,
                }
            )
        for a in (data.get("artists") or {}).get("items", []) or []:
            if a:
                out.append({"provider": "spotify", "kind": "artist", "uri": a["uri"], "title": a["name"], "subtitle": "Artist", "artwork": _img(a.get("images"))})
        for a in (data.get("albums") or {}).get("items", []) or []:
            if a:
                out.append({"provider": "spotify", "kind": "album", "uri": a["uri"], "title": a["name"], "subtitle": ", ".join(x["name"] for x in a["artists"]), "artwork": _img(a.get("images"))})
        for p in (data.get("playlists") or {}).get("items", []) or []:
            if p:
                out.append({"provider": "spotify", "kind": "playlist", "uri": p["uri"], "title": p["name"], "subtitle": (p.get("owner") or {}).get("display_name") or "Playlist", "artwork": _img(p.get("images"))})
        return out

    async def best_match(self, query: str, kind: str | None = None) -> dict[str, Any] | None:
        types = kind if kind in ("track", "artist", "album", "playlist") else "track,artist,playlist"
        results = await self.search(query, types=types, limit=5)
        if not results:
            return None
        q = query.lower().strip()
        # Prefer an exact artist hit ("play Queen") over the first track.
        for r in results:
            if r["kind"] == "artist" and r["title"].lower() == q:
                return r
        return results[0]

    async def playlists(self, limit: int = 50) -> list[dict[str, Any]]:
        data = await self._get("/me/playlists", {"limit": limit})
        return [
            {"provider": "spotify", "kind": "playlist", "uri": p["uri"], "title": p["name"], "subtitle": f"{p['tracks']['total']} tracks", "artwork": _img(p.get("images"))}
            for p in data.get("items", [])
            if p
        ]

    async def find_playlist(self, name: str | None) -> dict[str, Any] | None:
        playlists = await self.playlists()
        if not name:
            return {"provider": "spotify", "kind": "collection", "uri": None, "title": "Liked Songs"}
        n = name.lower()
        for p in playlists:
            if p["title"].lower() == n:
                return p
        for p in playlists:
            if n in p["title"].lower():
                return p
        return None

    async def liked_tracks(self, limit: int = 50) -> list[str]:
        data = await self._get("/me/tracks", {"limit": limit})
        return [i["track"]["uri"] for i in data.get("items", []) if i.get("track")]

    async def queue(self) -> list[dict[str, Any]]:
        data = await self._get("/me/player/queue")
        if not data:
            return []
        return [
            {
                "uri": t["uri"],
                "title": t["name"],
                "subtitle": ", ".join(a["name"] for a in t.get("artists", [])) or (t.get("show") or {}).get("name", ""),
                "artwork": _img((t.get("album") or {}).get("images") or t.get("images")),
            }
            for t in data.get("queue", [])[:20]
            if t
        ]


def _img(images: list[dict] | None) -> str | None:
    if not images:
        return None
    return sorted(images, key=lambda i: i.get("width") or 0, reverse=True)[0]["url"]
