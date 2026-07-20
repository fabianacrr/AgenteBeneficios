#!/usr/bin/env python3
"""
build_vector.py
----------------
Reconstrói APENAS o índice vetorial a partir de base_conhecimento.json já
existente, sem reler/revalidar a planilha. Útil quando apenas o backend de
busca vetorial precisa ser reprocessado (ex.: troca de collection do
ChromaDB), sem passar por todo o pipeline de sync_base.py.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.utils.config_loader import get_config  # noqa: E402
from python.utils.file_utils import read_json  # noqa: E402
from python.services.vector_service import VectorService  # noqa: E402


def main() -> int:
    cfg = get_config()
    base = read_json(cfg.path("paths.base_conhecimento_file"), {"items": []})
    items = base.get("items", [])
    if not items:
        print("Nenhum item encontrado em base_conhecimento.json. Rode sync_base.py primeiro.")
        return 1

    docs = {item["code"]: f"{item['question']} {' '.join(item.get('keywords', []))}" for item in items}
    vector_service = VectorService()
    vector_service.rebuild_index(docs)

    print(f"Índice vetorial reconstruído com {len(docs)} itens usando backend '{vector_service.backend_name}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
