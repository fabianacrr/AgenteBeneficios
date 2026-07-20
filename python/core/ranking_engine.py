"""
ranking_engine.py
------------------
Combina múltiplas camadas de match em um único score por candidato:

  Match Exato -> Match por Sinônimo -> Match por Intenção -> Match Semântico
  -> Match por Categoria -> Match por Contexto -> Fallback

Este módulo NÃO acessa a base de conhecimento diretamente (baixo acoplamento).
Ele recebe candidatos pré-filtrados (via services/knowledge_service.py, que
usa índices invertidos para evitar varredura O(n) em bases grandes) e apenas
calcula o score final de cada um.
"""
from __future__ import annotations

from python.models.answer import RankedCandidate
from python.models.question import KnowledgeQuestion
from python.utils.config_loader import get_config
from python.utils.text_utils import basic_clean, jaccard_similarity


class RankingEngine:
    def __init__(self):
        cfg = get_config()
        self.weights = cfg.get("ranking.weights", {})
        self.top_k = 5

    def score_candidate(
        self,
        kb_item: KnowledgeQuestion,
        query_tokens: list[str],
        query_concepts: set[str],
        item_concepts: set[str],
        intent_match_score: float,
        semantic_score: float,
        category_match: bool,
        context_bonus: bool,
        critical_weights: dict[str, float],
        normalized_query: str = "",
    ) -> RankedCandidate:
        kb_tokens = basic_clean(kb_item.question).split()
        exact = 1.0 if basic_clean(kb_item.question) == basic_clean(normalized_query) else 0.0

        synonym_overlap = len(query_concepts & item_concepts)
        concept_union = len(query_concepts | item_concepts)
        synonym_score = (synonym_overlap / concept_union) if concept_union else 0.0

        keyword_overlap = jaccard_similarity(query_tokens, [k.lower() for k in kb_item.keywords] + kb_tokens)

        # Termos críticos reforçam somente o sinal auxiliar de conceitos.
        # O valor é limitado para nunca superar a evidência vetorial.
        critical_bonus = 0.0
        for concept in item_concepts & query_concepts:
            critical_bonus += critical_weights.get(concept, 0.0)
        concept_support = min(1.0, synonym_score + critical_bonus / 20.0)

        if exact:
            raw = float(self.weights.get("exact_match", 100))
        else:
            raw = (
            semantic_score * self.weights.get("semantic_match", 60)
            + intent_match_score * self.weights.get("intent_match", 70)
            + concept_support * self.weights.get("synonym_match", 10)
            + (self.weights.get("category_match", 30) if category_match else 0)
            + (self.weights.get("context_bonus", 15) if context_bonus else 0)
            + keyword_overlap * self.weights.get("keyword_match", 20)
            )

        if exact:
            match_type = "exact"
        elif synonym_score > 0.5:
            match_type = "synonym"
        elif intent_match_score > 0.5:
            match_type = "intent"
        elif semantic_score > 0.5:
            match_type = "semantic"
        elif category_match:
            match_type = "category"
        elif context_bonus:
            match_type = "context"
        else:
            match_type = "keyword"

        return RankedCandidate(
            code=kb_item.code,
            question=kb_item.question,
            answer=kb_item.answer,
            category=kb_item.category,
            score=raw,
            match_type=match_type,
            details={
                "exact": exact,
                "synonym_score": synonym_score,
                "concept_support": concept_support,
                "intent_score": intent_match_score,
                "semantic_score": semantic_score,
                "category_match": category_match,
                "context_bonus": context_bonus,
                "keyword_overlap": keyword_overlap,
                "critical_bonus": critical_bonus,
            },
        )

    def rank(self, candidates: list[RankedCandidate]) -> list[RankedCandidate]:
        ranked = sorted(
            candidates,
            key=lambda c: (c.score, c.details.get("semantic_score", 0.0), c.code),
            reverse=True,
        )
        return ranked[: self.top_k]
