"""Descoberta e aprovação governada de FAQs.

Registros de atendimento são sempre evidências específicas. Eles apenas geram
sugestões; somente uma aprovação humana explícita escreve uma resposta oficial.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import load_workbook

from python.services.sync_service import SyncService, _canonical_column
from python.utils.config_loader import get_config
from python.utils.file_utils import append_jsonl, read_json, write_json
from python.utils.text_utils import basic_clean


class SupervisedLearningService:
    def __init__(
        self,
        events_path: Path | str | None = None,
        suggestions_path: Path | str | None = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.cfg = get_config()
        self.events_path = Path(
            events_path or self.cfg.path("paths.supervised_suggestions_file")
        )
        self.suggestions_path = Path(
            suggestions_path or self.cfg.path("paths.faq_suggestions_file")
        )
        self.audit_path = Path(audit_path or self.cfg.path("paths.faq_audit_file"))

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(basic_clean(value).split())

    @classmethod
    def _similarity(cls, left: str, right: str) -> float:
        a, b = cls._tokens(left), cls._tokens(right)
        return len(a & b) / len(a | b) if a | b else 0.0

    def _events(self, window_days: int) -> list[dict]:
        if not self.events_path.exists():
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
        events = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
                created = datetime.fromisoformat(event["timestamp"])
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue
            if created >= cutoff and event.get("question") and event.get("analyst_answer"):
                events.append(event)
        return events

    def discover(self) -> list[dict]:
        window = int(self.cfg.get("supervised_learning.faq_window_days", 30))
        minimum = int(self.cfg.get("supervised_learning.faq_min_frequency", 5))
        threshold = float(
            self.cfg.get("supervised_learning.faq_similarity_threshold", 0.72)
        )
        max_examples = int(
            self.cfg.get("supervised_learning.max_answer_examples", 5)
        )
        clusters: list[list[dict]] = []
        for event in self._events(window):
            for cluster in clusters:
                if self._similarity(event["question"], cluster[0]["question"]) >= threshold:
                    cluster.append(event)
                    break
            else:
                clusters.append([event])

        current = read_json(self.suggestions_path, {"schema_version": 1, "items": []})
        items = current.get("items", [])
        existing_fingerprints = {item.get("fingerprint") for item in items}
        for cluster in clusters:
            if len(cluster) < minimum:
                continue
            consolidated = max(
                (event["question"] for event in cluster), key=lambda value: len(value)
            )
            fingerprint = basic_clean(consolidated)
            if fingerprint in existing_fingerprints:
                continue
            categories = [event.get("category_suggested") for event in cluster]
            category = max(set(categories), key=categories.count) if categories else None
            items.append({
                "id": str(uuid.uuid4()),
                "status": "pending",
                "fingerprint": fingerprint,
                "question_consolidated": consolidated,
                "answer_examples": list(dict.fromkeys(
                    event["analyst_answer"] for event in cluster
                ))[:max_examples],
                "frequency": len(cluster),
                "category_suggested": category,
                "source": "human_attendance_pattern",
                "knowledge_type": "suggestion_not_official",
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        write_json(self.suggestions_path, {"schema_version": 1, "items": items})
        return items

    def review(self, suggestion_id: str, *, approved: bool, reviewer: str) -> dict:
        data = read_json(self.suggestions_path, {"schema_version": 1, "items": []})
        suggestion = next(
            (item for item in data["items"] if item.get("id") == suggestion_id), None
        )
        if suggestion is None:
            raise ValueError("Sugestão não encontrada")
        if suggestion.get("status") != "pending":
            raise ValueError("Sugestão já revisada")
        suggestion["status"] = "approved_pending_official_content" if approved else "rejected"
        suggestion["reviewed_by"] = reviewer
        suggestion["reviewed_at"] = datetime.now(timezone.utc).isoformat()
        write_json(self.suggestions_path, data)
        append_jsonl(self.audit_path, {
            "action": "review",
            "suggestion_id": suggestion_id,
            "approved": approved,
            "reviewer": reviewer,
            "timestamp": suggestion["reviewed_at"],
        })
        return suggestion

    def publish_official(
        self,
        suggestion_id: str,
        *,
        reviewer: str,
        code: str,
        category: str,
        official_answer: str,
        keywords: str = "",
        intent_id: str = "",
        spreadsheet_path: Path | str | None = None,
        synchronize: bool = True,
    ) -> dict:
        if (
            self.cfg.get("google_sheets.enabled", False) is True
            and spreadsheet_path is None
        ):
            raise ValueError(
                "Google Sheets é a fonte oficial. Inclua a FAQ aprovada na aba "
                "configurada; o polling publicará a alteração automaticamente."
            )
        data = read_json(self.suggestions_path, {"schema_version": 1, "items": []})
        suggestion = next(
            (item for item in data["items"] if item.get("id") == suggestion_id), None
        )
        if suggestion is None or suggestion.get("status") != "approved_pending_official_content":
            raise ValueError("A sugestão precisa de aprovação antes da publicação")
        if not all(value.strip() for value in (reviewer, code, category, official_answer)):
            raise ValueError("Aprovação, código, categoria e resposta oficial são obrigatórios")

        path = Path(spreadsheet_path or self.cfg.path("paths.spreadsheet_file"))
        workbook = load_workbook(path)
        sheet = workbook.active
        headers = [_canonical_column(cell.value) for cell in sheet[1]]
        column = {name: index + 1 for index, name in enumerate(headers)}
        required = {"codigo", "categoria", "pergunta", "resposta"}
        if not required <= set(column):
            raise ValueError("Planilha oficial não possui as colunas obrigatórias")
        existing_codes = {
            str(sheet.cell(row=row, column=column["codigo"]).value or "").strip()
            for row in range(2, sheet.max_row + 1)
        }
        if code in existing_codes:
            raise ValueError(f"Código oficial já existe: {code}")
        row = sheet.max_row + 1
        values = {
            "codigo": code,
            "categoria": category,
            "pergunta": suggestion["question_consolidated"],
            "resposta": official_answer,
            "palavras_chave": keywords,
            "intent_id": intent_id,
        }
        for name, value in values.items():
            if name in column:
                sheet.cell(row=row, column=column[name], value=value)
        workbook.save(path)

        suggestion.update({
            "status": "published_official",
            "published_code": code,
            "published_by": reviewer,
            "published_at": datetime.now(timezone.utc).isoformat(),
        })
        write_json(self.suggestions_path, data)
        append_jsonl(self.audit_path, {
            "action": "publish_official",
            "suggestion_id": suggestion_id,
            "code": code,
            "reviewer": reviewer,
            "timestamp": suggestion["published_at"],
        })
        sync_report = SyncService().run() if synchronize else None
        return {"suggestion": suggestion, "sync_report": sync_report}
