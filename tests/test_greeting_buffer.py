from python.core.normalizer import Normalizer
from python.utils.config_loader import get_config
from python.utils.file_utils import read_json


def test_consolidated_greetings_are_removed_before_question():
    normalizer = Normalizer()

    question, had_greeting = normalizer.strip_greetings(
        "Oi\nBom dia\nTudo bem?\nMeu VA não caiu."
    )

    assert had_greeting is True
    assert question == "meu va nao caiu"


def test_greeting_before_transport_question_is_removed():
    normalizer = Normalizer()

    question, had_greeting = normalizer.strip_greetings(
        "Bom dia\nVale transporte caiu errado."
    )

    assert had_greeting is True
    assert question == "vale transporte caiu errado"


def test_multiple_greetings_without_question_are_pure_greeting():
    normalizer = Normalizer()

    assert normalizer.is_pure_greeting("Olá\nTudo bem?\nBoa tarde") is True


def test_engine_processes_only_effective_question(engine):
    response = engine.process(
        "greeting-buffer-question",
        "Oi\nBom dia\nTudo bem?\nMeu VA não caiu.",
    )

    assert response.matched is True
    assert response.top_candidate is not None
    assert response.top_candidate.code == "VA002"


def test_engine_returns_configured_welcome_for_only_greetings(engine):
    response = engine.process(
        "greeting-buffer-only",
        "Olá\nTudo bem?\nBoa tarde",
    )
    cfg = get_config()
    expected = read_json(cfg.knowledge_file("greetings.json"), {})["welcome_message"]

    assert response.matched is True
    assert response.top_candidate is None
    assert response.text == expected
