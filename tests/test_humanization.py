"""Segurança, grounding, fallback e cache da humanização final."""
from __future__ import annotations

import json
from types import SimpleNamespace

from python.ai.generative_layer import GenerativeLayer
from python.responder import BenefitsEngine
from python.services.decision_cache import DecisionCache


class FakeHumanizerCompletions:
    def __init__(self, text: str = "", error: Exception | None = None):
        self.text = text
        self.error = error
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        content = json.dumps({"humanized_answer": self.text}, ensure_ascii=False)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class FakeHumanizerClient:
    def __init__(self, text: str = "", error: Exception | None = None):
        self.completions = FakeHumanizerCompletions(text, error)
        self.chat = SimpleNamespace(completions=self.completions)


def make_humanizer(monkeypatch, text: str = "", error: Exception | None = None):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeHumanizerClient(text, error)
    layer = GenerativeLayer(client=client)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    return layer, client


def test_humanizer_uses_only_question_and_official_answer(monkeypatch):
    layer, client = make_humanizer(
        monkeypatch,
        "Entendo sua dúvida. A cobrança ocorre no mês seguinte ao atendimento.",
    )
    official = "A cobrança ocorre no mês seguinte ao atendimento."

    result = layer.humanize(official, "Quando esse valor será descontado?")

    assert result.used is True
    assert result.participated is True
    sent = json.loads(client.completions.calls[0]["messages"][1]["content"])
    assert sent == {
        "PERGUNTA_DO_USUARIO": "Quando esse valor será descontado?",
        "RESPOSTA_OFICIAL": official,
    }
    assert client.completions.calls[0]["response_format"]["type"] == "json_schema"


def test_humanizer_rejects_new_percentage(monkeypatch):
    official = "A coparticipação é descontada após a utilização do plano."
    layer, _ = make_humanizer(
        monkeypatch,
        "A coparticipação é de 30% e será descontada após a utilização.",
    )

    result = layer.humanize(official, "Qual é o desconto?")

    assert result.text == official
    assert result.used is False
    assert result.reason == "grounding_rejected:new_numeric_fact"


def test_humanizer_masks_unconfirmed_percentage_from_question(monkeypatch):
    official = "A coparticipação é cobrada após a utilização do plano."
    layer, client = make_humanizer(
        monkeypatch,
        "A coparticipação é cobrada após a utilização do plano.",
    )

    result = layer.humanize(
        official,
        "A empresa cobre 100% quando vou ao pronto-socorro?",
    )

    sent = json.loads(client.completions.calls[0]["messages"][1]["content"])
    assert "100%" not in sent["PERGUNTA_DO_USUARIO"]
    assert "[percentual não confirmado]" in sent["PERGUNTA_DO_USUARIO"]
    assert result.used is True


def test_grounding_accepts_equivalent_number_without_leading_zero():
    error = GenerativeLayer._validate_grounding(
        "O prazo vai até o dia 05 de cada mês.",
        "Você pode solicitar até o dia 5 de cada mês.",
    )

    assert error is None


def test_humanizer_rejects_new_email(monkeypatch):
    official = "Procure a Equipe de Benefícios por este canal."
    layer, _ = make_humanizer(
        monkeypatch,
        "Envie sua dúvida para contato-inventado@empresa.com.br.",
    )

    result = layer.humanize(official, "Qual é o e-mail?")

    assert result.text == official
    assert result.used is False
    assert result.reason == "grounding_rejected:new_email"


def test_humanizer_rejects_new_phone(monkeypatch):
    official = "Procure a Equipe de Benefícios por este canal."
    layer, _ = make_humanizer(
        monkeypatch,
        "Entre em contato pelo telefone +55 (81) 99999-1234.",
    )

    result = layer.humanize(official, "Qual é o telefone?")

    assert result.text == official
    assert result.used is False
    assert result.reason == "grounding_rejected:new_phone"


def test_grounding_accepts_equivalent_official_contacts():
    error = GenerativeLayer._validate_grounding(
        "Contato: beneficios@empresa.com.br ou +55 (81) 99999-1234.",
        "Você pode escrever para BENEFICIOS@empresa.com.br ou ligar para 5581999991234.",
    )

    assert error is None


def test_humanizer_masks_unconfirmed_contacts_from_question(monkeypatch):
    official = "Procure a Equipe de Benefícios por este canal."
    layer, client = make_humanizer(monkeypatch, official)

    result = layer.humanize(
        official,
        "Posso escrever para outro@empresa.com.br ou ligar no (81) 98888-4321?",
    )

    sent = json.loads(client.completions.calls[0]["messages"][1]["content"])
    assert "outro@empresa.com.br" not in sent["PERGUNTA_DO_USUARIO"]
    assert "98888-4321" not in sent["PERGUNTA_DO_USUARIO"]
    assert "[e-mail não confirmado]" in sent["PERGUNTA_DO_USUARIO"]
    assert "[telefone não confirmado]" in sent["PERGUNTA_DO_USUARIO"]
    assert result.used is True


def test_humanizer_api_failure_returns_official_answer(monkeypatch):
    official = "Resposta oficial preservada."
    layer, _ = make_humanizer(monkeypatch, error=TimeoutError("timeout"))

    result = layer.humanize(official, "Minha dúvida")

    assert result.text == official
    assert result.used is False
    assert result.participated is True
    assert result.reason == "api_error:TimeoutError"


def test_engine_humanizes_and_caches_same_question(monkeypatch, tmp_path):
    text = "Olá! O crédito ocorre até o último dia útil de cada mês."
    layer, client = make_humanizer(monkeypatch, text)
    cache_path = tmp_path / "humanization-cache.sqlite3"
    first_engine = BenefitsEngine(
        generative_layer=layer,
        decision_cache=DecisionCache(cache_path, ttl_minutes=5),
    )
    first = first_engine.process("humanized-user", "Quando cai o Vale Alimentação?")

    second_engine = BenefitsEngine(
        generative_layer=layer,
        decision_cache=DecisionCache(cache_path, ttl_minutes=5),
    )
    second = second_engine.process("humanized-user", "Quando cai o Vale Alimentação?")

    assert first.text == text
    assert first.humanization_used is True
    assert first.openai_used is True
    assert second.text == text
    assert second.humanization_used is True
    assert second.humanization_cache_hit is True
    assert second.openai_used is False
    assert len(client.completions.calls) == 1
