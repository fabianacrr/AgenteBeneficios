from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class RankedCandidate:
    code: str
    question: str
    answer: str
    category: str
    score: float
    match_type: str  # exact | synonym | intent | semantic | category | context | keyword
    keywords: list[str] = field(default_factory=list)
    intent_id: str | None = None
    details: dict = field(default_factory=dict)


@dataclass
class EngineResponse:
    text: str
    matched: bool
    confidence: float
    category: str | None
    intent_id: str | None
    top_candidate: RankedCandidate | None
    ranked_candidates: list[RankedCandidate] = field(default_factory=list)
    fallback: bool = False
    urgent: bool = False
    domain_valid: bool = True
    processing_ms: float = 0.0
    decision_status: str = "MATCH_REJEITADO"
    decision_source: str = "rag"
    openai_used: bool = False
    reranker_used: bool = False
    humanization_used: bool = False
    humanization_reason: str = "not_requested"
    humanization_cache_hit: bool = False
    cache_hit: bool = False
    suppress_response: bool = False
    human_handoff: bool = False
    routing_category: str | None = None
    category_scores: dict[str, float] = field(default_factory=dict)
    correlation_id: str | None = None
    semantic_cache_hit: bool = False
    shadow_selected_code: str | None = None
    shadow_agreement: bool | None = None
    shadow_reason: str | None = None
    metrics: dict[str, float | bool] = field(default_factory=dict)
