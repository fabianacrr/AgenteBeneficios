"""
synonym_expander.py
--------------------
Mecanismo robusto de sinônimos. Constrói um índice reverso (termo -> conceito
canônico) a partir de knowledge/synonyms.json e expande qualquer texto para o
conjunto de conceitos canônicos presentes nele. Extensível apenas editando o
JSON — nenhuma alteração de código é necessária para adicionar sinônimos.

Tanto os termos cadastrados quanto o texto de entrada são normalizados
removendo stopwords antes do casamento de frases. Isso garante que variações
como "perdi meu cartao" e "perdi cartao" (ou "equipe de beneficios" e "equipe
beneficios") convirjam para o mesmo conceito, independentemente de o usuário
usar ou não os conectores/pronomes.
"""
from __future__ import annotations

from python.utils.text_utils import basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


class SynonymExpander:
    def __init__(self):
        cfg = get_config()
        raw = read_json(cfg.knowledge_file("synonyms.json"), {})
        self.concepts: dict[str, list[str]] = {
            k: v for k, v in raw.items() if not k.startswith("_")
        }

        stopwords_data = read_json(cfg.knowledge_file("stopwords.json"), {"stopwords": []})
        self._stopwords = set(basic_clean(w) for w in stopwords_data.get("stopwords", []))

        # índice reverso termo_normalizado_sem_stopwords -> conceito
        self._term_to_concept: dict[str, str] = {}
        for concept, terms in self.concepts.items():
            for term in terms:
                key = self._strip_stopwords(basic_clean(term))
                if key:
                    self._term_to_concept[key] = concept
            key = self._strip_stopwords(basic_clean(concept.replace("_", " ")))
            if key:
                self._term_to_concept[key] = concept

        # ordena termos multi-palavra do mais longo para o mais curto,
        # necessário para casar frases inteiras antes de tokens isolados
        self._multiword_terms = sorted(
            (t for t in self._term_to_concept if " " in t),
            key=len,
            reverse=True,
        )

    def _strip_stopwords(self, text: str) -> str:
        return " ".join(t for t in text.split(" ") if t and t not in self._stopwords)

    def concepts_in_text(self, normalized_text: str) -> set[str]:
        """Retorna o conjunto de conceitos canônicos presentes no texto.
        Aceita texto com ou sem stopwords — elas são removidas internamente
        para garantir casamento consistente com o índice.

        Todas as frases candidatas são verificadas de forma independente
        contra o texto completo (sem consumir/remover trechos já casados),
        evitando que uma frase mais longa "roube" palavras necessárias para
        outra frase válida e mais curta que se sobrepõe a ela."""
        return set(self.matched_terms(normalized_text))

    def matched_terms(self, normalized_text: str) -> dict[str, set[str]]:
        """Retorna conceito -> termos efetivamente encontrados.

        Além do conjunto de conceitos, o roteador de categorias precisa saber
        se a evidência veio de uma expressão específica (``vale transporte``)
        ou de uma palavra genérica (``vale``). Manter essa informação evita
        decisões precipitadas por um único token ambíguo.
        """
        found: dict[str, set[str]] = {}
        clean = self._strip_stopwords(basic_clean(normalized_text))
        padded = f" {clean} "

        for phrase in self._multiword_terms:
            if f" {phrase} " in padded:
                concept = self._term_to_concept[phrase]
                found.setdefault(concept, set()).add(phrase)

        for token in clean.split():
            concept = self._term_to_concept.get(token)
            if concept:
                found.setdefault(concept, set()).add(token)

        return found

    def expand_tokens(self, tokens: list[str]) -> set[str]:
        text = " ".join(tokens)
        return self.concepts_in_text(text)

    def concept_of(self, term: str) -> str | None:
        return self._term_to_concept.get(self._strip_stopwords(basic_clean(term)))
