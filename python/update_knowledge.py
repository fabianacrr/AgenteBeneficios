#!/usr/bin/env python3
"""Atualiza a base e o índice vetorial usando o pipeline oficial.

Este comando é mantido por compatibilidade. A leitura, validação, normalização
de metadados e sincronização do ChromaDB pertencem ao ``SyncService``; assim,
``update_knowledge.py`` e ``sync_base.py`` não podem mais gerar bases
divergentes.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.sync_service import SyncService  # noqa: E402
from python.services.google_sheets_sync import GoogleSheetsSyncService  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402


def atualizar_base_conhecimento() -> dict:
    if get_config().get("google_sheets.enabled", False) is True:
        print("🔄 Verificando Google Sheets, base local e índice vetorial...")
        result = GoogleSheetsSyncService().sync_once()
        if result.get("ok") is False:
            raise RuntimeError(
                "Google Sheets não foi publicado; a última base válida permanece ativa: "
                f"{result.get('status')}"
            )
        print(f"✅ Verificação concluída: {result.get('status')}.")
        return result
    print("🔄 Sincronizando planilha Excel, base e índice vetorial...")
    report = SyncService().run()
    print(
        "✅ Sincronização concluída: "
        f"{report['items_written_to_base']} documentos, "
        f"backend {report['vector_backend_used']}, "
        f"{report['errors']} erro(s), {report['warnings']} aviso(s)."
    )
    return report


if __name__ == "__main__":
    atualizar_base_conhecimento()
