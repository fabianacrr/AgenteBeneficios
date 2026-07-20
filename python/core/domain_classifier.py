"""
domain_classifier.py
---------------------
Classifica se a pergunta pertence ao universo de Benefícios, usando termos
positivos/negativos configuráveis em knowledge/domain_terms.json. Perguntas
fora do domínio (ex.: "Como chegar na empresa?") são rejeitadas antes mesmo
de chegar ao motor de busca, evitando respostas erradas por match acidental.
"""
from __future__ import annotations

from dataclasses import dataclass

from python.utils.text_utils import basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


@dataclass
class DomainResult:
    is_valid: bool
    score: int
    positive_hits: list[str]
    negative_hits: list[str]


class DomainClassifier:
    def __init__(self):
        cfg = get_config()
        data = read_json(cfg.knowledge_file("domain_terms.json"), {})
        self.positive_terms = [basic_clean(t) for t in data.get("positive_terms", [])]
        self.negative_terms = [basic_clean(t) for t in data.get("negative_terms", [])]
        self.threshold = cfg.get("domain_classifier.min_score_threshold", 1)

    def classify(self, normalized_text: str, concepts: set[str] | None = None) -> DomainResult:
        padded = f" {normalized_text} "
        positive_hits = [t for t in self.positive_terms if f" {t} " in padded or padded.strip() == t]
        negative_hits = [t for t in self.negative_terms if f" {t} " in padded or padded.strip() == t]

        concept_bonus = len(concepts) if concepts else 0
        score = len(positive_hits) + concept_bonus - len(negative_hits)

        # Regra de desempate: se houver hit negativo explícito e nenhum sinal
        # positivo (nem termo, nem conceito canônico reconhecido), rejeita
        # mesmo que o score empate em zero.
        if negative_hits and not positive_hits and not concept_bonus:
            is_valid = False
        else:
            is_valid = score >= self.threshold

        return DomainResult(
            is_valid=is_valid,
            score=score,
            positive_hits=positive_hits,
            negative_hits=negative_hits,
        )
