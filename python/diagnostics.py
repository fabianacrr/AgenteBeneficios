#!/usr/bin/env python3
"""Preflight não destrutivo do motor Python e da base oficial."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.index_manifest import IndexManifestService  # noqa: E402
from python.services.vector_service import VectorService  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402
from python.utils.file_utils import read_json  # noqa: E402


def run_diagnostics() -> dict:
    cfg = get_config()
    checks = []

    def add(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "severity": severity})

    base_path = cfg.path("paths.base_conhecimento_file")
    add("python", True, sys.version.split()[0])
    if cfg.get("google_sheets.enabled", False) is True:
        configured_url = str(
            os.getenv("GOOGLE_SHEETS_URL")
            or cfg.get("google_sheets.spreadsheet_url", "")
        ).strip()
        url_match = re.search(r"/spreadsheets/d/([^/]+)", configured_url)
        spreadsheet_id = str(os.getenv("GOOGLE_SHEETS_ID") or "").strip()
        if not spreadsheet_id and url_match:
            spreadsheet_id = url_match.group(1).strip()
        if not spreadsheet_id:
            spreadsheet_id = str(
                cfg.get("google_sheets.spreadsheet_id", "")
            ).strip()
        add(
            "google_sheets_source",
            bool(spreadsheet_id),
            f"configured gid={os.getenv('GOOGLE_SHEETS_GID') or cfg.get('google_sheets.gid', '0')}",
        )
    else:
        spreadsheet = cfg.path("paths.spreadsheet_file")
        add("spreadsheet", spreadsheet.exists(), str(spreadsheet))
    base = read_json(base_path, {"items": []})
    add("official_base", bool(base.get("items")), f"{len(base.get('items', []))} items")

    openai_enabled = cfg.get("openai.enabled", False) is True
    openai_present = bool(os.getenv(cfg.get("openai.api_key_env_var", "OPENAI_API_KEY")))
    add(
        "openai_configuration",
        not openai_enabled or openai_present,
        "configured" if openai_present else "disabled or key missing; local fallback remains available",
        "warning",
    )

    try:
        vector = VectorService()
        add("vector_backend", vector.backend is not None, vector.backend_name)
        manifest = IndexManifestService().validate(
            collection=vector.collection_name,
            backend=vector.backend_name,
            embedding_model=cfg.get("vector_search.embedding_model"),
        )
        # Em desenvolvimento o índice desatualizado permite diagnóstico e
        # fallback local. Em produção, usar coleção errada ou vazia não pode
        # degradar silenciosamente todas as respostas.
        fingerprint_severity = "error" if cfg.environment == "production" else "warning"
        add(
            "vector_fingerprint",
            manifest["valid"],
            manifest["reason"],
            fingerprint_severity,
        )
    except Exception as exc:
        add("vector_backend", False, f"{type(exc).__name__}: {exc}")

    hard_failures = [item for item in checks if not item["ok"] and item["severity"] == "error"]
    return {
        "ok": not hard_failures,
        "environment": cfg.environment,
        "checks": checks,
    }


if __name__ == "__main__":
    report = run_diagnostics()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
