"""
spell_corrector.py
-------------------
Correção ortográfica leve: para cada token desconhecido, procura o termo mais
próximo (distância de edição) dentro do vocabulário conhecido (sinônimos +
termos de domínio + palavras da base). Não tenta ser um corretor genérico de
português — apenas resolve erros comuns de digitação nos termos de negócio.
"""
from __future__ import annotations

from python.utils.text_utils import levenshtein, basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


class SpellCorrector:
    def __init__(self, extra_vocabulary: list[str] | None = None):
        cfg = get_config()
        self.enabled = cfg.get("spell_correction.enabled", True)
        self.max_distance = cfg.get("spell_correction.max_edit_distance", 2)

        vocab: set[str] = set()
        synonyms = read_json(cfg.knowledge_file("synonyms.json"), {})
        for concept, terms in synonyms.items():
            if concept.startswith("_"):
                continue
            for t in terms:
                vocab.update(basic_clean(t).split(" "))

        domain = read_json(cfg.knowledge_file("domain_terms.json"), {})
        for t in domain.get("positive_terms", []):
            vocab.update(basic_clean(t).split(" "))

        if extra_vocabulary:
            for t in extra_vocabulary:
                vocab.update(basic_clean(t).split(" "))

        self.vocabulary = sorted(w for w in vocab if len(w) > 2)

    # palavras curtas comuns da língua portuguesa que NUNCA devem ser
    # "corrigidas" para um termo de negócio parecido (ex.: "cai" não pode
    # virar "caiu"/"cartao" só porque a distância de edição é pequena).
    _NEVER_CORRECT = {
        "cai", "vai", "sai", "dei", "fui", "sou", "voz", "vou", "meu", "seu",
        "dia", "mes", "ano", "vez", "boa", "bom",
    }

    def correct_token(self, token: str) -> str:
        if not self.enabled or not token or len(token) <= 2:
            return token
        if token in self._NEVER_CORRECT:
            return token
        if token in self.vocabulary:
            return token

        # Quanto mais curta a palavra, menor a tolerância de edição: isso
        # evita "corrigir" palavras comuns do português (ex.: "falo", "indico")
        # para um termo de negócio parecido só porque a distância bruta é <=2.
        allowed_distance = 1 if len(token) < 9 else self.max_distance

        best_word, best_dist = token, allowed_distance + 1
        for word in self.vocabulary:
            if abs(len(word) - len(token)) > allowed_distance:
                continue
            dist = levenshtein(token, word)
            if dist < best_dist:
                best_dist, best_word = dist, word
        return best_word if best_dist <= allowed_distance else token

    def correct_tokens(self, tokens: list[str]) -> list[str]:
        return [self.correct_token(t) for t in tokens]
