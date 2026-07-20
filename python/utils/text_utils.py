"""
text_utils.py
--------------
Funções utilitárias de texto puras (sem estado, sem I/O), reutilizadas por
vários módulos de core/. Mantidas separadas para evitar duplicação de lógica.
"""
from __future__ import annotations

import re
import unicodedata


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def basic_clean(text: str) -> str:
    """Lowercase, remove acentos, remove pontuação excessiva, colapsa espaços."""
    text = text.lower().strip()
    text = strip_accents(text)
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def tokenize(text: str) -> list[str]:
    if not text:
        return []
    return basic_clean(text).split(" ")


def levenshtein(a: str, b: str) -> int:
    """Distância de edição clássica (usada para correção ortográfica leve)."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev_row = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr_row = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr_row.append(
                min(
                    curr_row[j - 1] + 1,      # inserção
                    prev_row[j] + 1,          # remoção
                    prev_row[j - 1] + cost,   # substituição
                )
            )
        prev_row = curr_row
    return prev_row[-1]


def jaccard_similarity(tokens_a: list[str], tokens_b: list[str]) -> float:
    set_a, set_b = set(tokens_a), set(tokens_b)
    if not set_a or not set_b:
        return 0.0
    inter = len(set_a & set_b)
    union = len(set_a | set_b)
    return inter / union if union else 0.0
