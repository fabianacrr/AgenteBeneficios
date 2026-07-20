"""
category_classifier.py
-----------------------
Estima a categoria mais provável da pergunta (Vale Alimentação, Vale
Transporte, Plano de Saúde, Plano Odontológico, Seguro de Vida, RH) a partir
dos conceitos canônicos detectados pelo SynonymExpander. Usado como sinal
adicional no ranking (match por categoria) e para reforço de contexto.

Apenas conceitos que representam diretamente um PRODUTO/benefício (ex.:
"vale_alimentacao", "plano_odontologico") determinam a categoria. Conceitos
de "ação" (ex.: "cartao_extraviado", "dependente_inclusao", "endereco") são
ambíguos por si só — a mesma ação pode se referir a qualquer benefício — e
por isso não definem categoria sozinhos. Quando nenhum conceito de produto
está presente, o responder.py usa a categoria padrão declarada na intenção
(knowledge/intents.json) como fallback.
"""
from __future__ import annotations

from python.core.synonym_expander import SynonymExpander

# mapeamento conceito canônico de PRODUTO -> categoria de negócio
CONCEPT_TO_CATEGORY = {
    "vale_alimentacao": "vale_alimentacao",
    "vale_transporte": "vale_transporte",
    "plano_saude": "plano_saude",
    "plano_odontologico": "plano_odontologico",
    "seguro_vida": "seguro_vida",
    "recursos_humanos": "recursos_humanos",
}


class CategoryClassifier:
    def __init__(self, synonym_expander: SynonymExpander | None = None):
        self.synonyms = synonym_expander or SynonymExpander()

    def classify(self, normalized_text: str) -> dict[str, float]:
        """Retorna um dicionário categoria -> score (contagem de conceitos)."""
        concepts = self.synonyms.concepts_in_text(normalized_text)
        scores: dict[str, float] = {}
        for concept in concepts:
            category = CONCEPT_TO_CATEGORY.get(concept)
            if category:
                scores[category] = scores.get(category, 0) + 1
        return scores

    def best_category(self, normalized_text: str) -> str | None:
        scores = self.classify(normalized_text)
        if not scores:
            return None
        return max(scores.items(), key=lambda kv: kv[1])[0]
