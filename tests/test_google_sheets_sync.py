import json
from pathlib import Path

import pytest

import python.services.google_sheets_sync as sync_module
import python.services.sync_service as base_sync_module
from python.services.google_sheets_sync import GoogleSheetsSyncService
from python.services.sync_service import SyncService, SyncValidationError
from python.services.vector_service import _ChromaBackend


CSV = (
    "codigo,categoria,pergunta,resposta,palavras_chave,intent_id\n"
    "VA001,vale_alimentacao,Quando cai?,Dia 1,vale/data,data_pagamento\n"
).encode()


def service_at(tmp_path, fetcher=lambda: CSV):
    service = GoogleSheetsSyncService(fetcher=fetcher)
    service.state_path = tmp_path / "state.json"
    service.lock_path = tmp_path / "sync.lock"
    service.log_path = tmp_path / "sync.jsonl"
    return service


def test_csv_is_mapped_to_existing_schema():
    rows = GoogleSheetsSyncService._parse(CSV)
    assert rows == [{
        "row_number": 2,
        "code": "VA001",
        "category": "vale_alimentacao",
        "question": "Quando cai?",
        "answer": "Dia 1",
        "keywords": ["vale/data"],
        "intent_id": "data_pagamento",
    }]


def test_spreadsheet_id_is_extracted_from_visible_settings_url(monkeypatch):
    monkeypatch.delenv("GOOGLE_SHEETS_ID", raising=False)
    service = GoogleSheetsSyncService(fetcher=lambda: CSV)
    assert service._spreadsheet_id() == "1EZZTP6ObBFLmBAcDNF1EjZb2y86EjS363eNknbB_onY"


def test_service_account_auth_uses_default_credentials_without_json(monkeypatch):
    captured = {}

    class FakeSession:
        def __init__(self, credentials):
            captured["credentials"] = credentials

        def get(self, url, timeout):
            captured["url"] = url
            captured["timeout"] = timeout
            return type("Response", (), {
                "status_code": 200,
                "json": lambda self: {"values": [["codigo"], ["VA001"]]},
            })()

    def fake_default(scopes):
        captured["scopes"] = scopes
        return "default-credentials", None

    monkeypatch.setenv("GOOGLE_SHEETS_AUTH_MODE", "service_account")
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.setattr(sync_module.google.auth, "default", fake_default)
    monkeypatch.setattr(sync_module, "AuthorizedSession", FakeSession)

    payload = GoogleSheetsSyncService(fetcher=lambda: CSV)._download_with_service_account()

    assert payload == b"codigo\r\nVA001\r\n"
    assert captured["credentials"] == "default-credentials"
    assert captured["scopes"] == ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    assert "values/%27P%C3%A1gina1%27%21A%3AZ" in captured["url"]


def test_service_account_auth_uses_json_when_configured(monkeypatch):
    captured = {}
    credentials_from_json = object()

    class FakeCredentials:
        @staticmethod
        def from_service_account_info(info, scopes):
            captured["info"] = info
            captured["scopes"] = scopes
            return credentials_from_json

    class FakeSession:
        def __init__(self, credentials):
            captured["credentials"] = credentials

        def get(self, url, timeout):
            return type("Response", (), {
                "status_code": 200,
                "json": lambda self: {"values": [["codigo"], ["VA001"]]},
            })()

    monkeypatch.setenv("GOOGLE_SHEETS_AUTH_MODE", "service_account")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", '{"client_email":"agentebeneficio@example.com"}')
    monkeypatch.setattr(sync_module, "service_account", type("ServiceAccount", (), {"Credentials": FakeCredentials}))
    monkeypatch.setattr(sync_module.google.auth, "default", lambda scopes: (_ for _ in ()).throw(AssertionError("ADC should not be used")))
    monkeypatch.setattr(sync_module, "AuthorizedSession", FakeSession)

    GoogleSheetsSyncService(fetcher=lambda: CSV)._download_with_service_account()

    assert captured["credentials"] is credentials_from_json
    assert captured["info"] == {"client_email": "agentebeneficio@example.com"}
    assert captured["scopes"] == ["https://www.googleapis.com/auth/spreadsheets.readonly"]


def test_same_hash_does_not_sync_or_embed(tmp_path, monkeypatch):
    calls = []

    class FakeSync:
        def run_rows(self, rows, **kwargs):
            calls.append((rows, kwargs))
            return {
                "published": True,
                "total_rows": 1,
                "added_codes": ["VA001"],
                "changed_codes": [],
                "removed_codes": [],
                "vector_update_mode": "incremental",
            }

    monkeypatch.setattr(sync_module, "SyncService", FakeSync)
    service = service_at(tmp_path)
    first = service.sync_once()
    second = service.sync_once()
    assert first["status"] == "updated"
    assert second["status"] == "unchanged"
    assert len(calls) == 1


def test_invalid_sheet_keeps_last_valid_state(tmp_path, monkeypatch):
    previous = {
        "schema_version": 2,
        "environments": {"development": {"last_valid_sha256": "valid-old-hash"}},
    }
    (tmp_path / "state.json").write_text(json.dumps(previous), encoding="utf-8")

    class InvalidSync:
        def run_rows(self, rows, **kwargs):
            raise SyncValidationError({
                "errors": 1,
                "issues": [{"rule": "resposta_vazia", "row": 2}],
            })

    monkeypatch.setattr(sync_module, "SyncService", InvalidSync)
    result = service_at(tmp_path).sync_once()
    assert result["status"] == "validation_rejected"
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["environments"]["development"]["last_valid_sha256"] == "valid-old-hash"


def test_unavailable_sheet_is_non_fatal_and_keeps_state(tmp_path):
    state = {
        "schema_version": 2,
        "environments": {"development": {"last_valid_sha256": "valid-old-hash"}},
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def unavailable():
        raise RuntimeError("offline")

    result = service_at(tmp_path, unavailable).sync_once()
    assert result["ok"] is False
    assert result["status"] == "unavailable_or_failed"
    assert json.loads((tmp_path / "state.json").read_text()) == state


def test_fresh_lock_prevents_concurrent_sync(tmp_path):
    service = service_at(tmp_path)
    service.lock_path.write_text("123", encoding="utf-8")
    result = service.sync_once()
    assert result == {"ok": True, "status": "already_running"}


def test_chroma_incremental_embeds_only_added_or_changed_documents():
    embedded = []
    deleted = []
    upserted = []

    class Provider:
        def embed(self, texts):
            embedded.extend(texts)
            return [[0.1, 0.2] for _ in texts]

    class Collection:
        def delete(self, ids):
            deleted.extend(ids)

        def upsert(self, **kwargs):
            upserted.extend(kwargs["ids"])

    backend = _ChromaBackend.__new__(_ChromaBackend)
    backend.embedding_provider = Provider()
    backend.collection = Collection()
    backend.incremental_index(
        {"VA002": "documento alterado"},
        {"VA002": {"code": "VA002"}},
        ["VA003"],
        {"VA001": "inalterado", "VA002": "documento alterado"},
    )
    assert embedded == ["documento alterado"]
    assert upserted == ["VA002"]
    assert deleted == ["VA003"]


class TempConfig:
    environment = "test"

    def __init__(self, root: Path):
        self.root = root

    def path(self, key):
        names = {
            "paths.base_conhecimento_file": "base.json",
            "paths.sync_report_file": "report.json",
            "paths.vector_manifest_file": "manifest.json",
            "paths.spreadsheet_file": "source.xlsx",
        }
        return self.root / names[key]

    def get(self, key, default=None):
        return default


def knowledge_row(code, question, answer="Resposta oficial"):
    return {
        "row_number": int(code[-1]) + 1,
        "code": code,
        "category": "vale_alimentacao",
        "question": question,
        "answer": answer,
        "keywords": ["vale"],
        "intent_id": "consultar_data_pagamento",
    }


def test_sync_computes_add_change_remove_and_publishes_atomically(tmp_path, monkeypatch):
    previous = {
        "items": [
            {**knowledge_row("VA001", "Pergunta antiga"), "row_number": 2},
            {**knowledge_row("VA003", "Será removida"), "row_number": 4},
        ]
    }
    (tmp_path / "base.json").write_text(json.dumps(previous), encoding="utf-8")
    captured = {}

    class FakeVector:
        collection_name = "test_collection"
        backend_name = "chromadb_openai"

        def update_index_incremental(self, **kwargs):
            captured.update(kwargs)

    class FakeManifest:
        def write(self, **kwargs):
            captured["manifest"] = kwargs

    monkeypatch.setattr(base_sync_module, "VectorService", FakeVector)
    monkeypatch.setattr("python.services.index_manifest.IndexManifestService", FakeManifest)
    service = SyncService()
    service.cfg = TempConfig(tmp_path)
    report = service.run_rows(
        [
            knowledge_row("VA001", "Pergunta alterada"),
            knowledge_row("VA002", "Pergunta adicionada"),
        ],
        source_name="google_sheets:test:0",
        source_type="google_sheets",
        source_sha256="new-hash",
        incremental=True,
    )
    assert report["added_codes"] == ["VA002"]
    assert report["changed_codes"] == ["VA001"]
    assert report["removed_codes"] == ["VA003"]
    assert [item["code"] for item in captured["upsert_items"]] == ["VA002", "VA001"]
    assert captured["removed_codes"] == ["VA003"]
    published = json.loads((tmp_path / "base.json").read_text())
    assert published["source_sha256"] == "new-hash"
    assert {item["code"] for item in published["items"]} == {"VA001", "VA002"}


def test_invalid_version_does_not_replace_previous_base(tmp_path):
    previous = {"items": [{**knowledge_row("VA001", "Versão válida"), "row_number": 2}]}
    base_path = tmp_path / "base.json"
    base_path.write_text(json.dumps(previous), encoding="utf-8")
    service = SyncService()
    service.cfg = TempConfig(tmp_path)
    invalid = knowledge_row("VA001", "Pergunta sem resposta", answer="")
    with pytest.raises(SyncValidationError):
        service.run_rows(
            [invalid],
            source_name="google_sheets:test:0",
            source_type="google_sheets",
            source_sha256="invalid-hash",
            incremental=True,
        )
    assert json.loads(base_path.read_text()) == previous
