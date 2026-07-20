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
from python.validators.spreadsheet_validator import SpreadsheetValidator
from python.services.vector_service import VectorService

EXPECTED_COLUMNS = ["codigo", "categoria", "pergunta", "resposta", "palavras_chave", "intent_id"]


def _read_spreadsheet_rows(path: str) -> list[dict]:
    wb = load_workbook(path, data_only=True)
    ws = wb.active

    header = [str(c.value).strip().lower() if c.value else "" for c in next(ws.iter_rows(min_row=1, max_row=1))]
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


class SyncService:
    def __init__(self):
        self.cfg = get_config()
        self.validator = SpreadsheetValidator()

    def run(self) -> dict:
        spreadsheet_path = self.cfg.path("paths.spreadsheet_file")
        rows = _read_spreadsheet_rows(str(spreadsheet_path))

        report = self.validator.validate(rows)

        invalid_rows = {
            issue.row for issue in report.issues
            if issue.severity == "error" and issue.row is not None
        }
        valid_rows = [r for r in rows if r["row_number"] not in invalid_rows]

        base_items = [
            {
                "code": r["code"],
                "question": r["question"],
                "answer": r["answer"],
                "category": r["category"],
                "keywords": r["keywords"],
                "intent_id": r["intent_id"],
                "row_number": r["row_number"],
            }
            for r in valid_rows
        ]

        base_payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source_spreadsheet": str(spreadsheet_path.name),
            "total_items": len(base_items),
            "items": base_items,
        }
        write_json(self.cfg.path("paths.base_conhecimento_file"), base_payload)

        # Atualiza vetores
        vector_service = VectorService()
        docs = {
            item["code"]: f"{item['question']} {' '.join(item['keywords'])}"
            for item in base_items
        }
        vector_service.rebuild_index(docs)

        report_dict = report.to_dict()
        report_dict["generated_at"] = base_payload["generated_at"]
        report_dict["items_written_to_base"] = len(base_items)
        report_dict["vector_backend_used"] = vector_service.backend_name
        write_json(self.cfg.path("paths.sync_report_file"), report_dict)

        return report_dict
