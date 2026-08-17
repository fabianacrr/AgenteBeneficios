"""Fingerprint da fonte oficial e do índice vetorial por ambiente."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from python.utils.config_loader import get_config
from python.utils.file_utils import read_json, write_json


def file_sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class IndexManifestService:
    def __init__(self) -> None:
        self.cfg = get_config()
        self.path = self.cfg.path("paths.vector_manifest_file")

    def current_fingerprint(self) -> dict:
        base_path = self.cfg.path("paths.base_conhecimento_file")
        base = read_json(base_path, {}) or {}
        source_type = str(base.get("source_type") or "excel")
        return {
            "source_type": source_type,
            "source_sha256": (
                base.get("source_sha256")
                if source_type == "google_sheets"
                else file_sha256(self.cfg.path("paths.spreadsheet_file"))
            ),
            "base_sha256": file_sha256(base_path),
        }

    def write(self, *, collection: str, backend: str, item_count: int) -> dict:
        record = {
            "schema_version": 2,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "environment": self.cfg.environment,
            "collection": collection,
            "backend": backend,
            "embedding_model": self.cfg.get("vector_search.embedding_model"),
            "item_count": item_count,
            **self.current_fingerprint(),
        }
        write_json(self.path, record)
        return record

    def validate(
        self,
        *,
        collection: str | None = None,
        backend: str | None = None,
        embedding_model: str | None = None,
    ) -> dict:
        manifest = read_json(self.path, None)
        current = self.current_fingerprint()
        if not manifest:
            return {"valid": False, "reason": "manifest_missing", **current}
        reasons = []
        if manifest.get("environment") != self.cfg.environment:
            reasons.append("environment_changed")
        for key, value in current.items():
            if manifest.get(key) != value:
                reasons.append(f"{key}_changed")
        if collection and manifest.get("collection") != collection:
            reasons.append("collection_changed")
        if backend and manifest.get("backend") != backend:
            reasons.append("backend_changed")
        if embedding_model and manifest.get("embedding_model") != embedding_model:
            reasons.append("embedding_model_changed")
        return {
            "valid": not reasons,
            "reason": ",".join(reasons) if reasons else "up_to_date",
            "manifest": manifest,
            **current,
        }
