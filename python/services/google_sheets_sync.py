"""Sincronização segura do Google Sheets como fonte oficial da base."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:
    import google.auth
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
except ImportError:
    google = None
    service_account = None
    AuthorizedSession = None

from python.services.sync_service import (
    SyncService,
    SyncValidationError,
    canonical_rows_from_records,
)
from python.utils.config_loader import get_config
from python.utils.file_utils import append_jsonl, read_json, write_json


class SyncAlreadyRunning(RuntimeError):
    pass


class GoogleSheetsSyncService:
    def __init__(self, *, fetcher=None, clock=None):
        self.cfg = get_config()
        self.fetcher = fetcher or self._download_csv
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.state_path = self.cfg.path("paths.google_sheets_sync_state_file")
        self.lock_path = self.cfg.path("paths.google_sheets_sync_lock_file")
        self.log_path = self.cfg.path("paths.google_sheets_sync_log_file")

    def _spreadsheet_id(self) -> str:
        environment_id = str(os.getenv("GOOGLE_SHEETS_ID") or "").strip()
        if environment_id:
            return environment_id
        configured_url = str(
            os.getenv("GOOGLE_SHEETS_URL")
            or self.cfg.get("google_sheets.spreadsheet_url", "")
        ).strip()
        match = re.search(r"/spreadsheets/d/([^/]+)", configured_url)
        if match:
            return match.group(1).strip()
        # Compatibilidade com configurações anteriores que guardavam só o ID.
        return str(self.cfg.get("google_sheets.spreadsheet_id", "")).strip()

    def _gid(self) -> str:
        return str(
            os.getenv("GOOGLE_SHEETS_GID")
            or self.cfg.get("google_sheets.gid", "0")
        ).strip()

    def _download_csv(self) -> bytes:
        auth_mode = str(
            os.getenv("GOOGLE_SHEETS_AUTH_MODE")
            or self.cfg.get("google_sheets.auth_mode", "public")
        ).strip().lower()
        if auth_mode == "service_account":
            return self._download_with_service_account()
        if auth_mode != "public":
            raise RuntimeError(f"Modo de autenticação Google inválido: {auth_mode}")
        spreadsheet_id = self._spreadsheet_id()
        if not spreadsheet_id:
            raise RuntimeError("GOOGLE_SHEETS_ID não configurado")
        url = (
            "https://docs.google.com/spreadsheets/d/"
            f"{spreadsheet_id}/export?format=csv&gid={self._gid()}"
        )
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "AgenteBeneficios-KnowledgeSync/1.0"},
        )
        timeout = float(self.cfg.get("google_sheets.request_timeout_seconds", 20))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read(
                    int(self.cfg.get("google_sheets.max_download_bytes", 5_000_000)) + 1
                )
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Google Sheets indisponível: {exc}") from exc
        max_bytes = int(self.cfg.get("google_sheets.max_download_bytes", 5_000_000))
        if len(payload) > max_bytes:
            raise RuntimeError("Planilha excede o limite de download configurado")
        return payload

    def _download_with_service_account(self) -> bytes:
        """Lê uma planilha privada com escopo estritamente somente leitura."""
        if google is None or service_account is None or AuthorizedSession is None:
            raise RuntimeError(
                "google-auth não instalado para GOOGLE_SHEETS_AUTH_MODE=service_account"
            )

        raw_credentials = str(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        if raw_credentials.startswith("{"):
            credentials = service_account.Credentials.from_service_account_info(
                json.loads(raw_credentials),
                scopes=scopes,
            )
        elif raw_credentials:
            credential_path = Path(raw_credentials).expanduser()
            credentials = service_account.Credentials.from_service_account_info(
                json.loads(credential_path.read_text(encoding="utf-8")),
                scopes=scopes,
            )
        else:
            credentials, _ = google.auth.default(scopes=scopes)
        worksheet = str(
            os.getenv("GOOGLE_SHEETS_WORKSHEET")
            or self.cfg.get("google_sheets.worksheet_name", "Página1")
        ).strip()
        cell_range = urllib.parse.quote(f"'{worksheet}'!A:Z", safe="")
        url = (
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{self._spreadsheet_id()}/values/{cell_range}?majorDimension=ROWS"
        )
        timeout = float(self.cfg.get("google_sheets.request_timeout_seconds", 20))
        response = AuthorizedSession(credentials).get(url, timeout=timeout)
        if response.status_code != 200:
            raise RuntimeError(
                f"Google Sheets API retornou HTTP {response.status_code}"
            )
        values = response.json().get("values", [])
        if not values:
            raise RuntimeError("Google Sheets API retornou a aba vazia")
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerows(values)
        payload = output.getvalue().encode("utf-8")
        max_bytes = int(self.cfg.get("google_sheets.max_download_bytes", 5_000_000))
        if len(payload) > max_bytes:
            raise RuntimeError("Planilha excede o limite de download configurado")
        return payload

    @staticmethod
    def _parse(payload: bytes) -> list[dict]:
        text = payload.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("Google Sheets não retornou cabeçalho")
        records = list(reader)
        if not records:
            raise ValueError("Google Sheets não possui registros")
        return canonical_rows_from_records(records)

    @contextmanager
    def _exclusive_lock(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        stale_seconds = int(self.cfg.get("google_sheets.lock_stale_seconds", 600))
        if self.lock_path.exists():
            age = time.time() - self.lock_path.stat().st_mtime
            if age > stale_seconds:
                self.lock_path.unlink(missing_ok=True)
        try:
            descriptor = os.open(
                self.lock_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError as exc:
            raise SyncAlreadyRunning("Sincronização já está em andamento") from exc
        try:
            os.write(descriptor, f"{os.getpid()}\n".encode())
            os.close(descriptor)
            yield
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass
            self.lock_path.unlink(missing_ok=True)

    def _log(self, event: str, **details) -> None:
        append_jsonl(self.log_path, {
            "timestamp": self.clock().isoformat(),
            "event": event,
            **details,
        })
        try:
            os.chmod(self.log_path, 0o600)
        except OSError:
            pass

    def sync_once(self) -> dict:
        started = time.perf_counter()
        if self.cfg.get("google_sheets.enabled", False) is not True:
            return {"ok": True, "status": "disabled"}
        try:
            with self._exclusive_lock():
                self._log("google_sheets_sync_started")
                payload = self.fetcher()
                remote_hash = hashlib.sha256(payload).hexdigest()
                state = read_json(self.state_path, {}) or {}
                environment = self.cfg.environment
                environment_state = (
                    state.get("environments", {}).get(environment, {})
                    if isinstance(state.get("environments", {}), dict)
                    else {}
                )
                previous_hash = environment_state.get("last_valid_sha256")
                if remote_hash == previous_hash:
                    result = {
                        "ok": True,
                        "status": "unchanged",
                        "previous_hash": previous_hash,
                        "new_hash": remote_hash,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    }
                    self._log("google_sheets_sync_unchanged", **result)
                    return result

                rows = self._parse(payload)
                report = SyncService().run_rows(
                    rows,
                    source_name=f"google_sheets:{self._spreadsheet_id()}:{self._gid()}",
                    source_type="google_sheets",
                    source_sha256=remote_hash,
                    incremental=True,
                )
                result = {
                    "ok": True,
                    "status": "updated" if report.get("published") else "content_unchanged",
                    "previous_hash": previous_hash,
                    "new_hash": remote_hash,
                    "records": report.get("total_rows", len(rows)),
                    "added": report.get("added_codes", []),
                    "changed": report.get("changed_codes", []),
                    "removed": report.get("removed_codes", []),
                    "vector_update_mode": report.get("vector_update_mode", "none"),
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                }
                environments = state.get("environments", {})
                if not isinstance(environments, dict):
                    environments = {}
                environments[environment] = {
                    "last_valid_sha256": remote_hash,
                    "last_success_at": self.clock().isoformat(),
                    "records": result["records"],
                }
                write_json(self.state_path, {
                    "schema_version": 2,
                    "spreadsheet_id": self._spreadsheet_id(),
                    "gid": self._gid(),
                    "environments": environments,
                })
                self._log("google_sheets_sync_completed", **result)
                return result
        except SyncAlreadyRunning:
            return {"ok": True, "status": "already_running"}
        except SyncValidationError as exc:
            result = {
                "ok": False,
                "status": "validation_rejected",
                "errors": exc.report.get("errors", 0),
                "issues": exc.report.get("issues", []),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            self._log("google_sheets_sync_rejected", **result)
            return result
        except Exception as exc:
            result = {
                "ok": False,
                "status": "unavailable_or_failed",
                "error": str(exc),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            self._log("google_sheets_sync_failed", **result)
            return result
