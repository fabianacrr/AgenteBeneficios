"""
vector_service.py
------------------
Camada de busca vetorial (RAG). Tenta usar ChromaDB com sua função de
embedding padrão. Caso o ChromaDB não esteja disponível no ambiente (ou falhe
ao inicializar), cai automaticamente para um backend TF-IDF + similaridade de
cosseno, implementado sem dependências externas pesadas — garantindo que o
sistema nunca fique sem busca semântica, mesmo em ambientes restritos.

Esta camada é o único ponto de contato com "similaridade vetorial". Trocar de
backend (ex.: para embeddings da OpenAI no futuro) significa apenas editar
config/settings.json (vector_search.backend) e implementar um novo backend
aqui — o restante do motor nunca precisa mudar.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from python.utils.config_loader import get_config
from python.utils.file_utils import read_json
from python.utils.text_utils import basic_clean


class _TfidfBackend:
    """Backend leve, sem dependências externas, usado como fallback."""

    def __init__(self):
        self._docs: dict[str, str] = {}
        self._doc_vectors: dict[str, Counter] = {}
        self._idf: dict[str, float] = {}

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        return [t for t in basic_clean(text).split(" ") if t]

    def index(self, doc_id: str, text: str) -> None:
        self._docs[doc_id] = text
        self._doc_vectors[doc_id] = Counter(self._tokenize(text))
        self._recompute_idf()

    def bulk_index(self, docs: dict[str, str]) -> None:
        self._docs.update(docs)
        for doc_id, text in docs.items():
            self._doc_vectors[doc_id] = Counter(self._tokenize(text))
        self._recompute_idf()

    def _recompute_idf(self) -> None:
        n = max(len(self._doc_vectors), 1)
        df: Counter = Counter()
        for vec in self._doc_vectors.values():
            for term in vec:
                df[term] += 1
        self._idf = {term: math.log((n + 1) / (freq + 1)) + 1 for term, freq in df.items()}

    def _vectorize_query(self, text: str) -> Counter:
        return Counter(self._tokenize(text))

    @staticmethod
    def _cosine(a: Counter, b: Counter, idf: dict[str, float]) -> float:
        common = set(a) & set(b)
        if not common:
            return 0.0
        dot = sum(a[t] * idf.get(t, 1.0) * b[t] * idf.get(t, 1.0) for t in common)
        norm_a = math.sqrt(sum((a[t] * idf.get(t, 1.0)) ** 2 for t in a))
        norm_b = math.sqrt(sum((b[t] * idf.get(t, 1.0)) ** 2 for t in b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    def query(self, text: str, top_k: int = 5) -> list[tuple[str, float]]:
        qvec = self._vectorize_query(text)
        scores = [
            (doc_id, self._cosine(qvec, dvec, self._idf))
            for doc_id, dvec in self._doc_vectors.items()
        ]
        scores.sort(key=lambda x: x[1], reverse=True)
        return [s for s in scores if s[1] > 0][:top_k]


class _ChromaBackend:
    def __init__(self, persist_dir: str, collection_name: str):
        import chromadb  # import local para não exigir dependência se não usada

        self.client = chromadb.PersistentClient(path=persist_dir)
        self.collection = self.client.get_or_create_collection(name=collection_name)

    def bulk_index(self, docs: dict[str, str]) -> None:
        if not docs:
            return
        ids = list(docs.keys())
        texts = [docs[i] for i in ids]
        # upsert evita duplicar em resincronizações
        self.collection.upsert(ids=ids, documents=texts)

    def query(self, text: str, top_k: int = 5) -> list[tuple[str, float]]:
        count = self.collection.count()
        if count == 0:
            return []
        result = self.collection.query(query_texts=[text], n_results=min(top_k, count))
        ids = result.get("ids", [[]])[0]
        distances = result.get("distances", [[]])[0]
        # Converte qualquer distância não negativa em similaridade estável
        # entre 0 e 1. Diferentemente de 1-dist, não zera distâncias > 1.
        out = []
        for doc_id, dist in zip(ids, distances):
            sim = 1.0 / (1.0 + max(float(dist), 0.0))
            out.append((doc_id, sim))
        return out


class VectorService:
    def __init__(self):
        cfg = get_config()
        self.cfg = cfg
        self.enabled = cfg.get("vector_search.enabled", True)
        self.top_k = 5
        self.backend_name = "tfidf"
        self.backend = None

        if not self.enabled:
            return

        preferred = cfg.get("vector_search.backend", "chromadb")
        if preferred == "chromadb":
            try:
                persist_dir = str(cfg.path("paths.chroma_store_dir"))
                collection = cfg.get("vector_search.collection_name", "beneficios_kb")
                self.backend = _ChromaBackend(persist_dir, collection)
                self.backend_name = "chromadb"
            except Exception:
                self.backend = _TfidfBackend()
                self.backend_name = "tfidf"
                self._load_fallback_docs()
        else:
            self.backend = _TfidfBackend()
            self.backend_name = "tfidf"
            self._load_fallback_docs()

    def _fallback_to_tfidf(self) -> None:
        self.backend = _TfidfBackend()
        self.backend_name = "tfidf"
        self._load_fallback_docs()

    def _load_fallback_docs(self) -> None:
        if not isinstance(self.backend, _TfidfBackend):
            return
        base = read_json(self.cfg.path("paths.base_conhecimento_file"), {"items": []})
        docs = {
            item["code"]: f"{item['question']} {' '.join(item.get('keywords', []))}"
            for item in base.get("items", [])
        }
        self.backend.bulk_index(docs)

    def rebuild_index(self, docs: dict[str, str]) -> None:
        """docs: {code: texto_representativo (pergunta + palavras-chave)}"""
        if not self.enabled or self.backend is None:
            return
        try:
            self.backend.bulk_index(docs)
        except Exception:
            # Ambiente sem acesso ao download do modelo de embedding do
            # ChromaDB (ex.: rede restrita) — cai para TF-IDF automaticamente,
            # sem interromper a sincronização.
            self._fallback_to_tfidf()
            self.backend.bulk_index(docs)

    def semantic_scores(self, text: str) -> dict[str, float]:
        if not self.enabled or self.backend is None:
            return {}
        try:
            results = self.backend.query(text, top_k=self.top_k)
        except Exception:
            self._fallback_to_tfidf()
            try:
                results = self.backend.query(text, top_k=self.top_k)
            except Exception:
                return {}
        return {doc_id: score for doc_id, score in results[: self.top_k]}
