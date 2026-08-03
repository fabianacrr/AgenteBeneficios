"""
knowledge_service.py
---------------------
Carrega base_conhecimento.json (gerado por sync_base.py) e mantém, em
memória, índices invertidos por:
  - token de palavra-chave
  - conceito canônico (sinônimo)
  - categoria
  - intenção

Isso é o que garante que o sistema escale de 100 para 50.000 perguntas sem
alterar código: a busca de candidatos nunca varre a base inteira, apenas
consulta os índices (evita algoritmos quadráticos, conforme exigido).
"""
from __future__ import annotations

from collections import defaultdict

from python.models.question import KnowledgeQuestion
from python.core.synonym_expander import SynonymExpander
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config
from python.utils.text_utils import basic_clean


class KnowledgeService:
    def __init__(self, synonym_expander: SynonymExpander | None = None):
        cfg = get_config()
        self.cfg = cfg
        self.synonyms = synonym_expander or SynonymExpander()
        self.items: dict[str, KnowledgeQuestion] = {}

        self._by_keyword: dict[str, set[str]] = defaultdict(set)
        self._by_concept: dict[str, set[str]] = defaultdict(set)
        self._by_category: dict[str, set[str]] = defaultdict(set)
        self._by_intent: dict[str, set[str]] = defaultdict(set)
        self._item_concepts: dict[str, set[str]] = {}
        self._by_exact_question: dict[str, str] = {}

        self.load()

    def load(self) -> None:
        raw = read_json(self.cfg.path("paths.base_conhecimento_file"), {"items": []})
        self.items.clear()
        self._by_keyword.clear()
        self._by_concept.clear()
        self._by_category.clear()
        self._by_intent.clear()
        self._item_concepts.clear()
        self._by_exact_question.clear()

        for row in raw.get("items", []):
            item = KnowledgeQuestion(
                code=row["code"],
                question=row["question"],
                answer=row["answer"],
                category=row["category"],
                keywords=row.get("keywords", []),
                intent_id=row.get("intent_id"),
                intent_inferred=bool(row.get("intent_inferred", False)),
                row_number=row.get("row_number"),
            )
            self.items[item.code] = item
            self._index_item(item)

    def _index_item(self, item: KnowledgeQuestion) -> None:
        self._by_exact_question[basic_clean(item.question)] = item.code
        for kw in item.keywords:
            self._by_keyword[basic_clean(kw)].add(item.code)
        for tok in basic_clean(item.question).split(" "):
            if tok:
                self._by_keyword[tok].add(item.code)

        concepts = self.synonyms.concepts_in_text(basic_clean(item.question))
        concepts |= self.synonyms.concepts_in_text(" ".join(item.keywords))
        self._item_concepts[item.code] = concepts
        for c in concepts:
            self._by_concept[c].add(item.code)

        self._by_category[item.category].add(item.code)
        if item.intent_id:
            self._by_intent[item.intent_id].add(item.code)

    def concepts_of(self, code: str) -> set[str]:
        return self._item_concepts.get(code, set())

    def candidates_for(
        self,
        query_tokens: list[str],
        query_concepts: set[str],
        intent_id: str | None = None,
        category_hint: str | None = None,
    ) -> set[str]:
        """Une candidatos vindos de qualquer índice relevante (busca por
        conceito, palavra-chave, intenção ou categoria) — O(1) por lookup."""
        candidates: set[str] = set()
        for c in query_concepts:
            candidates |= self._by_concept.get(c, set())
        for tok in query_tokens:
            candidates |= self._by_keyword.get(tok, set())
        if intent_id:
            candidates |= self._by_intent.get(intent_id, set())
        if category_hint:
            candidates |= self._by_category.get(category_hint, set())
        return candidates

    def get(self, code: str) -> KnowledgeQuestion | None:
        return self.items.get(code)

    def exact_match(self, normalized_question: str) -> KnowledgeQuestion | None:
        code = self._by_exact_question.get(basic_clean(normalized_question))
        return self.items.get(code) if code else None

    def all_items(self) -> list[KnowledgeQuestion]:
        return list(self.items.values())

    def size(self) -> int:
        return len(self.items)
