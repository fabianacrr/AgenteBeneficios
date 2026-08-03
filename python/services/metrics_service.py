"""Métricas locais em JSONL e snapshot Prometheus sem dependência externa."""
from __future__ import annotations

import threading
import os
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timezone

from python.utils.config_loader import get_config
from python.utils.file_utils import append_jsonl
from python.utils.request_context import current_correlation_id


class MetricsService:
    _lock = threading.Lock()
    _counters: Counter[str] = Counter()
    _duration_sums: Counter[str] = Counter()

    def __init__(self) -> None:
        self.cfg = get_config()
        self.enabled = (
            self.cfg.get("feature_flags.metrics", True) is True
            and self.cfg.get("observability.enabled", True) is True
        )
        self.metrics_path = self.cfg.path("paths.metrics_file")
        self.prometheus_path = self.cfg.path("paths.metrics_prometheus_file")
        self.db_path = self.cfg.path("paths.metrics_db_file")
        if self.enabled:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with self._connect() as connection:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS metrics "
                        "(name TEXT PRIMARY KEY, value REAL NOT NULL)"
                    )
            except sqlite3.Error:
                pass

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=3)
        connection.execute("PRAGMA busy_timeout = 3000")
        return connection

    @staticmethod
    def _safe_label(value: object) -> str:
        return str(value or "unknown").replace('"', "'").replace("\n", " ")

    def record(self, response, user_id: str, query: str) -> None:
        if not self.enabled:
            return
        timings = dict(getattr(response, "metrics", {}) or {})
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "correlation_id": (
                getattr(response, "correlation_id", None) or current_correlation_id()
            ),
            "user_id": user_id,
            "query": query,
            "decision_source": response.decision_source,
            "matched": response.matched,
            "fallback": response.fallback,
            "match_rejected": response.decision_status == "MATCH_REJEITADO",
            "cache_hit": response.cache_hit,
            "semantic_cache_hit": getattr(response, "semantic_cache_hit", False),
            "human_query": response.fallback,
            **timings,
        }
        append_jsonl(self.metrics_path, record)
        counters: Counter[str] = Counter()
        durations: Counter[str] = Counter()
        counters["requests_total"] += 1
        if response.fallback:
            counters["fallbacks_total"] += 1
            counters["human_queries_total"] += 1
        if response.decision_status == "MATCH_REJEITADO":
            counters["match_rejected_total"] += 1
        if response.cache_hit:
            counters["cache_hits_total"] += 1
        if getattr(response, "semantic_cache_hit", False):
            counters["semantic_cache_hits_total"] += 1
        if response.decision_source == "rag_openai_fallback":
            counters["openai_errors_total"] += 1
        for name, value in timings.items():
            if name.endswith("_ms"):
                durations[f"{name}_sum"] += float(value or 0.0)
        with self._lock:
            try:
                with self._connect() as connection:
                    for name, value in {**counters, **durations}.items():
                        connection.execute(
                            "INSERT INTO metrics(name, value) VALUES (?, ?) "
                            "ON CONFLICT(name) DO UPDATE SET value = value + excluded.value",
                            (name, float(value)),
                        )
            except sqlite3.Error:
                return
            self._write_prometheus()

    def _write_prometheus(self) -> None:
        if not self.cfg.get("observability.prometheus_snapshot_enabled", True):
            return
        self.prometheus_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as connection:
                values = connection.execute(
                    "SELECT name, value FROM metrics ORDER BY name"
                ).fetchall()
        except sqlite3.Error:
            return
        lines = [
            "# AgenteBeneficios local metrics snapshot",
            *(f"agente_beneficios_{name} {value:.6f}" for name, value in values),
        ]
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.prometheus_path.parent,
                prefix=".metrics.",
                suffix=".tmp",
                delete=False,
            ) as target:
                temporary_path = target.name
                target.write("\n".join(lines) + "\n")
            os.replace(temporary_path, self.prometheus_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)
