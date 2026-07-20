"""Cobertura da seleção restrita OpenAI e de todos os fallbacks."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from python.ai.openai_selector import MATCH_REJEITADO, OpenAICandidateSelector
from python.responder import BenefitsEngine
from python.services.decision_cache import DecisionCache


class FakeCompletions:
    def __init__(self, selected_code: str = "VA002", error: Exception | None = None):
        self.selected_code = selected_code
        self.error = error
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        content = json.dumps({"selected_code": self.selected_code})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class FakeClient:
    def __init__(self, selected_code: str = "VA002", error: Exception | None = None):
        self.completions = FakeCompletions(selected_code, error)
        self.chat = SimpleNamespace(completions=self.completions)


def make_selector(monkeypatch, selected_code: str = "VA002", error: Exception | None = None):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeClient(selected_code, error)
    return OpenAICandidateSelector(client=client), client


def make_cache(tmp_path, name: str = "cache.sqlite3") -> DecisionCache:
    return DecisionCache(tmp_path / name, ttl_minutes=5)


def test_match_exato_does_not_call_openai(monkeypatch, tmp_path):
    selector, client = make_selector(monkeypatch)
    engine = BenefitsEngine(openai_selector=selector, decision_cache=make_cache(tmp_path))

    response = engine.process("exact-user", "Quando cai o Vale Alimentação?")

    assert response.decision_status == "MATCH_EXATO"
    assert response.top_candidate.code == "VA001"
    assert response.text == engine.knowledge_service.get("VA001").answer
    assert response.openai_used is False
    assert client.completions.calls == []


def test_match_aproximado_with_openai_on_uses_only_top_five(monkeypatch, tmp_path):
    selector, client = make_selector(monkeypatch, "VA002")
    engine = BenefitsEngine(openai_selector=selector, decision_cache=make_cache(tmp_path))

    response = engine.process("approx-user", "Meu VA não caiu")

    assert response.decision_status == "MATCH_APROXIMADO"
    assert response.decision_source == "openai"
    assert response.openai_used is True
    assert response.top_candidate.code == "VA002"
    assert response.text == engine.knowledge_service.get("VA002").answer
    assert len(response.ranked_candidates) <= 5
    sent = json.loads(client.completions.calls[0]["messages"][1]["content"])
    assert len(sent["candidates"]) <= 5
    assert all("answer" not in candidate for candidate in sent["candidates"])


def test_match_rejeitado_by_openai_never_returns_candidate_answer(monkeypatch, tmp_path):
    selector, _ = make_selector(monkeypatch, MATCH_REJEITADO)
    engine = BenefitsEngine(openai_selector=selector, decision_cache=make_cache(tmp_path))

    response = engine.process("reject-user", "Quero informação sobre meu benefício")

    assert response.decision_status == "MATCH_REJEITADO"
    assert response.matched is False
    assert response.fallback is True
    assert response.top_candidate is None


def test_openai_off_uses_rag_without_api_call(monkeypatch, tmp_path):
    selector, client = make_selector(monkeypatch)
    selector.enabled = False
    engine = BenefitsEngine(openai_selector=selector, decision_cache=make_cache(tmp_path))

    response = engine.process("off-user", "Meu VA não caiu")

    assert response.matched is True
    assert response.top_candidate.code == "VA002"
    assert response.decision_source == "rag"
    assert response.openai_used is False
    assert client.completions.calls == []


@pytest.mark.parametrize(
    "error",
    [RuntimeError("falha da API"), ConnectionError("API indisponível"), TimeoutError("timeout")],
    ids=["api_failure", "api_unavailable", "timeout"],
)
def test_openai_errors_fall_back_to_rag(monkeypatch, tmp_path, error):
    selector, _ = make_selector(monkeypatch, error=error)
    engine = BenefitsEngine(openai_selector=selector, decision_cache=make_cache(tmp_path))

    response = engine.process(f"error-{type(error).__name__}", "Meu VA não caiu")

    assert response.matched is True
    assert response.top_candidate.code == "VA002"
    assert response.decision_source == "rag_openai_fallback"
    assert response.openai_used is True
    assert response.text == engine.knowledge_service.get("VA002").answer


def test_cache_avoids_repeated_openai_call_for_same_user(monkeypatch, tmp_path):
    selector, client = make_selector(monkeypatch, "VA002")
    cache_path = tmp_path / "persistent-cache.sqlite3"
    first_engine = BenefitsEngine(
        openai_selector=selector,
        decision_cache=DecisionCache(cache_path, ttl_minutes=5),
    )
    first = first_engine.process("cache-user", "Meu VA não caiu")

    second_engine = BenefitsEngine(
        openai_selector=selector,
        decision_cache=DecisionCache(cache_path, ttl_minutes=5),
    )
    second = second_engine.process("cache-user", "Meu VA não caiu")

    assert first.decision_source == "openai"
    assert second.decision_source == "openai_cache"
    assert second.cache_hit is True
    assert second.openai_used is False
    assert second.top_candidate.code == "VA002"
    assert len(client.completions.calls) == 1
