from python.ai.conversation_understanding import UnderstandingResult
from python.responder import BenefitsEngine


class FakeUnderstanding:
    def __init__(self, result: UnderstandingResult):
        self.result = result
        self.calls = []

    def interpret(self, caption, history=None):
        self.calls.append((caption, history))
        return self.result

    def interpret_message(self, message, history=None, *, has_image=False):
        self.calls.append((message, history, has_image))
        return self.result


def test_image_without_caption_asks_for_context_without_fallback():
    engine = BenefitsEngine()

    response = engine.process("image-only", "Oi\n[imagem_enviada]")

    assert response.matched is True
    assert response.fallback is False
    assert response.intent_id == "imagem_aguardando_contexto"
    assert "qual é a sua dúvida" in response.text


def test_image_with_success_caption_does_not_search_rag():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SOCIAL_SUCCESS",
            resolved_query="",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "image-success",
        "[imagem_enviada]\nConsegui, muito obrigado!",
    )

    assert response.matched is True
    assert response.fallback is False
    assert response.top_candidate is None
    assert response.intent_id == "conclusao_satisfacao"
    assert response.openai_used is True
    assert understanding.calls[0][0] == "Consegui, muito obrigado!"


def test_image_caption_query_continues_through_official_rag():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SEARCH_RAG",
            resolved_query="Quando cai o Vale Alimentação?",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "image-query",
        "[imagem_enviada]\nApareceu isso. Quando meu VA cai?",
    )

    assert response.matched is True
    assert response.fallback is False
    assert response.top_candidate is not None
    assert response.openai_used is True


def test_unintelligible_image_caption_can_request_human_handoff():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="HUMAN_HANDOFF",
            resolved_query="",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "image-unintelligible",
        "[imagem_enviada]\nIsso aqui ó",
    )

    assert response.fallback is True
    assert response.matched is False
    assert response.decision_source == "conversation_understanding"
