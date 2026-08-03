"""Recuperação lexical BM25 sobre a mesma base oficial usada pelo ChromaDB."""
from __future__ import annotations

import math
from collections import Counter

from python.utils.text_utils import basic_clean


class BM25LexicalSearch:
    def __init__(self, documents: dict[str, str] | None = None) -> None:
        self.documents: dict[str, list[str]] = {}
        self.term_frequencies: dict[str, Counter[str]] = {}
        self.document_frequencies: Counter[str] = Counter()
        self.average_length = 0.0
        if documents:
            self.rebuild(documents)

    @staticmethod
    def _tokens(value: str) -> list[str]:
        return [token for token in basic_clean(value).split() if token]

    def rebuild(self, documents: dict[str, str]) -> None:
        self.documents = {
            code: self._tokens(text) for code, text in documents.items()
        }
        self.term_frequencies = {
            code: Counter(tokens) for code, tokens in self.documents.items()
        }
        self.document_frequencies = Counter()
        for tokens in self.documents.values():
            self.document_frequencies.update(set(tokens))
        total_tokens = sum(len(tokens) for tokens in self.documents.values())
        self.average_length = total_tokens / max(len(self.documents), 1)

    def query(self, text: str, top_k: int = 8) -> list[tuple[str, float]]:
        query_tokens = self._tokens(text)
        if not query_tokens or not self.documents:
            return []
        document_count = len(self.documents)
        k1 = 1.5
        b = 0.75
        scores: list[tuple[str, float]] = []
        for code, frequencies in self.term_frequencies.items():
            document_length = max(len(self.documents[code]), 1)
            score = 0.0
            for term in query_tokens:
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                document_frequency = self.document_frequencies.get(term, 0)
                inverse_frequency = math.log(
                    1 + (document_count - document_frequency + 0.5)
                    / (document_frequency + 0.5)
                )
                denominator = frequency + k1 * (
                    1 - b + b * document_length / max(self.average_length, 1.0)
                )
                score += inverse_frequency * frequency * (k1 + 1) / denominator
            if score > 0:
                scores.append((code, score))
        scores.sort(key=lambda item: (-item[1], item[0]))
        if not scores:
            return []
        maximum = scores[0][1]
        return [(code, score / maximum) for code, score in scores[:top_k]]

