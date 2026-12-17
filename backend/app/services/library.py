"""Search history and favorites.

Both are small, install-wide libraries backing the display's search screen. They
hold no personal data beyond what the user typed or starred, and both are fully
clearable from the UI.
"""

from __future__ import annotations

import time
from typing import Any

from ..db import Database

SEARCH_HISTORY_MAX = 50
FAVORITES_MAX = 500
PLAYLISTS_MAX = 100
PLAYLIST_ITEMS_MAX = 500


class SearchHistory:
    """Recent text searches, newest first, one row per distinct query."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(self, query: str) -> None:
        q = (query or "").strip()
        if not q or len(q) > 200:
            return
        # One row per distinct query; a repeat bumps it to the top.
        await self.db.execute("DELETE FROM search_history WHERE query = ? COLLATE NOCASE", (q,))
        await self.db.execute("INSERT INTO search_history(query, searched_at) VALUES(?, ?)", (q, time.time()))
        await self.db.execute(
            "DELETE FROM search_history WHERE id NOT IN "
            "(SELECT id FROM search_history ORDER BY searched_at DESC LIMIT ?)",
            (SEARCH_HISTORY_MAX,),
        )

    async def list(self, limit: int = 20) -> list[dict[str, Any]]:
        return await self.db.fetchall(
            "SELECT id, query, searched_at FROM search_history ORDER BY searched_at DESC LIMIT ?",
            (limit,),
        )

    async def delete(self, entry_id: int) -> None:
        await self.db.execute("DELETE FROM search_history WHERE id = ?", (entry_id,))

    async def clear(self) -> None:
        await self.db.execute("DELETE FROM search_history")


class Favorites:
    """Starred, playable media items (track, album, playlist, video, radio, local)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _out(self, r: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "provider": r["provider"],
            "kind": r["kind"],
            "uri": r["uri"],
            "title": r["title"],
            "subtitle": r["subtitle"],
            "artwork": r["artwork"],
            "added_at": r["added_at"],
        }

    async def add(self, item: dict[str, Any]) -> dict[str, Any]:
        provider = (item.get("provider") or "").strip()
        uri = (item.get("uri") or "").strip()
        if not provider or not uri:
            raise ValueError("provider and uri are required")
        await self.db.execute(
            "INSERT INTO favorites(provider, kind, uri, title, subtitle, artwork, added_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(provider, uri) DO UPDATE SET "
            "title = excluded.title, subtitle = excluded.subtitle, artwork = excluded.artwork",
            (provider, item.get("kind") or "", uri, item.get("title") or "",
             item.get("subtitle") or "", item.get("artwork"), time.time()),
        )
        await self.db.execute(
            "DELETE FROM favorites WHERE id NOT IN "
            "(SELECT id FROM favorites ORDER BY added_at DESC LIMIT ?)",
            (FAVORITES_MAX,),
        )
        row = await self.db.fetchone("SELECT * FROM favorites WHERE provider = ? AND uri = ?", (provider, uri))
        return self._out(row) if row else {}

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM favorites ORDER BY added_at DESC LIMIT ?", (limit,))
        return [self._out(r) for r in rows]

    async def uris(self) -> list[str]:
        """'provider:uri' keys of every favorite, so the UI can mark starred items."""
        rows = await self.db.fetchall("SELECT provider, uri FROM favorites")
        return [f"{r['provider']}:{r['uri']}" for r in rows]

    async def remove(self, provider: str, uri: str) -> None:
        await self.db.execute("DELETE FROM favorites WHERE provider = ? AND uri = ?", (provider, uri))


class Playlists:
    """User-made playlists: named, ordered collections of any playable item, install-wide."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _item(self, r: dict[str, Any]) -> dict[str, Any]:
        return {"id": r["id"], "provider": r["provider"], "kind": r["kind"], "uri": r["uri"],
                "title": r["title"], "subtitle": r["subtitle"], "artwork": r["artwork"], "position": r["position"]}

    async def create(self, name: str) -> dict[str, Any]:
        name = (name or "").strip()
        if not name:
            raise ValueError("A playlist name is required")
        if len(name) > 120:
            name = name[:120]
        now = time.time()
        new_id = await self.db.insert("INSERT INTO playlists(name, created_at, updated_at) VALUES(?,?,?)", (name, now, now))
        await self.db.execute(
            "DELETE FROM playlists WHERE id NOT IN (SELECT id FROM playlists ORDER BY updated_at DESC LIMIT ?)",
            (PLAYLISTS_MAX,),
        )
        row = await self.db.fetchone("SELECT * FROM playlists WHERE id = ?", (new_id,))
        return await self._summary(dict(row)) if row else {}

    async def _summary(self, p: dict[str, Any]) -> dict[str, Any]:
        rows = await self.db.fetchall(
            "SELECT artwork FROM playlist_items WHERE playlist_id = ? AND artwork IS NOT NULL ORDER BY position LIMIT 4",
            (p["id"],),
        )
        count = await self.db.fetchone("SELECT COUNT(*) AS n FROM playlist_items WHERE playlist_id = ?", (p["id"],))
        return {"id": p["id"], "name": p["name"], "count": count["n"] if count else 0,
                "artwork": [r["artwork"] for r in rows], "created_at": p["created_at"], "updated_at": p["updated_at"]}

    async def list(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM playlists ORDER BY updated_at DESC")
        return [await self._summary(dict(r)) for r in rows]

    async def get(self, playlist_id: int) -> dict[str, Any] | None:
        p = await self.db.fetchone("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
        if not p:
            return None
        items = await self.db.fetchall("SELECT * FROM playlist_items WHERE playlist_id = ? ORDER BY position", (playlist_id,))
        return {"id": p["id"], "name": p["name"], "created_at": p["created_at"], "updated_at": p["updated_at"],
                "items": [self._item(r) for r in items]}

    async def items(self, playlist_id: int) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM playlist_items WHERE playlist_id = ? ORDER BY position", (playlist_id,))
        return [self._item(r) for r in rows]

    async def find_by_name(self, name: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM playlists WHERE name = ? COLLATE NOCASE ORDER BY updated_at DESC LIMIT 1", ((name or "").strip(),))
        return dict(row) if row else None

    async def rename(self, playlist_id: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("A playlist name is required")
        await self.db.execute("UPDATE playlists SET name = ?, updated_at = ? WHERE id = ?", (name[:120], time.time(), playlist_id))

    async def delete(self, playlist_id: int) -> None:
        await self.db.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

    async def add_item(self, playlist_id: int, item: dict[str, Any]) -> dict[str, Any] | None:
        provider = (item.get("provider") or "").strip()
        uri = (item.get("uri") or "").strip()
        if not provider or not uri:
            raise ValueError("provider and uri are required")
        if not await self.db.fetchone("SELECT 1 FROM playlists WHERE id = ?", (playlist_id,)):
            return None
        row = await self.db.fetchone("SELECT MAX(position) AS m FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        pos = (row["m"] + 1) if row and row["m"] is not None else 0
        await self.db.execute(
            "INSERT INTO playlist_items(playlist_id, provider, kind, uri, title, subtitle, artwork, position, added_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(playlist_id, provider, uri) DO UPDATE SET "
            "title = excluded.title, subtitle = excluded.subtitle, artwork = excluded.artwork",
            (playlist_id, provider, item.get("kind") or "", uri, item.get("title") or "",
             item.get("subtitle") or "", item.get("artwork"), pos, time.time()),
        )
        await self.db.execute(
            "DELETE FROM playlist_items WHERE playlist_id = ? AND id NOT IN "
            "(SELECT id FROM playlist_items WHERE playlist_id = ? ORDER BY position LIMIT ?)",
            (playlist_id, playlist_id, PLAYLIST_ITEMS_MAX),
        )
        await self.db.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (time.time(), playlist_id))
        got = await self.db.fetchone("SELECT * FROM playlist_items WHERE playlist_id = ? AND provider = ? AND uri = ?", (playlist_id, provider, uri))
        return self._item(got) if got else None

    async def remove_item(self, playlist_id: int, provider: str, uri: str) -> None:
        await self.db.execute("DELETE FROM playlist_items WHERE playlist_id = ? AND provider = ? AND uri = ?", (playlist_id, provider, uri))
        await self.db.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (time.time(), playlist_id))
