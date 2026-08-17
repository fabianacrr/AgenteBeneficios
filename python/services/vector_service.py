"""Busca vetorial global com ChromaDB e fallback local seguro.

O documento indexado representa a linha oficial inteira. A categoria nunca é
usada como filtro de recuperação: ela é apenas um atributo do candidato que
for escolhido ao fim do pipeline.
"""
from __future__ import annotations

import math
import os
import re
import time
from collections import Counter
from typing import Any

from python.utils.config_loader import get_config
from python.utils.file_utils import read_json
from python.utils.text_utils import basic_clean
from python.services.feature_flags import FeatureFlags
from python.services.lexical_search import BM25LexicalSearch
from python.services.index_manifest import IndexManifestService


class _TfidfBackend:
    """Fallback local global; mantém o agente operacional sem API/modelo."""

    def __init__(self):
        self._doc_vectors: dict[str, Counter] = {}
        self._idf: dict[str, float] = {}

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        return [token for token in basic_clean(text).split() if token]

    def bulk_index(self, docs: dict[str, str], metadatas: dict[str, dict] | None = None) -> None:
        self._doc_vectors = {
            doc_id: Counter(self._tokenize(text)) for doc_id, text in docs.items()
        }
        document_count = max(len(self._doc_vectors), 1)
        frequencies: Counter = Counter()
        for vector in self._doc_vectors.values():
            frequencies.update(vector.keys())
        self._idf = {
            term: math.log((document_count + 1) / (frequency + 1)) + 1
            for term, frequency in frequencies.items()
        }

    def incremental_index(
        self,
        upserts: dict[str, str],
        metadatas: dict[str, dict] | None,
        removed_ids: list[str],
        all_docs: dict[str, str],
    ) -> None:
        # O fallback é local e não gera custo externo. Reconstruí-lo mantém o
        # IDF correto depois de inclusões/remoções.
        self.bulk_index(all_docs)

    @staticmethod
    def _cosine(a: Counter, b: Counter, idf: dict[str, float]) -> float:
        common = set(a) & set(b)
        if not common:
            return 0.0
        dot = sum(a[t] * b[t] * idf.get(t, 1.0) ** 2 for t in common)
        norm_a = math.sqrt(sum((a[t] * idf.get(t, 1.0)) ** 2 for t in a))
        norm_b = math.sqrt(sum((b[t] * idf.get(t, 1.0)) ** 2 for t in b))
        return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0

    def query(self, text: str, top_k: int = 8) -> list[tuple[str, float]]:
        query_vector = Counter(self._tokenize(text))
        scores = [
            (doc_id, self._cosine(query_vector, vector, self._idf))
            for doc_id, vector in self._doc_vectors.items()
        ]
        scores.sort(key=lambda item: (item[1], item[0]), reverse=True)
        return [item for item in scores if item[1] > 0][:top_k]


class _OpenAIEmbeddingProvider:
    """Gera embeddings explicitamente para não acoplar o índice ao Chroma."""

    def __init__(self, model: str, dimensions: int | None, timeout: float, max_retries: int):
        from openai import OpenAI

        self.model = model
        self.dimensions = dimensions
        self.client = OpenAI(
            api_key=os.environ["OPENAI_API_KEY"],
            timeout=timeout,
            max_retries=max_retries,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        kwargs: dict[str, Any] = {"model": self.model, "input": texts}
        if self.dimensions:
            kwargs["dimensions"] = self.dimensions
        response = self.client.embeddings.create(**kwargs)
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]


class _ChromaBackend:
    def __init__(
        self,
        persist_dir: str,
        collection_name: str,
        embedding_provider: _OpenAIEmbeddingProvider | None = None,
    ):
        import chromadb

        self.embedding_provider = embedding_provider
        self.client = chromadb.PersistentClient(path=persist_dir)
        metadata = {"hnsw:space": "cosine"} if embedding_provider else None
        self.collection = self.client.get_or_create_collection(
            name=collection_name,
            metadata=metadata,
        )

    def bulk_index(self, docs: dict[str, str], metadatas: dict[str, dict] | None = None) -> None:
        if not docs:
            return
        ids = list(docs)
        existing_ids = set(self.collection.get().get("ids", []))
        stale_ids = list(existing_ids - set(ids))
        if stale_ids:
            self.collection.delete(ids=stale_ids)

        for offset in range(0, len(ids), 500):
            batch_ids = ids[offset:offset + 500]
            documents = [docs[doc_id] for doc_id in batch_ids]
            kwargs: dict[str, Any] = {"ids": batch_ids, "documents": documents}
            if metadatas is not None:
                kwargs["metadatas"] = [metadatas[doc_id] for doc_id in batch_ids]
            if self.embedding_provider is not None:
                kwargs["embeddings"] = self.embedding_provider.embed(documents)
            self.collection.upsert(**kwargs)

    def incremental_index(
        self,
        upserts: dict[str, str],
        metadatas: dict[str, dict] | None,
        removed_ids: list[str],
        all_docs: dict[str, str],
    ) -> None:
        ids = list(upserts)
        for offset in range(0, len(ids), 500):
            batch_ids = ids[offset:offset + 500]
            documents = [upserts[doc_id] for doc_id in batch_ids]
            kwargs: dict[str, Any] = {"ids": batch_ids, "documents": documents}
            if metadatas is not None:
                kwargs["metadatas"] = [metadatas[doc_id] for doc_id in batch_ids]
            if self.embedding_provider is not None:
                # Somente documentos adicionados/alterados geram embeddings.
                kwargs["embeddings"] = self.embedding_provider.embed(documents)
            self.collection.upsert(**kwargs)
        # Exclusões ficam por último: falha ao gerar embeddings não remove
        # documentos ainda pertencentes à última base válida.
        if removed_ids:
            self.collection.delete(ids=removed_ids)

    def query(self, text: str, top_k: int = 8) -> list[tuple[str, float]]:
        count = self.collection.count()
        if not count:
            return []
        kwargs: dict[str, Any] = {"n_results": min(top_k, count)}
        if self.embedding_provider is None:
            kwargs["query_texts"] = [text]
        else:
            kwargs["query_embeddings"] = self.embedding_provider.embed([text])
        result = self.collection.query(**kwargs)
        ids = result.get("ids", [[]])[0]
        distances = result.get("distances", [[]])[0]
        if self.embedding_provider is not None:
            return [
                (doc_id, max(0.0, min(1.0, 1.0 - float(distance))))
                for doc_id, distance in zip(ids, distances)
            ]
        return [
            (doc_id, 1.0 / (1.0 + max(float(distance), 0.0)))
            for doc_id, distance in zip(ids, distances)
        ]


class VectorService:
    def __init__(self):
        self.cfg = get_config()
        self.flags = FeatureFlags()
        self.enabled = self.cfg.get("vector_search.enabled", True)
        configured_top_k = int(self.cfg.get("vector_search.top_k", 8))
        self.top_k = min(10, max(5, configured_top_k))
        self.backend_name = "disabled"
        self.backend = None
        self.collection_name = self._configured_collection_name()
        self.lexical = BM25LexicalSearch()
        self.last_retrieval_metrics: dict[str, float | bool] = {}

        if not self.enabled:
            return

        try:
            self.backend = self._build_configured_backend()
        except Exception:
            self._fallback_to_tfidf()
        self._load_lexical_docs()

    def _configured_collection_name(self) -> str:
        default = self.cfg.get("vector_search.collection_name", "beneficios_kb")
        configured = self.cfg.get("vector_search.collections_by_environment", {}) or {}
        return str(configured.get(self.cfg.environment, default))

    def _build_configured_backend(self):
        if self.cfg.get("vector_search.backend", "chromadb") != "chromadb":
            self._fallback_to_tfidf()
            return self.backend

        provider_name = self.cfg.get("vector_search.embedding_provider", "chromadb_default")
        provider = None
        collection = self.collection_name
        if provider_name == "openai":
            if self.cfg.get("openai.enabled", False) is not True:
                raise RuntimeError("OpenAI desativada na configuração")
            if not os.getenv("OPENAI_API_KEY"):
                raise RuntimeError("OPENAI_API_KEY ausente para embeddings")
            model = self.cfg.get("vector_search.embedding_model", "text-embedding-3-small")
            dimensions = self.cfg.get("vector_search.embedding_dimensions")
            provider = _OpenAIEmbeddingProvider(
                model=model,
                dimensions=int(dimensions) if dimensions else None,
                timeout=float(self.cfg.get("vector_search.embedding_timeout_seconds", 10)),
                max_retries=int(self.cfg.get("vector_search.embedding_max_retries", 1)),
            )
            safe_model = re.sub(r"[^a-zA-Z0-9_-]", "_", model)
            collection = f"{collection}_openai_{safe_model}"[:63]
        self.collection_name = collection

        backend = _ChromaBackend(
            str(self.cfg.path("paths.chroma_store_dir")),
            collection,
            embedding_provider=provider,
        )
        self.backend_name = "chromadb_openai" if provider else "chromadb_default"
        return backend

    def _fallback_to_tfidf(self) -> None:
        self.backend = _TfidfBackend()
        self.backend_name = "tfidf"
        self._load_fallback_docs()

    def _load_fallback_docs(self) -> None:
        base = read_json(self.cfg.path("paths.base_conhecimento_file"), {"items": []})
        docs = {
            item["code"]: self._document_text(item)
            for item in base.get("items", [])
        }
        self.backend.bulk_index(docs)

    def _load_lexical_docs(self) -> None:
        base = read_json(self.cfg.path("paths.base_conhecimento_file"), {"items": []})
        self.lexical.rebuild({
            item["code"]: self._document_text(item)
            for item in base.get("items", [])
            if item.get("code")
        })

    @staticmethod
    def _document_text(item: dict) -> str:
        keywords = ", ".join(str(keyword) for keyword in item.get("keywords") or [])
        return (
            f"[Categoria: {item.get('category') or ''}] "
            f"[Código: {item.get('code') or ''}] "
            f"Pergunta: {item.get('question') or ''} | "
            f"Resposta: {item.get('answer') or ''} | "
            f"Palavras-chave: {keywords}"
        ).strip()

    def _prepare_documents(
        self,
        docs: dict[str, str],
        items: list[dict] | None = None,
    ) -> tuple[dict[str, str], dict[str, dict]]:
        if items is None:
            base = read_json(self.cfg.path("paths.base_conhecimento_file"), {"items": []})
            items = base.get("items", [])
        items_by_code = {item["code"]: item for item in items}
        enriched_docs: dict[str, str] = {}
        metadatas: dict[str, dict] = {}
        for code, fallback_text in docs.items():
            item = items_by_code.get(code)
            if item is None:
                enriched_docs[code] = fallback_text
                metadatas[code] = {"code": code}
                continue
            enriched_docs[code] = self._document_text(item)
            metadata: dict[str, Any] = {
                "code": code,
                "category": str(item.get("category") or ""),
                "question": str(item.get("question") or ""),
                "answer": str(item.get("answer") or ""),
                "keywords": ", ".join(item.get("keywords") or []),
            }
            if item.get("intent_id"):
                metadata["intent_id"] = str(item["intent_id"])
                metadata["intent_inferred"] = bool(item.get("intent_inferred", False))
            if item.get("row_number") is not None:
                metadata["row_number"] = int(item["row_number"])
            metadatas[code] = metadata
        return enriched_docs, metadatas

    def rebuild_index(self, docs: dict[str, str]) -> None:
        if not self.enabled or self.backend is None:
            return
        enriched_docs, metadatas = self._prepare_documents(docs)
        try:
            self.backend.bulk_index(enriched_docs, metadatas)
        except Exception:
            self._fallback_to_tfidf()
            self.backend.bulk_index(enriched_docs, metadatas)
        self.lexical.rebuild(enriched_docs)
        IndexManifestService().write(
            collection=self.collection_name,
            backend=self.backend_name,
            item_count=len(enriched_docs),
        )

    def update_index_incremental(
        self,
        *,
        upsert_items: list[dict],
        removed_codes: list[str],
        all_items: list[dict],
        strict: bool = True,
    ) -> None:
        """Aplica apenas o delta persistente e reconstrói índices locais baratos.

        Em sincronização oficial, ``strict`` impede publicar uma base nova se
        o Chroma/OpenAI configurado estiver indisponível. O chatbot continua
        usando a última base válida.
        """
        if not self.enabled or self.backend is None:
            if strict:
                raise RuntimeError("Busca vetorial indisponível para sincronização")
            return
        configured_backend = self.cfg.get("vector_search.backend", "chromadb")
        if strict and configured_backend == "chromadb" and not self.backend_name.startswith("chromadb"):
            raise RuntimeError(
                "ChromaDB/embeddings indisponíveis; atualização oficial não publicada"
            )

        all_docs = {
            item["code"]: self._document_text(item)
            for item in all_items
            if item.get("code")
        }
        upsert_docs = {
            item["code"]: self._document_text(item)
            for item in upsert_items
            if item.get("code")
        }
        prepared_upserts, metadatas = self._prepare_documents(
            upsert_docs,
            upsert_items,
        )
        try:
            self.backend.incremental_index(
                prepared_upserts,
                metadatas,
                list(removed_codes),
                all_docs,
            )
        except Exception:
            if strict:
                raise
            self._fallback_to_tfidf()
            self.backend.bulk_index(all_docs)
        self.lexical.rebuild(all_docs)

    def semantic_scores(self, text: str) -> dict[str, float]:
        if not self.enabled or self.backend is None:
            return {}
        try:
            results = self.backend.query(text, top_k=self.top_k)
            if not results and self.backend_name.startswith("chromadb"):
                self._fallback_to_tfidf()
                results = self.backend.query(text, top_k=self.top_k)
        except Exception:
            self._fallback_to_tfidf()
            try:
                results = self.backend.query(text, top_k=self.top_k)
            except Exception:
                return {}
        return {doc_id: score for doc_id, score in results[:self.top_k]}

    @staticmethod
    def _rrf(rankings: list[list[str]], limit: int, rrf_k: int) -> list[str]:
        scores: dict[str, float] = {}
        for ranking in rankings:
            for rank, code in enumerate(ranking, start=1):
                scores[code] = scores.get(code, 0.0) + 1.0 / (rrf_k + rank)
        return [
            code for code, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]
        ]

    def retrieve(self, text: str) -> tuple[dict[str, float], list[str]]:
        """Recupera globalmente e funde listas sem alterar a escala semântica.

        A RRF escolhe quais códigos chegam ao ranking. Os scores retornados
        continuam sendo os de embedding; itens exclusivamente lexicais recebem
        somente um piso conservador e ainda precisam passar pelos demais gates.
        """
        vector_started = time.perf_counter()
        vector_scores = self.semantic_scores(text)
        vector_ms = (time.perf_counter() - vector_started) * 1000
        vector_ranking = list(vector_scores)
        lexical_enabled = (
            self.flags.enabled("lexical_retrieval", True)
            and self.cfg.get("hybrid_search.enabled", True) is True
        )
        lexical_started = time.perf_counter()
        lexical_results = self.lexical.query(
            text,
            top_k=int(self.cfg.get("hybrid_search.lexical_top_k", self.top_k)),
        ) if lexical_enabled else []
        lexical_ms = (time.perf_counter() - lexical_started) * 1000
        lexical_ranking = [code for code, _ in lexical_results]
        if lexical_ranking:
            codes = self._rrf(
                [vector_ranking, lexical_ranking],
                self.top_k,
                int(self.cfg.get("hybrid_search.rrf_k", 60)),
            )
        else:
            codes = vector_ranking[:self.top_k]
        lexical_floor = float(
            self.cfg.get("hybrid_search.lexical_similarity_floor", 0.05)
        )
        scores = {
            code: vector_scores.get(code, lexical_floor)
            for code in codes
        }
        self.last_retrieval_metrics = {
            "vector_search_ms": round(vector_ms, 3),
            "lexical_search_ms": round(lexical_ms, 3),
            "hybrid_search_used": bool(lexical_ranking),
        }
        return scores, codes
