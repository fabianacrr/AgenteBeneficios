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


def atualizar_base_conhecimento() -> dict:
    print("🔄 Sincronizando planilha, base de conhecimento e índice vetorial...")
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
