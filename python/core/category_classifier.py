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

# Termos que, isoladamente, não identificam um benefício. Eles continuam
# contribuindo, mas nunca vencem uma expressão específica como "vale
# transporte" ou sinais contextuais como "ônibus".
GENERIC_CATEGORY_TERMS = {
    "vale", "plano", "cartao", "carteirinha", "beneficio", "credito",
    "saldo", "cobertura",
}


class CategoryClassifier:
    def __init__(self, synonym_expander: SynonymExpander | None = None):
        self.synonyms = synonym_expander or SynonymExpander()

    def classify(self, normalized_text: str) -> dict[str, float]:
        """Pontua todas as categorias usando a especificidade da evidência."""
        matches = self.synonyms.matched_terms(normalized_text)
        scores: dict[str, float] = {}
        for concept, terms in matches.items():
            category = CONCEPT_TO_CATEGORY.get(concept)
            if not category:
                continue
            evidence_score = 0.0
            for term in terms:
                if term in GENERIC_CATEGORY_TERMS:
                    evidence_score += 0.15
                else:
                    token_count = len(term.split())
                    evidence_score += 1.0 + (0.5 * max(token_count - 1, 0))
            scores[category] = scores.get(category, 0.0) + evidence_score
        return scores

    def best_category(self, normalized_text: str, min_confidence: float = 0.6) -> str | None:
        scores = self.classify(normalized_text)
        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        top_category, top_score = ranked[0]
        total_score = sum(scores.values())
        confidence = top_score / total_score if total_score else 0.0
        if top_score < 0.5 or confidence < min_confidence:
            return None
        return top_category
