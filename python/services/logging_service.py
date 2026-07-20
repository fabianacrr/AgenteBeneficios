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


class LoggingService:
    def __init__(self):
        cfg = get_config()
        self.cfg = cfg
        self.decisions_path = cfg.path("paths.logs_dir") / "decisoes.jsonl"
        self.log_decisions = cfg.get("logging.log_decisions", True)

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
            "user_id": user_id,
            "query": query,
            "matched": response.matched,
            "confidence": response.confidence,
            "category": response.category,
            "intent_id": response.intent_id,
            "top_candidate_code": response.top_candidate.code if response.top_candidate else None,
            "decision_status": response.decision_status,
            "decision_source": response.decision_source,
            "openai_used": response.openai_used,
            "cache_hit": response.cache_hit,
            "fallback": response.fallback,
            "processing_ms": response.processing_ms,
            "top_5_candidates": [
                {
                    "code": c.code,
                    "question": c.question,
                    "score": round(c.score, 4),
                    "match_type": c.match_type,
                    "semantic_score": round(c.details.get("semantic_score", 0.0), 4),
                }
                for c in response.ranked_candidates[:5]
            ],
        }
        append_jsonl(self.decisions_path, record)
        candidate_scores = ",".join(
            f"{candidate.code}:{candidate.score:.2f}"
            for candidate in response.ranked_candidates[:5]
        )
        chosen = response.top_candidate.code if response.top_candidate else "MATCH_REJEITADO"
        self._logger.info(
            "pergunta=%r top5=[%s] escolhido=%s openai=%s cache=%s "
            "fonte=%s tempo_ms=%.2f",
            query,
            candidate_scores,
            chosen,
            response.openai_used,
            response.cache_hit,
            response.decision_source,
            response.processing_ms,
        )

    def log_error(self, message: str, exc: Exception | None = None) -> None:
        self._logger.error(message, exc_info=exc)
