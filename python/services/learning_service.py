"""
learning_service.py
--------------------
Estrutura de aprendizado contínuo exigida pela especificação. Ainda não há
retroalimentação automática do modelo (isso é trabalho futuro da camada ai/),
mas toda a infraestrutura de captura já está pronta:

  - perguntas_nao_encontradas.json: tudo que caiu em fallback
  - fila_revisao.json: itens marcados para um analista revisar
  - perguntas_aprovadas.json: itens já validados por um humano, prontos para
    virarem novas linhas na planilha
"""
from __future__ import annotations

from datetime import datetime, timezone

from python.utils.config_loader import get_config
from python.utils.file_utils import read_json, write_json


class LearningService:
    def __init__(self):
        cfg = get_config()
        self.cfg = cfg
        self.unanswered_path = cfg.path("paths.perguntas_nao_encontradas_file")
        self.review_queue_path = cfg.path("paths.fila_revisao_file")
        self.approved_path = cfg.path("paths.perguntas_aprovadas_file")

    def register_unanswered(self, user_id: str, raw_query: str, normalized_query: str, top_candidates: list) -> None:
        data = read_json(self.unanswered_path, {"items": []})
        data["items"].append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "user_id": user_id,
            "raw_query": raw_query,
            "normalized_query": normalized_query,
            "closest_candidates": [
                {"code": c.code, "score": c.score, "question": c.question}
                for c in top_candidates[:3]
            ],
        })
        write_json(self.unanswered_path, data)

    def register_answered(self, user_id: str, query: str, response) -> None:
        """Registra decisões respondidas com sucesso — útil para métricas de
        segundo/terceiro colocado e tempo de resposta exigidos pela spec."""
        data = read_json(self.cfg.path("paths.logs_dir") / "respostas_aprendizado.json", {"items": []})
        alternatives = response.ranked_candidates[1:3]
        data["items"].append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "user_id": user_id,
            "query": query,
            "chosen_code": response.top_candidate.code if response.top_candidate else None,
            "score": response.top_candidate.score if response.top_candidate else None,
            "second_place": alternatives[0].code if len(alternatives) > 0 else None,
            "third_place": alternatives[1].code if len(alternatives) > 1 else None,
            "category": response.category,
            "intent_id": response.intent_id,
            "confidence": response.confidence,
            "processing_ms": response.processing_ms,
        })
        write_json(self.cfg.path("paths.logs_dir") / "respostas_aprendizado.json", data)

    def send_to_review_queue(self, entry: dict) -> None:
        data = read_json(self.review_queue_path, {"items": []})
        data["items"].append(entry)
        write_json(self.review_queue_path, data)

    def approve(self, entry: dict) -> None:
        data = read_json(self.approved_path, {"items": []})
        data["items"].append(entry)
        write_json(self.approved_path, data)
