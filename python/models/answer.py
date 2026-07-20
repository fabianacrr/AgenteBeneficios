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
    cache_hit: bool = False
