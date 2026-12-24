"""Media orchestration: one entry point for play / control requests from the touch
UI, REST clients and the voice assistant.

Where each provider actually plays:
  * spotify          -> librespot on the device (via device-agent RPC)
  * youtube (native) -> mpv + yt-dlp on the device (via device-agent RPC)
  * youtube (embed)  -> official YouTube IFrame player in the display browser
  * youtube (direct) -> yt-dlp + ffmpeg stream from the backend, <video> in the display
  * radio / local    -> HTML audio element in the display browser
"""

from __future__ import annotations

import logging
import random
from typing import Any

from .catalog import LocalLibrary, RadioSearch, YouTubeSearch
from .discover import PlayHistory
from .hub import AgentUnavailable, Hub
from .settings_store import SettingsStore
from .spotify_web import SpotifyNotLinked, SpotifyWeb

log = logging.getLogger("lumi.media")


class MediaError(RuntimeError):
    """User-facing playback error (message is safe to display / speak)."""


class MediaService:
    def __init__(
        self,
        hub: Hub,
        store: SettingsStore,
        spotify: SpotifyWeb,
        youtube: YouTubeSearch,
        radio: RadioSearch,
        local: LocalLibrary,
        history: PlayHistory | None = None,
    ) -> None:
        self.history = history
        self.hub = hub
        self.store = store
        self.spotify = spotify
        self.youtube = youtube
        self.radio = radio
        self.local = local
        # Per device: what the last YouTube/radio request could also have played, for when its stream fails.
        self._options: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ play
    async def play(self, device_id: str, provider: str, *, uri: str | None = None, query: str | None = None,
                   kind: str | None = None, meta: dict[str, Any] | None = None, shuffle: bool | None = None,
                   variety: bool = False) -> dict[str, Any]:
        """`variety`: a mood or genre ("relaxing music"), not a specific item: pick a different one each
        time among the best matches, avoiding what played recently, instead of always the first."""
        self._variety = variety
        result, played_uri, info = await self._play(device_id, provider, uri, query, kind, dict(meta or {}), shuffle)
        await self._remember(provider, played_uri, info)
        return result

    async def play_items(self, device_id: str, items: list[dict[str, Any]], shuffle: bool = False) -> dict[str, Any]:
        """Play an ordered list (a playlist). Spotify items play as a native Spotify queue;
        browser-played items (YouTube / radio / local) play as a queue the display advances.
        A mixed list plays whichever kind its first item is — the others are left out of this run."""
        items = [i for i in items if i.get("provider") and i.get("uri")]
        if not items:
            raise MediaError("The playlist is empty")
        if shuffle:
            items = items[:]
            random.shuffle(items)
        first = items[0]
        if first["provider"] == "spotify":
            uris = [i["uri"] for i in items if i["provider"] == "spotify"]
            await self._stop_others(device_id, keep="spotify")
            body: dict[str, Any] = {"action": "load", "uris": uris}
            if shuffle:
                body["shuffle"] = True
            await self._agent(device_id, "spotify.control", body)
            await self._remember("spotify", first["uri"], first)
            return {"provider": "spotify", "count": len(uris), "title": first.get("title")}
        browser = [i for i in items if i["provider"] in ("youtube", "radio", "local")]
        if not browser:
            raise MediaError("This playlist can't be played here")
        head = browser[0]
        queue = [{"provider": i["provider"], "uri": i["uri"], "id": i["uri"], "title": i.get("title") or "",
                  "subtitle": i.get("subtitle") or "", "artwork": i.get("artwork"), "kind": i.get("kind") or ""}
                 for i in browser]
        meta = {**head, "id": head["uri"], "queue": queue}
        if head["provider"] == "youtube":
            result = await self._play_youtube(device_id, head["uri"], meta)
        elif head["provider"] == "local":
            result = await self._play_browser(device_id, "local", f"/api/local/stream/{head['uri']}", meta)
        else:
            result = await self._play_browser(device_id, "radio", head["uri"], meta)
        await self._remember(head["provider"], head["uri"], head)
        return {"provider": head["provider"], "count": len(browser), "title": head.get("title"), **{k: v for k, v in result.items() if k == "mode"}}

    _variety = False

    async def _pick(self, provider: str, results: list[dict[str, Any]], key: str) -> dict[str, Any]:
        """The first (best) match, or with variety a random one of the best not played lately."""
        if not self._variety or len(results) < 2:
            return results[0]
        recent: set[str] = set()
        if self.history:
            try:
                recent = {r.get("uri") for r in await self.history.recent(provider, 40)}
            except Exception:  # noqa: BLE001 - history is a nicety
                pass
        fresh = [r for r in results if r.get(key) not in recent] or results
        return random.choice(fresh[:10])

    async def _remember(self, provider: str, uri: str | None, info: dict[str, Any]) -> None:
        """Add to the recently-played history; never breaks playback."""
        if not self.history or not uri:
            return
        try:
            await self.history.record(provider, uri, info.get("title"), info.get("subtitle") or info.get("channel"),
                                      info.get("artwork"), info.get("kind"))
        except Exception as exc:  # noqa: BLE001
            log.warning("could not record play history: %s", exc)

    async def _play(self, device_id: str, provider: str, uri: str | None, query: str | None, kind: str | None,
                    meta: dict[str, Any], shuffle: bool | None) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
        """Start playback. Returns (result, the item's uri, its metadata for history)."""
        if provider == "spotify":
            result = await self._play_spotify(device_id, uri, query, kind, shuffle)
            info = {**meta, **{k: v for k, v in result.items() if v}}
            return result, result.get("uri"), info
        if provider == "youtube":
            if not uri:
                if not query:
                    raise MediaError("What should I search on YouTube?")
                results = await self.youtube.search(query, limit=12 if self._variety else 5, music=kind == "music")
                if not results:
                    raise MediaError(f"No YouTube results for {query}")
                meta = await self._pick("youtube", results, "id")
                uri = meta["id"]
                self._options[device_id] = {"provider": "youtube", "results": results, "tried": {uri}, "query": query, "kind": kind}
            else:
                self._options[device_id] = {"provider": "youtube", "results": None, "tried": {uri}, "query": meta.get("title"), "kind": kind}
            return await self._play_youtube(device_id, uri, meta), uri, {**meta, "kind": "video"}
        if provider == "radio":
            if not uri:
                results = await self.radio.search(query or "", limit=15 if self._variety else 5)
                if not results:
                    raise MediaError(f"I couldn't find a radio station called {query}")
                meta = await self._pick("radio", results, "uri")
                uri = meta["uri"]
                self._options[device_id] = {"provider": "radio", "results": results, "tried": {uri}, "query": query, "kind": None}
            else:
                self._options[device_id] = {"provider": "radio", "results": None, "tried": {uri}, "query": meta.get("title"), "kind": None}
            return await self._play_browser(device_id, "radio", uri, meta), uri, {**meta, "kind": "station"}
        if provider == "local":
            if not uri:
                results = await self.local.search(query or "", limit=50)
                if not results:
                    raise MediaError(f"Nothing in the local library matches {query}")
                meta = await self._pick("local", results, "id")
                uri = meta["id"]
                queue = results[results.index(meta):] + results[:results.index(meta)]
            else:
                row = await self.local.get(uri)
                if not row:
                    raise MediaError("That track is no longer in the library")
                meta = LocalLibrary.to_result(row)
                queue = [meta]
            result = await self._play_browser(device_id, "local", f"/api/local/stream/{uri}", {**meta, "queue": queue})
            return result, uri, meta
        raise MediaError(f"Unknown provider {provider}")

    # ------------------------------------------------------------------ a stream that doesn't work
    MAX_FALLBACKS = 4

    async def alternative(self, device_id: str, provider: str, uri: str, title: str | None) -> dict[str, Any] | None:
        """Another result for the request whose stream (`uri`) failed: the next search result not tried
        yet, or one found by searching its title. None when there is nothing else (or enough was tried)."""
        if provider not in ("youtube", "radio"):
            return None
        opt = self._options.get(device_id)
        if not opt or opt["provider"] != provider or uri not in opt["tried"]:
            opt = {"provider": provider, "results": None, "tried": {uri}, "query": title, "kind": None}
            self._options[device_id] = opt
        if len(opt["tried"]) > self.MAX_FALLBACKS:
            return None
        key = "id" if provider == "youtube" else "uri"
        if opt["results"] is not None and not any(r.get(key) not in opt["tried"] for r in opt["results"]):
            opt["results"] = None  # the first results are used up: search again by the title
            opt["query"] = title or opt["query"]
        if opt["results"] is None:
            query = opt["query"] or title
            if not query:
                return None
            try:
                if provider == "youtube":
                    opt["results"] = await self.youtube.search(query, limit=8, music=opt.get("kind") == "music")
                else:
                    opt["results"] = await self.radio.search(query, limit=12)
            except Exception as exc:  # noqa: BLE001
                log.info("no alternative for %s on %s: %s", uri, provider, exc)
                return None
        return next((r for r in opt["results"] or [] if r.get(key) and r.get(key) not in opt["tried"]), None)

    async def play_alternative(self, device_id: str, provider: str, item: dict[str, Any]) -> dict[str, Any]:
        key = "id" if provider == "youtube" else "uri"
        opt = self._options.setdefault(device_id, {"provider": provider, "results": [item], "tried": set(), "query": None, "kind": None})
        opt["tried"].add(item[key])
        if provider == "youtube":
            result = await self._play_youtube(device_id, item["id"], item)
            await self._remember("youtube", item["id"], {**item, "kind": "video"})
        else:
            result = await self._play_browser(device_id, "radio", item["uri"], item)
            await self._remember("radio", item["uri"], {**item, "kind": "station"})
        return result

    async def _play_spotify(self, device_id: str, uri: str | None, query: str | None, kind: str | None, shuffle: bool | None) -> dict[str, Any]:
        item: dict[str, Any] | None = None
        uris: list[str] | None = None
        if not uri:
            if not query and kind in ("liked", "collection"):
                uris = await self._safe_spotify(self.spotify.liked_tracks())
                item = {"title": "Liked Songs"}
            elif kind == "playlist":
                item = await self._safe_spotify(self.spotify.find_playlist(query))
                if item and item.get("uri") is None:
                    uris = await self._safe_spotify(self.spotify.liked_tracks())
                elif not item:
                    item = await self._safe_spotify(self.spotify.best_match(query or "", "playlist"))
            else:
                if not query:
                    raise MediaError("What would you like to hear?")
                item = await self._safe_spotify(self.spotify.best_match(query, kind))
            if not item and not uris:
                raise MediaError(f"I couldn't find {query} on Spotify")
            uri = item.get("uri") if item else None
        await self._stop_others(device_id, keep="spotify")
        body: dict[str, Any] = {"action": "load"}
        if uris:
            body["uris"] = uris
        else:
            body["uri"] = uri
        if shuffle is not None:
            body["shuffle"] = shuffle
        await self._agent(device_id, "spotify.control", body)
        return {"provider": "spotify", "uri": uri, "title": (item or {}).get("title"), "subtitle": (item or {}).get("subtitle"),
                "artwork": (item or {}).get("artwork"), "kind": (item or {}).get("kind")}

    async def _safe_spotify(self, coro: Any) -> Any:
        try:
            return await coro
        except SpotifyNotLinked as exc:
            raise MediaError(str(exc)) from exc

    async def _play_youtube(self, device_id: str, video_id: str, meta: dict[str, Any]) -> dict[str, Any]:
        settings = await self.store.get()
        live = self.hub.live.get(device_id)
        native_ok = bool(live and live.agent and live.agent_capabilities.get("mpv"))
        await self._stop_others(device_id, keep="youtube")
        if settings.media.youtube_mode == "native" and native_ok:
            await self._agent(device_id, "mpv.play", {"url": f"https://www.youtube.com/watch?v={video_id}", "meta": meta})
            return {"provider": "youtube", "mode": "native", **_pick(meta)}
        # "direct": streamed through Lumi; "embed": official player, which the display swaps
        # for "direct" by itself when YouTube blocks the video on this address.
        mode = "direct" if settings.media.youtube_mode == "direct" else "embed"
        sent = await self.hub.to_displays(
            device_id,
            {"type": "player", "action": "load", "provider": "youtube", "uri": video_id, "mode": mode, "meta": _pick(meta)},
            only_playback=True,
        )
        if not sent:
            raise MediaError("No display is connected to play the video")
        return {"provider": "youtube", "mode": mode, **_pick(meta)}

    async def _play_browser(self, device_id: str, provider: str, url: str, meta: dict[str, Any]) -> dict[str, Any]:
        await self._stop_others(device_id, keep=provider)
        sent = await self.hub.to_displays(
            device_id,
            {"type": "player", "action": "load", "provider": provider, "uri": url, "meta": meta},
            only_playback=True,
        )
        if not sent:
            raise MediaError("No display is connected to play audio")
        return {"provider": provider, **_pick(meta)}

    async def _stop_others(self, device_id: str, keep: str) -> None:
        live = self.hub.live.get(device_id)
        if not live:
            return
        if keep != "spotify" and live.spotify and live.spotify.get("status") in ("playing", "loading"):
            try:
                await self.hub.agent_rpc(device_id, "spotify.control", {"action": "pause"}, timeout=4)
            except Exception as exc:  # noqa: BLE001
                log.info("pause spotify failed: %s", exc)
        if keep != "youtube" and live.mpv:
            try:
                await self.hub.agent_rpc(device_id, "mpv.control", {"action": "stop"}, timeout=4)
            except Exception as exc:  # noqa: BLE001
                log.info("stop mpv failed: %s", exc)
        if live.browser_player and live.browser_player.get("provider") != keep:
            await self.hub.to_displays(device_id, {"type": "player", "action": "stop"}, only_playback=True)

    # ------------------------------------------------------------------ control
    async def control(self, device_id: str, action: str, value: Any = None) -> dict[str, Any]:
        live = self.hub.live.get(device_id)
        active = live.active_provider if live else None
        if active is None and live:
            # Fall back to whatever has a track loaded.
            if live.spotify and live.spotify.get("track"):
                active = "spotify"
            elif live.browser_player:
                active = live.browser_player.get("provider")
            elif live.mpv:
                active = "mpv"
        if active is None:
            if action == "volume":
                return await self.set_device_volume(device_id, value)
            raise MediaError("Nothing is playing right now")

        if active == "spotify":
            if action == "stop":
                action = "pause"
            body: dict[str, Any] = {"action": action}
            if value is not None:
                body["value"] = value
            await self._agent(device_id, "spotify.control", body)
        elif active == "mpv":
            await self._agent(device_id, "mpv.control", {"action": action, "value": value})
        else:
            sent = await self.hub.to_displays(
                device_id, {"type": "player", "action": action, "value": value}, only_playback=True
            )
            if not sent:
                raise MediaError("The display that is playing is offline")
        return {"provider": active, "action": action}

    async def set_device_volume(self, device_id: str, value: Any) -> dict[str, Any]:
        """Volume with nothing playing: set the device output volume via the agent."""
        try:
            await self._agent(device_id, "system.volume", {"value": value})
        except MediaError:
            await self.hub.to_displays(device_id, {"type": "player", "action": "volume", "value": value})
        return {"provider": None, "action": "volume"}

    def current_volume(self, device_id: str) -> int:
        live = self.hub.live.get(device_id)
        if live:
            if live.active_provider == "spotify" and live.spotify:
                return int(live.spotify.get("volume", 50))
            if live.active_provider == "mpv" and live.mpv:
                return int(live.mpv.get("volume", 50))
            if live.browser_player:
                return int(live.browser_player.get("volume", 50))
        return 50

    def now_playing(self, device_id: str) -> dict[str, Any] | None:
        live = self.hub.live.get(device_id)
        if not live or not live.active_provider:
            return None
        if live.active_provider == "spotify" and live.spotify and live.spotify.get("track"):
            t = live.spotify["track"]
            return {"provider": "spotify", "title": t["name"], "artist": ", ".join(t["artists"]), "album": t["album"], "status": live.spotify["status"]}
        if live.active_provider == "mpv" and live.mpv:
            return {"provider": "youtube", "title": live.mpv.get("title"), "artist": live.mpv.get("channel"), "status": live.mpv.get("status")}
        if live.browser_player:
            b = live.browser_player
            return {"provider": b.get("provider"), "title": b.get("title"), "artist": b.get("subtitle"), "status": b.get("status")}
        return None

    async def _agent(self, device_id: str, method: str, params: dict[str, Any]) -> Any:
        try:
            return await self.hub.agent_rpc(device_id, method, params)
        except AgentUnavailable as exc:
            raise MediaError("The speaker for this display is offline") from exc
        except Exception as exc:  # noqa: BLE001
            raise MediaError(str(exc)) from exc


def _pick(meta: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "title", "subtitle", "channel", "artwork", "duration_s", "artist", "album", "queue", "live")
    return {k: meta[k] for k in keys if k in meta}
