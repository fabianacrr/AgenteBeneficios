"""Compatibilidade com a antiga camada generativa.

Respostas oficiais nunca são reescritas. A OpenAI atua exclusivamente como
classificador em :mod:`python.ai.openai_selector`.
"""
from __future__ import annotations

class GenerativeLayer:
    def polish_response(self, retrieved_answer: str, user_query: str) -> str:
        """Retorna literalmente a resposta recuperada da base oficial."""
        return retrieved_answer
