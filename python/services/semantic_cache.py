"""Cache de decisão baseado na assinatura semântica dos rankings recuperados.

Não guarda fatos nem respostas livres. O único valor reutilizado é um código
que continua presente nos candidatos oficiais da consulta atual.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from python.utils.config_loader import get_config


class SemanticDecisionCache:
    def __init__(self, db_path: Path | str | None = None) -> None:
        cfg = get_config()
        self.enabled = (
            cfg.get("feature_flags.semantic_cache", True) is True
            and cfg.get("semantic_cache.enabled", True) is True
        )
        self.db_path = Path(
            db_path or (cfg.path("paths.data_dir") / "semantic_cache.sqlite3")
        )
        self.ttl_seconds = float(cfg.get("semantic_cache.ttl_minutes", 10)) * 60
        self.minimum_overlap = float(
            cfg.get("semantic_cache.minimum_rank_overlap", 0.72)
        )
        self.max_entries = int(cfg.get("semantic_cache.max_entries", 5000))
        if self.enabled:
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
                    """CREATE TABLE IF NOT EXISTS semantic_decision_cache (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        query TEXT NOT NULL,
                        ranking_json TEXT NOT NULL,
                        model TEXT NOT NULL,
                        decision TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        created_at REAL NOT NULL
                    )"""
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_semantic_cache_expiry "
                    "ON semantic_decision_cache(expires_at)"
                )
        except sqlite3.Error:
            self.enabled = False

    @staticmethod
    def _rank_overlap(left: list[str], right: list[str]) -> float:
        left = left[:5]
        right = right[:5]
        if not left or not right:
            return 0.0
        weights = {code: 1.0 / rank for rank, code in enumerate(left, start=1)}
        numerator = sum(
            min(weights.get(code, 0.0), 1.0 / rank)
            for rank, code in enumerate(right, start=1)
        )
        denominator = sum(1.0 / rank for rank in range(1, max(len(left), len(right)) + 1))
        return numerator / denominator if denominator else 0.0

    def get(self, ranking: list[str], model: str) -> str | None:
        if not self.enabled or not ranking:
            return None
        now = time.time()
        try:
            with self._connect() as connection:
                connection.execute(
                    "DELETE FROM semantic_decision_cache WHERE expires_at <= ?", (now,)
                )
                rows = connection.execute(
                    "SELECT ranking_json, decision FROM semantic_decision_cache "
                    "WHERE model = ? AND expires_at > ? ORDER BY created_at DESC LIMIT 200",
                    (model, now),
                ).fetchall()
            for ranking_json, decision in rows:
                stored = json.loads(ranking_json)
                if decision not in ranking[:2]:
                    continue
                overlap = self._rank_overlap(stored, ranking)
                same_leader = bool(stored and ranking and stored[0] == ranking[0])
                if overlap >= self.minimum_overlap and same_leader:
                    return str(decision)
        except (sqlite3.Error, ValueError, TypeError):
            return None
        return None

    def set(self, query: str, ranking: list[str], model: str, decision: str) -> None:
        if not self.enabled or not ranking or decision not in ranking:
            return
        now = time.time()
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO semantic_decision_cache"
                    "(query, ranking_json, model, decision, expires_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        query,
                        json.dumps(ranking[:8], ensure_ascii=False),
                        model,
                        decision,
                        now + self.ttl_seconds,
                        now,
                    ),
                )
                connection.execute(
                    "DELETE FROM semantic_decision_cache WHERE id NOT IN "
                    "(SELECT id FROM semantic_decision_cache ORDER BY created_at DESC LIMIT ?)",
                    (self.max_entries,),
                )
        except sqlite3.Error:
            return
