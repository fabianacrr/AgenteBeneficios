"""
intent_extractor.py
--------------------
Identifica a intenção do usuário comparando o texto normalizado com as frases-
gatilho cadastradas em knowledge/intents.json, usando similaridade de tokens
(Jaccard) combinada com match de conceitos canônicos (via SynonymExpander).
Isso permite que frases nunca vistas literalmente ainda assim convirjam para
a intenção correta, desde que compartilhem conceitos/tokens relevantes.
"""
from __future__ import annotations

from dataclasses import dataclass

from python.core.tokenizer import Tokenizer
from python.core.synonym_expander import SynonymExpander
from python.utils.text_utils import basic_clean, jaccard_similarity
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


@dataclass
class IntentMatch:
    intent_id: str
    category: str
    score: float
    concept_tags: list[str]


class IntentExtractor:
    def __init__(self, tokenizer: Tokenizer | None = None, synonym_expander: SynonymExpander | None = None):
        cfg = get_config()
        data = read_json(cfg.knowledge_file("intents.json"), {"intents": []})
        self.intents = data.get("intents", [])
        self.tokenizer = tokenizer or Tokenizer()
        self.synonyms = synonym_expander or SynonymExpander()

        # pré-computa tokens das frases-gatilho para performance O(intents) por consulta,
        # nunca O(base_de_conhecimento)
        self._precomputed = []
        for intent in self.intents:
            trigger_tokens = [
                self.tokenizer.tokenize(p) for p in intent.get("trigger_phrases", [])
            ]
            self._precomputed.append((intent, trigger_tokens))

    # abaixo deste limiar, a similaridade textual é considerada ruído (ex.:
    # uma única palavra genérica em comum) e não deve, sozinha, habilitar o
    # bônus de conceito — evita falsos positivos de intenção em perguntas
    # genéricas ("como funciona X?").
    _MIN_PHRASE_SIMILARITY = 0.3

    def extract(self, normalized_text: str) -> IntentMatch | None:
        query_tokens = self.tokenizer.tokenize(normalized_text)
        query_concepts = self.synonyms.expand_tokens(query_tokens)

        best: IntentMatch | None = None
        best_raw_score = 0.0
        for intent, trigger_tokens_list in self._precomputed:
            concept_tags = set(intent.get("concept_tags", []))
            concept_overlap = len(concept_tags & query_concepts)
            strong_concept_match = intent.get("intent_id") in query_concepts

            best_phrase_score = 0.0
            for trigger_tokens in trigger_tokens_list:
                sim = jaccard_similarity(query_tokens, trigger_tokens)
                best_phrase_score = max(best_phrase_score, sim)

            if best_phrase_score < self._MIN_PHRASE_SIMILARITY and not strong_concept_match:
                continue

            # score combinado: similaridade textual + bônus por conceito canônico
            raw_score = best_phrase_score + (0.25 * concept_overlap) + (0.25 if strong_concept_match else 0.0)
            if raw_score <= 0:
                continue
            if best is None or raw_score > best_raw_score:
                best_raw_score = raw_score
                best = IntentMatch(
                    intent_id=intent["intent_id"],
                    category=intent["category"],
                    score=min(raw_score, 1.0),
                    concept_tags=list(concept_tags),
                )
        return best
