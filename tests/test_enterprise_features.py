from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook

from python.ai.openai_selector import OpenAICandidateSelector
from python.responder import BenefitsEngine
from python.services.lexical_search import BM25LexicalSearch
from python.services.semantic_cache import SemanticDecisionCache
from python.services.supervised_learning import SupervisedLearningService


class _Completions:
    def __init__(self, selected_code):
        self.selected_code = selected_code
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({"selected_code": self.selected_code})
        ))])


def _selector(monkeypatch, code="VA002"):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    completions = _Completions(code)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    selector = OpenAICandidateSelector(client=client)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    return selector, completions


def test_bm25_complements_vector_retrieval():
    search = BM25LexicalSearch({
        "VA001": "vale alimentação data recarga primeiro dia",
        "VT003": "vale transporte mudança endereço trajeto ônibus",
    })
    results = search.query("alterar endereço do transporte", top_k=2)
    assert results[0][0] == "VT003"
    assert 0 < results[0][1] <= 1


def test_semantic_cache_reuses_only_official_candidate(tmp_path):
    cache = SemanticDecisionCache(tmp_path / "semantic.sqlite3")
    cache.set("quando recarrega", ["VA001", "VA002", "VT001"], "model", "VA001")
    assert cache.get(["VA001", "VA002", "VT001"], "model") == "VA001"
    assert cache.get(["PS001", "PO001"], "model") is None


def test_shadow_mode_never_changes_pipeline_answer(monkeypatch, tmp_path):
    selector, completions = _selector(monkeypatch, "VT015")
    engine = BenefitsEngine(openai_selector=selector)
    engine.decision_mode = "shadow"
    engine.shadow_log_path = tmp_path / "shadow.jsonl"

    response = engine.process("shadow-user", "Meu VA não caiu")

    assert response.top_candidate.code == "VA002"
    assert response.shadow_selected_code == "VT015"
    assert response.shadow_agreement is False
    assert response.decision_source == "rag"
    assert len(completions.calls) == 1
    record = json.loads(engine.shadow_log_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["pipeline_selected_code"] == "VA002"
    assert record["openai_selected_code"] == "VT015"
    assert record["correlation_id"] == response.correlation_id


def test_decision_mode_off_skips_only_reranker(monkeypatch):
    selector, completions = _selector(monkeypatch, "VT015")
    engine = BenefitsEngine(openai_selector=selector)
    engine.decision_mode = "off"

    response = engine.process("decision-off-user", "Meu VA não caiu")

    assert response.top_candidate.code == "VA002"
    assert response.reranker_used is False
    assert response.shadow_selected_code is None
    assert completions.calls == []


def test_supervised_learning_requires_review_before_publishing(tmp_path):
    events = tmp_path / "events.jsonl"
    suggestions = tmp_path / "suggestions.json"
    audit = tmp_path / "audit.jsonl"
    timestamp = datetime.now(timezone.utc).isoformat()
    with events.open("w", encoding="utf-8") as target:
        for _index in range(5):
            target.write(json.dumps({
                "timestamp": timestamp,
                "question": "meu vale alimentação não caiu",
                "analyst_answer": "Caso individual verificado pelo analista",
                "category_suggested": "vale_alimentacao",
            }) + "\n")
    service = SupervisedLearningService(events, suggestions, audit)
    discovered = service.discover()
    suggestion = discovered[0]
    assert suggestion["knowledge_type"] == "suggestion_not_official"
    assert suggestion["status"] == "pending"

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["codigo", "categoria", "pergunta", "resposta", "palavras_chave", "intent_id"])
    spreadsheet = tmp_path / "official.xlsx"
    workbook.save(spreadsheet)

    service.review(suggestion["id"], approved=True, reviewer="RH Teste")
    result = service.publish_official(
        suggestion["id"],
        reviewer="RH Teste",
        code="VA999",
        category="vale_alimentacao",
        official_answer="Resposta revisada e aprovada pelo RH.",
        spreadsheet_path=spreadsheet,
        synchronize=False,
    )
    assert result["suggestion"]["status"] == "published_official"
    saved = load_workbook(spreadsheet).active
    assert saved.cell(row=2, column=1).value == "VA999"
    assert saved.cell(row=2, column=4).value == "Resposta revisada e aprovada pelo RH."
