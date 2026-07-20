"""
fallback_engine.py
-------------------
Responsável exclusivamente por gerar a resposta de fallback (quando o motor
não tem confiança suficiente) e delegar o registro da pergunta não encontrada
para o learning_service (mantendo baixo acoplamento — este módulo não grava
arquivos diretamente).
"""
from __future__ import annotations

from python.utils.config_loader import get_config


class FallbackEngine:
    def __init__(self):
        cfg = get_config()
        self.message = cfg.get("fallback.message")

    def build_message(self) -> str:
        return self.message
