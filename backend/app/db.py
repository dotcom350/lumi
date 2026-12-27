"""SQLite persistence (single shared aiosqlite connection, WAL mode)."""

from __future__ import annotations

import json
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS secrets (
    key TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    room TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    last_seen REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pairing_codes (
    code TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS display_tokens (
    token_hash TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS timers (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL,
    ends_at REAL NOT NULL,
    created_at REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'timer'
);
CREATE TABLE IF NOT EXISTS wallpapers (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_wallpapers (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    duration_s REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS local_tracks (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    artist TEXT NOT NULL DEFAULT '',
    album TEXT NOT NULL DEFAULT '',
    duration_s REAL,
    has_art INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_local_tracks_search ON local_tracks(title, artist, album);
CREATE TABLE IF NOT EXISTS play_history (
    provider TEXT NOT NULL,
    uri TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    subtitle TEXT NOT NULL DEFAULT '',
    artwork TEXT,
    kind TEXT NOT NULL DEFAULT '',
    plays INTEGER NOT NULL DEFAULT 1,
    played_at REAL NOT NULL,
    PRIMARY KEY (provider, uri)
);
CREATE INDEX IF NOT EXISTS idx_play_history_recent ON play_history(played_at DESC);
CREATE TABLE IF NOT EXISTS kiosks (
    id TEXT PRIMARY KEY,
    install_id TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    info TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT '{}',
    device_id TEXT REFERENCES devices(id) ON DELETE SET NULL,
    display_token_hash TEXT,
    approved INTEGER NOT NULL DEFAULT 0,
    locked INTEGER NOT NULL DEFAULT 1,
    brightness INTEGER,
    rev INTEGER NOT NULL DEFAULT 1,
    last_seen REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS playback_resume (
    device_id TEXT PRIMARY KEY,
    command TEXT NOT NULL,
    position_ms INTEGER NOT NULL DEFAULT 0,
    playing INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS search_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    searched_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_history_recent ON search_history(searched_at DESC);
CREATE TABLE IF NOT EXISTS favorites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    uri TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    subtitle TEXT NOT NULL DEFAULT '',
    artwork TEXT,
    added_at REAL NOT NULL,
    UNIQUE (provider, uri)
);
CREATE INDEX IF NOT EXISTS idx_favorites_recent ON favorites(added_at DESC);
CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    config TEXT NOT NULL,
    secret BLOB,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS playlist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    uri TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    subtitle TEXT NOT NULL DEFAULT '',
    artwork TEXT,
    position INTEGER NOT NULL,
    added_at REAL NOT NULL,
    UNIQUE (playlist_id, provider, uri)
);
CREATE INDEX IF NOT EXISTS idx_playlist_items_order ON playlist_items(playlist_id, position);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.executescript(SCHEMA)
        await self._migrate()
        await self._conn.commit()

    async def _migrate(self) -> None:
        """Columns added after a table first shipped (CREATE TABLE IF NOT EXISTS doesn't add them)."""
        assert self._conn is not None
        cols = {r[1] for r in await self._conn.execute_fetchall("PRAGMA table_info(timers)")}
        if "kind" not in cols:
            await self._conn.execute("ALTER TABLE timers ADD COLUMN kind TEXT NOT NULL DEFAULT 'timer'")

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not connected")
        return self._conn

    async def execute(self, sql: str, params: tuple | dict = ()) -> None:
        await self.conn.execute(sql, params)
        await self.conn.commit()

    async def executemany(self, sql: str, rows: list[tuple]) -> None:
        await self.conn.executemany(sql, rows)
        await self.conn.commit()

    async def insert(self, sql: str, params: tuple | dict = ()) -> int:
        """Run an INSERT and return the new row's id."""
        async with self.conn.execute(sql, params) as cur:
            rowid = cur.lastrowid
        await self.conn.commit()
        return int(rowid or 0)

    async def fetchone(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def fetchall(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        async with self.conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


def dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    return json.loads(value)
