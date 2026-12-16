"""Database-backed settings with typed defaults, plus encrypted secrets."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from ..db import Database, dumps, loads
from ..models import SETTINGS_SECTIONS, Settings
from ..security import Vault

Listener = Callable[[Settings], Awaitable[None]]


class SettingsStore:
    def __init__(self, db: Database, vault: Vault) -> None:
        self.db = db
        self.vault = vault
        self._cache: Settings | None = None
        self._listeners: list[Listener] = []

    def on_change(self, listener: Listener) -> None:
        self._listeners.append(listener)

    async def get(self) -> Settings:
        if self._cache is None:
            rows = await self.db.fetchall("SELECT key, value FROM settings")
            raw = {r["key"]: loads(r["value"], {}) for r in rows if r["key"] in SETTINGS_SECTIONS}
            # Unknown/invalid keys fall back to defaults instead of crashing boot.
            merged: dict[str, Any] = {}
            defaults = Settings()
            for section in SETTINGS_SECTIONS:
                base = getattr(defaults, section).model_dump()
                base.update(raw.get(section, {}))
                merged[section] = base
            try:
                self._cache = Settings.model_validate(merged)
            except Exception:
                self._cache = defaults
        return self._cache

    async def update(self, patch: dict[str, dict[str, Any]]) -> Settings:
        current = (await self.get()).model_dump()
        for section, values in patch.items():
            if section not in SETTINGS_SECTIONS:
                raise ValueError(f"Unknown settings section: {section}")
            if not isinstance(values, dict):
                raise ValueError(f"Section {section} must be an object")
            current[section].update(values)
        validated = Settings.model_validate(current)
        for section in patch:
            await self.db.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (section, dumps(getattr(validated, section).model_dump())),
            )
        self._cache = validated
        for listener in self._listeners:
            await listener(validated)
        return validated

    async def replace(self, data: dict[str, Any]) -> Settings:
        """Used by restore: validate the full document then persist it."""
        validated = Settings.model_validate(data)
        return await self.update(validated.model_dump())

    # -- secrets -----------------------------------------------------------
    async def set_secret(self, key: str, value: str | None) -> None:
        if value is None or value == "":
            await self.db.execute("DELETE FROM secrets WHERE key = ?", (key,))
            return
        await self.db.execute(
            "INSERT INTO secrets(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, self.vault.encrypt(value)),
        )

    async def get_secret(self, key: str) -> str | None:
        row = await self.db.fetchone("SELECT value FROM secrets WHERE key = ?", (key,))
        if not row:
            return None
        return self.vault.decrypt(row["value"])

    async def has_secret(self, key: str) -> bool:
        return await self.db.fetchone("SELECT 1 FROM secrets WHERE key = ?", (key,)) is not None
