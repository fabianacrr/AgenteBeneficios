"""
sync_service.py
----------------
Orquestra todo o processo de sincronização exigido pela especificação:

  1. Ler a planilha
  2. Validar os dados
  3. Construir base_conhecimento.json
  4. Atualizar vetores (ChromaDB/TF-IDF)
  5. Atualizar índices (KnowledgeService reconstrói ao carregar)
  6. Gerar relatório de inconsistências

Chamado por sync_base.py (linha de comando) e por run_tests.py (regressão).
"""
from __future__ import annotations

from datetime import datetime, timezone

from openpyxl import load_workbook

from python.utils.config_loader import get_config
from python.utils.file_utils import write_json
from python.utils.file_utils import read_json
from python.validators.spreadsheet_validator import SpreadsheetValidator
from python.services.vector_service import VectorService
from python.utils.text_utils import basic_clean
from python.core.intent_extractor import IntentExtractor

EXPECTED_COLUMNS = ["codigo", "categoria", "pergunta", "resposta", "palavras_chave", "intent_id"]

COLUMN_ALIASES = {
    "codigo": {"codigo", "code", "id", "document_id"},
    "categoria": {"categoria", "category"},
    "pergunta": {"pergunta", "question", "duvida"},
    "resposta": {"resposta", "answer"},
    "palavras_chave": {"palavras_chave", "palavra_chave", "keywords", "keyword", "tags"},
    "intent_id": {"intent_id", "id_intencao", "intencao_id", "intent", "intencao"},
}


class SyncValidationError(ValueError):
    def __init__(self, report: dict):
        super().__init__(
            f"Nova fonte rejeitada: {report.get('errors', 0)} erro(s) de validação"
        )
        self.report = report


def _canonical_column(value: object) -> str:
    normalized = basic_clean(str(value or "")).replace(" ", "_")
    for canonical, aliases in COLUMN_ALIASES.items():
        if normalized in aliases:
            return canonical
    return normalized


def _read_spreadsheet_rows(path: str) -> list[dict]:
    wb = load_workbook(path, data_only=True)
    ws = wb.active

    header = [_canonical_column(c.value) for c in next(ws.iter_rows(min_row=1, max_row=1))]
    col_index = {name: idx for idx, name in enumerate(header)}

    missing = [c for c in ["codigo", "categoria", "pergunta", "resposta"] if c not in col_index]
    if missing:
        raise ValueError(f"Colunas obrigatórias ausentes na planilha: {missing}. Cabeçalho encontrado: {header}")

    rows: list[dict] = []
    for row_number, row in enumerate(ws.iter_rows(min_row=2), start=2):
        values = [c.value for c in row]
        if all(v is None for v in values):
            continue

        def cell(col_name: str) -> str:
            idx = col_index.get(col_name)
            if idx is None or idx >= len(values) or values[idx] is None:
                return ""
            return str(values[idx]).strip()

        keywords_raw = cell("palavras_chave")
        keywords = [k.strip() for k in keywords_raw.split(",") if k.strip()] if keywords_raw else []

        rows.append({
            "row_number": row_number,
            "code": cell("codigo"),
            "category": cell("categoria"),
            "question": cell("pergunta"),
            "answer": cell("resposta"),
            "keywords": keywords,
            "intent_id": cell("intent_id") or None,
        })
    return rows


def canonical_rows_from_records(records: list[dict]) -> list[dict]:
    """Normaliza registros tabulares (CSV/Google Sheets) no mesmo schema Excel."""
    rows: list[dict] = []
    for row_number, record in enumerate(records, start=2):
        canonical = {_canonical_column(key): value for key, value in record.items()}

        def cell(name: str) -> str:
            value = canonical.get(name)
            return "" if value is None else str(value).strip()

        keywords_raw = cell("palavras_chave")
        rows.append({
            "row_number": row_number,
            "code": cell("codigo"),
            "category": cell("categoria"),
            "question": cell("pergunta"),
            "answer": cell("resposta"),
            "keywords": [part.strip() for part in keywords_raw.split(",") if part.strip()],
            "intent_id": cell("intent_id") or None,
        })
    return rows


class SyncService:
    def __init__(self):
        self.cfg = get_config()
        self.validator = SpreadsheetValidator()
        self.intent_extractor = IntentExtractor()

    @staticmethod
    def _item_signature(item: dict) -> dict:
        return {
            "code": str(item.get("code") or "").strip(),
            "question": str(item.get("question") or "").strip(),
            "answer": str(item.get("answer") or "").strip(),
            "category": str(item.get("category") or "").strip(),
            "keywords": [str(value).strip() for value in item.get("keywords") or []],
            "intent_id": item.get("intent_id") or None,
        }

    def run(self) -> dict:
        if self.cfg.get("google_sheets.enabled", False) is True:
            raise RuntimeError(
                "Sincronização direta do Excel desativada: Google Sheets é a fonte oficial"
            )
        spreadsheet_path = self.cfg.path("paths.spreadsheet_file")
        rows = _read_spreadsheet_rows(str(spreadsheet_path))
        return self.run_rows(
            rows,
            source_name=spreadsheet_path.name,
            source_type="excel",
        )

    def run_rows(
        self,
        rows: list[dict],
        *,
        source_name: str,
        source_type: str,
        source_sha256: str | None = None,
        incremental: bool = False,
    ) -> dict:

        inferred_intent_ids = 0
        for row in rows:
            row["intent_inferred"] = False
            if row.get("intent_id"):
                continue
            inferred = self.intent_extractor.extract(row.get("question", ""))
            question_concepts = self.intent_extractor.synonyms.concepts_in_text(
                row.get("question", "")
            )
            if (
                inferred is not None
                and inferred.score >= 0.5
                and inferred.category == row.get("category")
                and inferred.intent_id in question_concepts
            ):
                row["intent_id"] = inferred.intent_id
                row["intent_inferred"] = True
                inferred_intent_ids += 1

        report = self.validator.validate(rows)
        report_dict = report.to_dict()
        if report.has_errors():
            # Uma fonte inválida nunca pode substituir a última versão válida.
            report_dict.update({
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "items_written_to_base": 0,
                "published": False,
                "source_type": source_type,
                "source_name": source_name,
            })
            write_json(self.cfg.path("paths.sync_report_file"), report_dict)
            raise SyncValidationError(report_dict)

        valid_rows = rows

        base_items = [
            {
                "code": r["code"],
                "question": r["question"],
                "answer": r["answer"],
                "category": r["category"],
                "keywords": r["keywords"],
                "intent_id": r["intent_id"],
                "intent_inferred": r.get("intent_inferred", False),
                "row_number": r["row_number"],
            }
            for r in valid_rows
        ]

        base_payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source_spreadsheet": source_name,
            "source_type": source_type,
            "source_sha256": source_sha256,
            "total_items": len(base_items),
            "items": base_items,
        }
        previous = read_json(
            self.cfg.path("paths.base_conhecimento_file"),
            {"items": []},
        ) or {"items": []}
        old_by_code = {
            item.get("code"): item
            for item in previous.get("items", [])
            if item.get("code")
        }
        new_by_code = {item["code"]: item for item in base_items}
        added = sorted(set(new_by_code) - set(old_by_code))
        removed = sorted(set(old_by_code) - set(new_by_code))
        changed = sorted(
            code for code in set(old_by_code) & set(new_by_code)
            if self._item_signature(old_by_code[code]) != self._item_signature(new_by_code[code])
        )

        if not added and not changed and not removed:
            vector_service = VectorService()
            from python.services.index_manifest import IndexManifestService
            manifest_service = IndexManifestService()
            manifest_status = manifest_service.validate(
                collection=vector_service.collection_name,
                backend=vector_service.backend_name,
                embedding_model=self.cfg.get("vector_search.embedding_model"),
            )
            if not manifest_status["valid"]:
                docs = {
                    item["code"]: VectorService._document_text(item)
                    for item in base_items
                }
                vector_service.rebuild_index(docs)
                report_dict.update({
                    "generated_at": base_payload["generated_at"],
                    "items_written_to_base": 0,
                    "vector_backend_used": vector_service.backend_name,
                    "inferred_intent_ids": inferred_intent_ids,
                    "published": False,
                    "unchanged": True,
                    "index_repaired": True,
                    "vector_update_mode": "full_required_by_manifest",
                    "added_codes": [],
                    "changed_codes": [],
                    "removed_codes": [],
                })
                write_json(self.cfg.path("paths.sync_report_file"), report_dict)
                return report_dict
            report_dict.update({
                "generated_at": base_payload["generated_at"],
                "items_written_to_base": 0,
                "vector_backend_used": "unchanged",
                "inferred_intent_ids": inferred_intent_ids,
                "published": False,
                "unchanged": True,
                "index_repaired": False,
                "added_codes": [],
                "changed_codes": [],
                "removed_codes": [],
            })
            write_json(self.cfg.path("paths.sync_report_file"), report_dict)
            return report_dict

        vector_service = VectorService()
        if incremental and old_by_code:
            vector_service.update_index_incremental(
                upsert_items=[new_by_code[code] for code in added + changed],
                removed_codes=removed,
                all_items=base_items,
                strict=True,
            )
            vector_mode = "incremental"
        else:
            docs = {
                item["code"]: VectorService._document_text(item)
                for item in base_items
            }
            vector_service.rebuild_index(docs)
            vector_mode = "full"

        # Publicação atômica: leitores veem o JSON antigo ou o novo, nunca um
        # arquivo parcialmente escrito.
        write_json(self.cfg.path("paths.base_conhecimento_file"), base_payload)
        from python.services.index_manifest import IndexManifestService
        IndexManifestService().write(
            collection=vector_service.collection_name,
            backend=vector_service.backend_name,
            item_count=len(base_items),
        )

        report_dict["generated_at"] = base_payload["generated_at"]
        report_dict["items_written_to_base"] = len(base_items)
        report_dict["vector_backend_used"] = vector_service.backend_name
        report_dict["inferred_intent_ids"] = inferred_intent_ids
        report_dict["vector_update_mode"] = vector_mode
        report_dict["published"] = True
        report_dict["unchanged"] = False
        report_dict["added_codes"] = added
        report_dict["changed_codes"] = changed
        report_dict["removed_codes"] = removed
        write_json(self.cfg.path("paths.sync_report_file"), report_dict)

        return report_dict
