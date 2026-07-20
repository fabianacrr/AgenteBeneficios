"""Cache persistente e curto para decisões do classificador OpenAI."""
from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

from python.utils.config_loader import get_config


class DecisionCache:
    def __init__(self, db_path: Path | str | None = None, ttl_minutes: float | None = None):
        cfg = get_config()
        self.db_path = Path(db_path or (cfg.path("paths.data_dir") / "decision_cache.sqlite3"))
        configured_ttl = cfg.get("openai.cache_ttl_minutes", 5)
        self.ttl_seconds = float(configured_ttl if ttl_minutes is None else ttl_minutes) * 60
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=2)
        connection.execute("PRAGMA busy_timeout = 2000")
        return connection

    def _initialize(self) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS decision_cache (
                        cache_key TEXT PRIMARY KEY,
                        decision TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    )"""
                )
        except sqlite3.Error:
            pass

    @staticmethod
    def _key(user_id: str, normalized_query: str, candidate_codes: list[str], model: str) -> str:
        value = "\u241f".join([user_id, normalized_query, ",".join(candidate_codes), model])
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def get(self, user_id: str, normalized_query: str, candidate_codes: list[str], model: str) -> str | None:
        if self.ttl_seconds <= 0:
            return None
        cache_key = self._key(user_id, normalized_query, candidate_codes, model)
        now = time.time()
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT decision, expires_at FROM decision_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if row is None:
                    return None
                if row[1] <= now:
                    connection.execute("DELETE FROM decision_cache WHERE cache_key = ?", (cache_key,))
                    return None
                return str(row[0])
        except sqlite3.Error:
            return None

    def set(
        self,
        user_id: str,
        normalized_query: str,
        candidate_codes: list[str],
        model: str,
        decision: str,
    ) -> None:
        if self.ttl_seconds <= 0:
            return
        cache_key = self._key(user_id, normalized_query, candidate_codes, model)
        try:
            with self._connect() as connection:
                connection.execute(
                    """INSERT INTO decision_cache(cache_key, decision, expires_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(cache_key) DO UPDATE SET
                           decision = excluded.decision,
                           expires_at = excluded.expires_at""",
                    (cache_key, decision, time.time() + self.ttl_seconds),
                )
        except sqlite3.Error:
            pass
