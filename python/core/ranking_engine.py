"""Reranking local: semântica domina; sinais lexicais apenas desempagam."""
from __future__ import annotations

from python.models.answer import RankedCandidate
from python.models.question import KnowledgeQuestion
from python.utils.config_loader import get_config
from python.utils.text_utils import basic_clean, jaccard_similarity


class RankingEngine:
    def __init__(self):
        cfg = get_config()
        self.weights = cfg.get("ranking.weights", {})
        self.top_k = min(10, max(5, int(cfg.get("ranking.top_k_candidates", 8))))

    def score_candidate(
        self,
        kb_item: KnowledgeQuestion,
        query_tokens: list[str],
        query_concepts: set[str],
        item_concepts: set[str],
        semantic_score: float,
        intent_match_score: float = 0.0,
        normalized_query: str = "",
        **_: object,
    ) -> RankedCandidate:
        exact = float(basic_clean(kb_item.question) == basic_clean(normalized_query))
        concept_union = query_concepts | item_concepts
        concept_support = (
            len(query_concepts & item_concepts) / len(concept_union)
            if concept_union else 0.0
        )
        lexical_support = jaccard_similarity(
            query_tokens,
            [basic_clean(keyword) for keyword in kb_item.keywords]
            + basic_clean(kb_item.question).split(),
        )

        if exact:
            score = float(self.weights.get("exact_match", 100))
            match_type = "exact"
        else:
            score = (
                semantic_score * float(self.weights.get("semantic_match", 78))
                + intent_match_score * float(self.weights.get("intent_support", 12))
                + concept_support * float(self.weights.get("concept_support", 7))
                + lexical_support * float(self.weights.get("keyword_support", 3))
            )
            match_type = "semantic" if semantic_score > 0 else "lexical_support"

        return RankedCandidate(
            code=kb_item.code,
            question=kb_item.question,
            answer=kb_item.answer,
            category=kb_item.category,
            score=score,
            match_type=match_type,
            keywords=list(kb_item.keywords),
            intent_id=kb_item.intent_id,
            details={
                "exact": exact,
                "semantic_score": semantic_score,
                "intent_support": intent_match_score,
                "concept_support": concept_support,
                "keyword_support": lexical_support,
            },
        )

    def rank(self, candidates: list[RankedCandidate]) -> list[RankedCandidate]:
        return sorted(
            candidates,
            key=lambda candidate: (
                candidate.score,
                candidate.details.get("semantic_score", 0.0),
                candidate.code,
            ),
            reverse=True,
        )[:self.top_k]
