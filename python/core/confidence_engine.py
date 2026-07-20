"""
confidence_engine.py
---------------------
Converte o score bruto de ranking em uma confiança normalizada (0-1),
acompanhando sempre o score do ranking (nunca rejeita respostas corretas por
erro isolado de cálculo de confiança — usamos uma normalização suave baseada
no maior score teoricamente possível, não um corte binário arbitrário).
"""
from __future__ import annotations

from python.utils.config_loader import get_config


class ConfidenceEngine:
    def __init__(self):
        cfg = get_config()
        weights = cfg.get("ranking.weights", {})
        # normalizador configurável: representa o score "bom o suficiente"
        # para considerar confiança máxima. Soma de todos os pesos seria um
        # cenário irreal (exige match exato + sinônimo + intenção + semântico
        # simultâneos), por isso usamos um valor calibrado via benchmark.
        self._max_theoretical = cfg.get("ranking.confidence_normalizer") or (sum(weights.values()) + 20)
        self.min_confidence_to_answer = cfg.get("ranking.min_confidence_to_answer", 0.45)
        self.min_confidence_high = cfg.get("ranking.min_confidence_high", 0.75)

    def compute(self, top_score: float, second_score: float = 0.0) -> float:
        if self._max_theoretical <= 0:
            return 0.0
        base = min(top_score / self._max_theoretical, 1.0)
        # bônus de separação: se o segundo colocado está muito distante,
        # aumenta levemente a confiança (resposta inequívoca)
        if top_score > 0:
            gap_ratio = (top_score - second_score) / top_score
            base = min(base + 0.05 * gap_ratio, 1.0)
        return round(max(base, 0.0), 4)

    def should_answer(self, confidence: float) -> bool:
        return confidence >= self.min_confidence_to_answer

    def is_high_confidence(self, confidence: float) -> bool:
        return confidence >= self.min_confidence_high
