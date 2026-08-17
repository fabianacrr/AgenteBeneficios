import json
from types import SimpleNamespace

from python.ai.conversation_understanding import (
    ConversationUnderstandingLayer,
    UnderstandingResult,
)
from python.ai.openai_selector import SelectionResult
from python.responder import BenefitsEngine
from python.services.decision_cache import DecisionCache
from python.models.conversation_state import ConversationStatus


class FakeUnderstanding:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def interpret_message(self, message, history=None, *, has_image=False):
        self.calls.append({
            "message": message,
            "history": history,
            "has_image": has_image,
        })
        return self.result

    def interpret(self, caption, history=None):
        return self.interpret_message(caption, history, has_image=True)


class SequenceUnderstanding:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def interpret_message(self, message, history=None, *, has_image=False):
        self.calls.append(message)
        return self.results.pop(0)

    def interpret(self, caption, history=None):
        return self.interpret_message(caption, history, has_image=True)


class SelectingReranker:
    available = True
    model = "test-reranker"

    def __init__(self, code):
        self.code = code
        self.calls = []

    def select(self, user_query, candidates, conversation_context=None):
        self.calls.append((user_query, candidates, conversation_context))
        return SelectionResult(
            selected_code=self.code,
            participated=True,
            reason="model_selected",
        )


class FakeOpenAIClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(self.payload, ensure_ascii=False)
                    )
                )
            ]
        )


def test_explicit_rejection_of_official_answer_goes_to_human_handoff():
    """Uma resposta oficial já rejeitada não pode ser pesquisada e repetida."""
    engine = BenefitsEngine()

    first = engine.process(
        "rejected-answer-user",
        "Quando cai o Vale Alimentação?",
    )
    second = engine.process(
        "rejected-answer-user",
        "Não foi essa a minha dúvida.",
    )
    context = engine.get_context("rejected-answer-user")

    assert first.matched is True
    assert first.top_candidate is not None
    assert second.fallback is True
    assert second.decision_source == "conversation_understanding"
    assert second.text != first.text
    assert context.status == ConversationStatus.AGUARDANDO_ANALISTA


def test_answer_rejection_requires_a_previous_official_answer():
    """A frase isolada não ganha autoridade operacional sem histórico válido."""
    layer = ConversationUnderstandingLayer()

    result = layer.interpret_message("Não foi essa a minha dúvida.", [])

    assert result.action == "SEARCH_RAG"


def test_openai_semantic_rejection_overrides_clarification(monkeypatch):
    """Variações livres reconhecidas pelo modelo também impedem repetição."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "ASK_CLARIFICATION",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": "Pode explicar novamente?",
        "context_topic": "Vale-Alimentação",
        "health_transition_relation": "UNRELATED",
        "previous_answer_relation": "REJECTED",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "Essa orientação não tem relação com o que preciso.",
        [{
            "question": "Quando recebo o proporcional da admissão?",
            "delivered_answer": "Consulte o extrato do cartão.",
            "official_answer": "Consulte o extrato do cartão.",
            "candidate_code": "VA006",
            "category": "vale_alimentacao",
            "intent_id": "va_nao_recebido",
            "matched": True,
        }],
    )

    assert result.action == "HUMAN_HANDOFF"
    assert result.search_queries == ()


def test_requested_vt_details_handoff_instead_of_repeating_official_answer():
    """Reproduz o caso real: a pessoa informa os meses pedidos no turno anterior."""
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SEARCH_RAG",
            resolved_query="Não recebi a recarga do meu Vale-Transporte. O que fazer?",
            search_queries=(
                "Não recebi a recarga do meu Vale-Transporte. O que fazer?",
            ),
            context_topic="Vale-Transporte",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    first = engine.process(
        "vt-details-user",
        "Não recebi a recarga do meu Vale-Transporte. O que fazer?",
    )
    second = engine.process(
        "vt-details-user",
        "Os meses são junho e julho; o crédito veio zerado.",
    )
    context = engine.get_context("vt-details-user")

    assert first.matched is True
    assert first.top_candidate is not None
    assert first.top_candidate.code == "VT004"
    assert second.fallback is True
    assert second.decision_source == "collected_details_handoff"
    assert second.text != first.text
    assert context.status == ConversationStatus.AGUARDANDO_ANALISTA
    assert context.pending_handoff_candidate_code is None
    assert context.history[-1]["question"] == (
        "Os meses são junho e julho; o crédito veio zerado."
    )


def test_openai_completes_handoff_for_any_official_candidate_with_context():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="COMPLETE_HANDOFF",
            resolved_query="",
            context_topic="Vale-Alimentação",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    first = engine.process(
        "generic-collection-user",
        "Meu Vale Alimentação veio com valor menor. O que devo fazer?",
    )
    second = engine.process(
        "generic-collection-user",
        "Já conferi o extrato. O mês é julho e eu esperava 600 reais.",
    )

    assert first.top_candidate is not None
    assert first.top_candidate.code not in engine.collect_then_handoff_codes
    assert second.fallback is True
    assert second.decision_source == "conversation_complete_handoff"
    assert engine.get_context("generic-collection-user").status == (
        ConversationStatus.AGUARDANDO_ANALISTA
    )


def test_openai_understanding_receives_official_turn_for_cross_message_intent(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "COMPLETE_HANDOFF",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": "",
        "context_topic": "Vale-Alimentação",
        "health_transition_relation": "UNRELATED",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "O mês é julho e o valor esperado era 600 reais",
        [{
            "question": "Meu VA veio errado",
            "delivered_answer": "Informe o mês e o valor esperado.",
            "official_answer": "Informe o mês e o valor esperado.",
            "candidate_code": "VA002",
            "category": "vale_alimentacao",
            "intent_id": "saldo_divergente",
        }],
    )

    sent_payload = json.loads(client.calls[0]["messages"][1]["content"])
    assert result.action == "COMPLETE_HANDOFF"
    assert sent_payload["recent_conversation"][0]["candidate_code"] == "VA002"
    assert "mês e o valor" in (
        sent_payload["recent_conversation"][0]["official_answer"]
    )


def test_openai_cannot_complete_handoff_without_recent_official_turn():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="COMPLETE_HANDOFF",
            resolved_query="",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "no-official-context",
        "O mês é julho e o valor esperado era 600 reais.",
    )

    assert response.decision_source != "conversation_complete_handoff"


def test_openai_planner_receives_recent_dialogue_and_returns_structured_queries(
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "SEARCH_RAG",
        "resolved_query": "Meu Vale-Alimentação não foi creditado.",
        "search_queries": ["Meu Vale-Alimentação não foi creditado."],
        "multi_intent": False,
        "clarification_question": "",
        "context_topic": "Vale-Alimentação",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "O meu não caiu",
        [{
            "question": "1",
            "delivered_answer": "Você escolheu Vale-Alimentação.",
            "category": "conversation",
            "intent_id": "aguardando_esclarecimento",
        }],
    )

    assert result.action == "SEARCH_RAG"
    assert result.search_queries == ("Meu Vale-Alimentação não foi creditado.",)
    sent_payload = json.loads(client.calls[0]["messages"][1]["content"])
    assert sent_payload["user_message"] == "O meu não caiu"
    assert "Vale-Alimentação" in sent_payload["recent_conversation"][0]["assistant"]


def test_numbered_menu_selection_is_resolved_even_if_model_is_generic(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "ASK_CLARIFICATION",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": "Qual benefício você escolheu?",
        "context_topic": "",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "1",
        [{
            "question": "Oi",
            "delivered_answer": (
                "1. Vale-Alimentação\n"
                "2. Vale-Transporte\n"
                "3. Plano de Saúde"
            ),
        }],
    )

    assert result.action == "ASK_CLARIFICATION"
    assert result.search_queries == ()
    assert "Vale-Alimentação" in result.clarification_question


def test_model_cannot_invent_provider_in_clarification(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "ASK_CLARIFICATION",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": (
            "Qual é a sua dúvida específica sobre o plano odontológico Hapivida?"
        ),
        "context_topic": "Plano Odontológico",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "Gostaria de tirar uma dúvida sobre plano odonto",
    )

    assert result.action == "ASK_CLARIFICATION"
    assert result.clarification_question == (
        "Qual é a sua dúvida específica sobre Plano Odontológico?"
    )
    assert "Hapivida" not in result.clarification_question


def test_engine_uses_grounded_topic_template_instead_of_model_wording():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="",
            clarification_question=(
                "Qual é a sua dúvida específica sobre o plano odontológico "
                "Hapivida?"
            ),
            context_topic="Plano Odontológico",
            participated=True,
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "provider-grounding",
        "Gostaria de tirar uma dúvida sobre plano odonto",
    )

    assert response.text == (
        "Qual é a sua dúvida específica sobre Plano Odontológico?"
    )
    assert "Hapivida" not in response.text
    assert engine.get_context("provider-grounding").pending_topic == (
        "Plano Odontológico"
    )


def test_menu_selection_asks_natural_clarification_without_handoff():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="",
            clarification_question=(
                "Você escolheu Vale-Alimentação. Qual é a sua dúvida sobre esse benefício?"
            ),
            context_topic="Vale-Alimentação",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)
    engine.process("menu-user", "Oi")

    response = engine.process("menu-user", "1")

    assert response.matched is True
    assert response.fallback is False
    assert response.intent_id == "aguardando_esclarecimento"
    assert "Vale-Alimentação" in response.text
    assert "Vale-Alimentação" in understanding.calls[0]["history"][-1]["delivered_answer"]
    assert engine.get_context("menu-user").pending_topic == "Vale-Alimentação"

    # Mesmo que o modelo peça esclarecimento novamente, uma descrição
    # substantiva deve seguir ao RAG usando o tópico selecionado.
    answer = engine.process("menu-user", "O meu saldo não caiu")

    assert answer.matched is True
    assert answer.fallback is False
    assert answer.category == "vale_alimentacao"
    assert answer.top_candidate is not None
    assert engine.get_context("menu-user").pending_topic is None


def test_reference_is_rewritten_before_rag():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SEARCH_RAG",
            resolved_query="Quando cai o Vale Alimentação?",
            search_queries=("Quando cai o Vale Alimentação?",),
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process("reference-user", "E esse, quando cai?")

    assert response.matched is True
    assert response.top_candidate is not None
    assert response.category == "vale_alimentacao"
    assert response.openai_used is True


def test_plain_success_message_finishes_without_rag():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SOCIAL_SUCCESS",
            resolved_query="",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process("success-user", "Agora deu certo, muito obrigada!")

    assert response.matched is True
    assert response.fallback is False
    assert response.top_candidate is None
    assert response.intent_id == "conclusao_satisfacao"


def test_internal_operational_updates_are_silenced_before_rag_and_health_policy():
    engine = BenefitsEngine(
        conversation_understanding=ConversationUnderstandingLayer()
    )
    updates = [
        (
            "Eu pedi a Evinha a relação das pessoas de férias e afastadas. "
            "Assim que ela enviar compartilho. Estou indo para BR agora para "
            "acompanhar Victor no plantão e comunicar sobre a mudança do plano. "
            "Retornarei por volta das 15h."
        ),
        (
            "Sobre os contratos Hapvida e Amil, Dani encaminhou para a "
            "validação da Silvia, devido a algumas particularidades para "
            "ciência dela."
        ),
    ]

    for index, update in enumerate(updates):
        response = engine.process(f"internal-update-{index}", update)
        assert response.suppress_response is True
        assert response.text == ""
        assert response.intent_id == "atualizacao_informativa"
        assert response.fallback is False


def test_openai_no_response_action_silences_generic_informational_message():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="NO_RESPONSE",
            resolved_query="",
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "informational-model",
        "A documentação já seguiu para o setor responsável.",
    )

    assert response.suppress_response is True
    assert response.text == ""
    assert response.openai_used is True
    assert response.top_candidate is None


def test_openai_schema_accepts_no_response_action(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "NO_RESPONSE",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": "",
        "context_topic": "",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "Os contratos já foram encaminhados para validação.",
    )

    assert result.action == "NO_RESPONSE"
    assert result.participated is True
    assert result.search_queries == ()


def test_model_cannot_infer_success_from_internal_update(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = FakeOpenAIClient({
        "action": "SOCIAL_SUCCESS",
        "resolved_query": "",
        "search_queries": [],
        "multi_intent": False,
        "clarification_question": "",
        "context_topic": "Plano de Saúde",
    })
    layer = ConversationUnderstandingLayer(client=client)

    result = layer.interpret_message(
        "Dani encaminhou para a validação da Silvia para ciência dela.",
    )

    assert result.action == "NO_RESPONSE"
    assert result.action != "SOCIAL_SUCCESS"


def test_multiple_questions_are_processed_independently():
    first = "Quando cai o Vale Alimentação?"
    second = "Quando é creditado o Vale Transporte?"
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="SEARCH_RAG",
            resolved_query=first,
            search_queries=(first, second),
            participated=True,
            reason="model_classified",
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process(
        "multi-user",
        "Quando cai meu VA e quando recebo o VT?",
    )

    assert response.matched is True
    assert response.fallback is False
    assert response.intent_id == "multiple_intents"
    assert "*Dúvida 1:*" in response.text
    assert "*Dúvida 2:*" in response.text


def test_exact_official_question_keeps_fast_path_without_understanding_call():
    understanding = FakeUnderstanding(
        UnderstandingResult(
            action="HUMAN_HANDOFF",
            resolved_query="",
            participated=True,
        )
    )
    engine = BenefitsEngine(conversation_understanding=understanding)

    response = engine.process("exact-understanding-user", "Quando cai o Vale Alimentação?")

    assert response.matched is True
    assert response.decision_source == "exact"
    assert understanding.calls == []


def test_odontological_dialogue_never_enters_repeated_clarification_loop(tmp_path):
    understanding = SequenceUnderstanding([
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="",
            clarification_question=(
                "Qual é a sua dúvida específica sobre o plano odontológico?"
            ),
            context_topic="Plano Odontológico",
            participated=True,
            reason="model_classified",
        ),
        # Simula o excesso de cautela observado na API. O motor deve ignorar
        # esta segunda tentativa de esclarecer e consultar a base.
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="Inclusão de filha no Plano Odontológico",
            clarification_question=(
                "Você poderia especificar qual plano está usando?"
            ),
            context_topic="Plano Odontológico",
            participated=True,
            reason="model_classified",
        ),
    ])
    reranker = SelectingReranker("PO002")
    engine = BenefitsEngine(
        conversation_understanding=understanding,
        openai_selector=reranker,
        decision_cache=DecisionCache(
            tmp_path / "odontological-dialogue-cache.sqlite3",
            ttl_minutes=5,
        ),
    )

    first = engine.process(
        "odonto-loop",
        "Gostaria de tirar uma dúvida sobre o plano odonto",
    )
    second = engine.process(
        "odonto-loop",
        "Como faço pra incluir minha filha nele",
    )

    assert first.intent_id == "aguardando_esclarecimento"
    assert first.fallback is False
    assert second.intent_id != "aguardando_esclarecimento"
    assert second.category == "plano_odontologico"
    assert second.top_candidate is not None
    assert second.fallback is False
    assert second.top_candidate.code == "PO002"
    assert len(reranker.calls) == 1
    assert engine.get_context("odonto-loop").clarification_turns == 0


def test_failed_rag_after_one_clarification_handoffs_instead_of_asking_again():
    understanding = SequenceUnderstanding([
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="",
            clarification_question="Qual é a sua dúvida sobre o plano odontológico?",
            context_topic="Plano Odontológico",
            participated=True,
        ),
        UnderstandingResult(
            action="ASK_CLARIFICATION",
            resolved_query="",
            clarification_question="Qual é a operadora do seu plano?",
            context_topic="Plano Odontológico",
            participated=True,
        ),
    ])
    engine = BenefitsEngine(conversation_understanding=understanding)

    engine.process("odonto-handoff", "Tenho uma dúvida sobre o plano odonto")
    second = engine.process("odonto-handoff", "É sobre uma situação específica")
    third = engine.process("odonto-handoff", "Hapivida")

    assert second.fallback is True
    assert second.intent_id != "aguardando_esclarecimento"
    assert third.fallback is True
    assert "aguarde" in third.text.lower() or "em análise" in third.text.lower()
    assert len(understanding.calls) == 2
