#!/usr/bin/env python3
"""
cli_respond.py
---------------
Ponte simples entre o Node.js (Baileys) e o motor Python. Recebe o ID do
usuário e a mensagem via argumentos de linha de comando, processa através do
BenefitsEngine (com persistência de contexto em disco) e imprime a resposta
em JSON no stdout — formato fácil de consumir a partir do Node.

Uso:
    python python/cli_respond.py "<user_id>" "<mensagem>"

Saída (stdout, uma única linha JSON):
    {"text": "...", "matched": true, "confidence": 0.82, "fallback": false, ...}
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.responder import BenefitsEngine  # noqa: E402
from python.services.conversation_store import ConversationStore  # noqa: E402

_engine: BenefitsEngine | None = None


def get_engine() -> BenefitsEngine:
    global _engine
    if _engine is None:
        _engine = BenefitsEngine(persist_conversations=True)
    return _engine


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--reset-conversation":
        user_id = sys.argv[2]
        try:
            ConversationStore().reset(user_id)
            print(json.dumps({"reset": True, "user_id": user_id}, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({"reset": False, "error": str(exc)}, ensure_ascii=False))
            return 1

    if len(sys.argv) < 3:
        print(json.dumps({"error": "uso: cli_respond.py <user_id> <mensagem>"}), file=sys.stderr)
        return 1

    user_id = sys.argv[1]
    message = " ".join(sys.argv[2:])

    try:
        engine = get_engine()
        resp = engine.process(
            user_id,
            message,
            correlation_id=os.getenv("AGENTE_CORRELATION_ID") or None,
        )
        output = {
            "text": resp.text,
            "matched": resp.matched,
            "confidence": resp.confidence,
            "category": resp.category,
            "intent_id": resp.intent_id,
            "candidate_code": resp.top_candidate.code if resp.top_candidate else None,
            "fallback": resp.fallback,
            "urgent": resp.urgent,
            "domain_valid": resp.domain_valid,
            "suppress_response": resp.suppress_response,
            "processing_ms": resp.processing_ms,
            "correlation_id": resp.correlation_id,
            "decision_source": resp.decision_source,
            "cache_hit": resp.cache_hit,
            "semantic_cache_hit": resp.semantic_cache_hit,
            "shadow_selected_code": resp.shadow_selected_code,
            "shadow_agreement": resp.shadow_agreement,
            "metrics": resp.metrics,
        }
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except Exception as exc:  # nunca deixa o processo Node sem resposta
        print(json.dumps({
            "error": str(exc),
            "text": "Ocorreu um erro ao processar sua mensagem. Sua solicitação foi registrada e a Equipe de Benefícios irá te ajudar em breve.",
            "matched": False, "fallback": True,
        }), file=sys.stdout)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
