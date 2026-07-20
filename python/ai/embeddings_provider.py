"""Stub legado preservado para compatibilidade de imports.

Os embeddings do fluxo ativo pertencem ao ``VectorService``/ChromaDB. A
configuração ``openai`` é exclusiva do seletor de candidatos e não habilita
embeddings remotos nem geração de respostas.
"""
from __future__ import annotations

class EmbeddingsProvider:
    def __init__(self):
        self.enabled = False

    def embed(self, text: str) -> list[float]:
        raise RuntimeError(
            "EmbeddingsProvider não faz parte do fluxo ativo; use VectorService."
        )
