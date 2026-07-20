#!/usr/bin/env python3
"""
rag.py
------
Wrapper fino sobre VectorService, expondo a busca semântica (RAG) de forma
isolada — útil para testes independentes do motor completo e como ponto de
extensão futuro (ex.: recuperação de trechos para alimentar a camada de IA
Generativa em ai/generative_layer.py).

Uso:
    python python/rag.py "meu vale nao caiu esse mes"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.vector_service import VectorService  # noqa: E402
from python.services.knowledge_service import KnowledgeService  # noqa: E402


def semantic_search(query: str, top_k: int = 5):
    vector_service = VectorService()
    knowledge = KnowledgeService()
    scores = vector_service.semantic_scores(query)
    results = []
    for code, score in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]:
        item = knowledge.get(code)
        if item:
            results.append((item, score))
    return results


def main() -> int:
    if len(sys.argv) < 2:
        print('Uso: python python/rag.py "sua pergunta aqui"')
        return 1
    query = " ".join(sys.argv[1:])
    results = semantic_search(query)
    if not results:
        print("Nenhum resultado semântico encontrado.")
        return 0
    print(f"Resultados semânticos para: {query!r}\n")
    for item, score in results:
        print(f"  [{score:.3f}] {item.code} — {item.question}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
