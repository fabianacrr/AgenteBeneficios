"""
logging_service.py
-------------------
Logging estruturado das decisões do motor de busca (o que foi escolhido, por
que, score, confiança, alternativas consideradas) e de erros. Usado tanto
para auditoria quanto como base futura para reaprendizado.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from python.utils.config_loader import get_config
from python.utils.file_utils import append_jsonl
from python.utils.request_context import current_correlation_id
from python.services.metrics_service import MetricsService


class LoggingService:
    def __init__(self):
        cfg = get_config()
        self.cfg = cfg
        self.decisions_path = cfg.path("paths.logs_dir") / "decisoes.jsonl"
        self.log_decisions = cfg.get("logging.log_decisions", True)
        self.metrics_service = MetricsService()

        self._logger = logging.getLogger("agente_beneficios")
        if not self._logger.handlers:
            self._logger.setLevel(cfg.get("logging.level", "INFO"))
            log_file = cfg.project_root / cfg.get("logging.log_file", "logs/motor_decisoes.log")
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(log_file, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
            self._logger.addHandler(handler)

    def log_decision(self, user_id: str, query: str, response) -> None:
        if not self.log_decisions:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "correlation_id": response.correlation_id or current_correlation_id(),
            "user_id": user_id,
            "query": query,
            "matched": response.matched,
            "confidence": response.confidence,
            "category": response.category,
            "routing_category": response.routing_category,
            "category_scores": response.category_scores,
            "intent_id": response.intent_id,
            "top_candidate_code": response.top_candidate.code if response.top_candidate else None,
            "selected_reference": (
                response.top_candidate.code
                if response.top_candidate
                else response.intent_id
                if response.matched and response.intent_id
                else "MATCH_REJEITADO"
            ),
            "decision_status": response.decision_status,
            "decision_source": response.decision_source,
            "openai_used": response.openai_used,
            "reranker_used": response.reranker_used,
            "humanization_used": response.humanization_used,
            "humanization_reason": response.humanization_reason,
            "humanization_cache_hit": response.humanization_cache_hit,
            "cache_hit": response.cache_hit,
            "semantic_cache_hit": getattr(response, "semantic_cache_hit", False),
            "shadow_selected_code": getattr(response, "shadow_selected_code", None),
            "shadow_agreement": getattr(response, "shadow_agreement", None),
            "shadow_reason": getattr(response, "shadow_reason", None),
            "metrics": getattr(response, "metrics", {}),
            "fallback": response.fallback,
            "processing_ms": response.processing_ms,
            "top_candidates": [
                {
                    "code": c.code,
                    "question": c.question,
                    "score": round(c.score, 4),
                    "match_type": c.match_type,
                    "semantic_score": round(c.details.get("semantic_score", 0.0), 4),
                }
                for c in response.ranked_candidates
            ],
        }
        append_jsonl(self.decisions_path, record)
        self.metrics_service.record(response, user_id, query)
        candidate_scores = ",".join(
            f"{candidate.code}:{candidate.score:.2f}"
            for candidate in response.ranked_candidates
        )
        chosen = (
            response.top_candidate.code
            if response.top_candidate
            else response.intent_id
            if response.matched and response.intent_id
            else "MATCH_REJEITADO"
        )
        self._logger.info(
            "pergunta=%r candidatos=[%s] escolhido=%s openai=%s reranker=%s "
            "humanizacao=%s humanizacao_cache=%s cache=%s fonte=%s tempo_ms=%.2f",
            query,
            candidate_scores,
            chosen,
            response.openai_used,
            response.reranker_used,
            response.humanization_used,
            response.humanization_cache_hit,
            response.cache_hit,
            response.decision_source,
            response.processing_ms,
        )

    def log_error(self, message: str, exc: Exception | None = None) -> None:
        self._logger.error(message, exc_info=exc)

    def log_policy_evaluation(
        self,
        user_id: str,
        policy: str,
        relation: str,
        model_used: bool,
        reason: str,
    ) -> None:
        """Registra classificações de política separadas da confiança do RAG."""
        self._logger.info(
            "politica=%s usuario=%s relacao=%s openai=%s motivo=%s",
            policy,
            user_id,
            relation,
            model_used,
            reason,
        )
