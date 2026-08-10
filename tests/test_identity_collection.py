from python.ai.conversation_understanding import (
    ConversationUnderstandingLayer,
    IdentityResult,
    UnderstandingResult,
)
from python.models.conversation_state import ConversationStatus
from python.models.conversation_state import ConversationContext
from python.responder import BenefitsEngine
from python.services.conversation_store import ConversationStore


class IdentityAwareUnderstanding:
    def __init__(self, identities, action="SEARCH_RAG"):
        self.identities = list(identities)
        self.action = action

    def extract_identity(self, _message):
        return self.identities.pop(0)

    def interpret_message(self, message, history=None, *, has_image=False):
        return UnderstandingResult(
            action=self.action,
            resolved_query=message,
            search_queries=(message,),
            participated=True,
            reason="model_classified",
        )


def enabled_engine(understanding=None):
    engine = BenefitsEngine(conversation_understanding=understanding)
    engine.identity_collection_enabled = True
    return engine


def test_question_waits_for_full_name_and_unit_then_resumes_original_rag():
    understanding = IdentityAwareUnderstanding([
        IdentityResult(
            full_name="Esthefane Alves",
            unit="São Paulo",
            participated=True,
            reason="model_extracted",
        )
    ])
    engine = enabled_engine(understanding)
    question = "Meu Vale Alimentação não caiu ou veio com valor errado / menor, o que faço?"

    identification = engine.process("identified-user", question)
    answer = engine.process(
        "identified-user",
        "Meu nome é Esthefane Alves e minha unidade é São Paulo.",
    )
    context = engine.get_context("identified-user")

    assert identification.intent_id == "coleta_identificacao"
    assert identification.text.startswith(
        "Olá! Sou o Agente de Benefícios"
    )
    assert "Nome completo" in identification.text
    assert "Unidade" in identification.text
    assert answer.matched is True
    assert answer.top_candidate is not None
    assert context.identity_full_name == "Esthefane Alves"
    assert context.identity_unit == "São Paulo"
    assert context.awaiting_identity is False
    assert context.pending_identity_question is None


def test_missing_identity_field_is_requested_without_losing_question():
    understanding = IdentityAwareUnderstanding([
        IdentityResult(full_name="Maria da Silva", participated=True),
        IdentityResult(unit="Campina Grande", participated=True),
    ])
    engine = enabled_engine(understanding)
    question = "Meu VT não caiu"

    engine.process("partial-identity", question)
    missing_unit = engine.process("partial-identity", "Maria da Silva")
    answer = engine.process("partial-identity", "Unidade Campina Grande")
    context = engine.get_context("partial-identity")

    assert "unidade" in missing_unit.text.lower()
    assert context.identity_full_name == "Maria da Silva"
    assert context.identity_unit == "Campina Grande"
    assert context.pending_identity_question is None
    assert answer.intent_id != "coleta_identificacao"


def test_identity_plus_generic_followup_reaches_human_without_repeating():
    understanding = IdentityAwareUnderstanding(
        [IdentityResult(full_name="João da Silva", unit="Recife")],
        action="COMPLETE_HANDOFF",
    )
    engine = enabled_engine(understanding)
    question = "Meu Vale Alimentação não caiu ou veio com valor errado / menor, o que faço?"

    engine.process("identified-handoff", question)
    engine.process("identified-handoff", "João da Silva, unidade Recife")
    handoff = engine.process(
        "identified-handoff",
        "Já conferi. Foi em julho e deveria vir 600 reais.",
    )

    assert handoff.fallback is True
    assert handoff.decision_source == "conversation_complete_handoff"
    assert engine.get_context("identified-handoff").status == (
        ConversationStatus.AGUARDANDO_ANALISTA
    )


def test_local_identity_fallback_accepts_the_requested_labeled_format():
    result = ConversationUnderstandingLayer._local_identity_fallback(
        "Nome completo: Ana Beatriz Souza\nUnidade: Maracanaú"
    )

    assert result.full_name == "Ana Beatriz Souza"
    assert result.unit == "Maracanaú"


def test_greeting_addressed_to_analyst_name_waits_silently_for_human():
    engine = enabled_engine()

    response = engine.process(
        "addressed-greeting",
        "Priscylla, bom dia! Tudo bem?",
    )
    context = engine.get_context("addressed-greeting")

    assert response.suppress_response is True
    assert response.fallback is True
    assert response.intent_id == "mensagem_direcionada_analista"
    assert context.status == ConversationStatus.AGUARDANDO_ANALISTA
    assert context.awaiting_identity is False
    assert context.pending_identity_question is None


def test_confirmation_addressed_to_analyst_is_silent_and_restores_handoff():
    understanding = IdentityAwareUnderstanding([], action="WAIT_ANALYST")
    engine = enabled_engine(understanding)

    response = engine.process(
        "reply-to-priscila",
        "Bom dia Priscila\nFoi sim",
    )
    context = engine.get_context("reply-to-priscila")

    assert response.suppress_response is True
    assert response.human_handoff is True
    assert response.fallback is True
    assert response.intent_id == "mensagem_direcionada_analista"
    assert context.status == ConversationStatus.AGUARDANDO_ANALISTA
    assert context.awaiting_identity is False


def test_analyst_name_inside_real_question_does_not_force_silence_when_model_rejects():
    understanding = IdentityAwareUnderstanding([], action="SEARCH_RAG")
    engine = enabled_engine(understanding)

    response = engine.process(
        "analyst-mentioned-in-question",
        "Priscila comentou do VT, mas meu cartão continua sem crédito. O que faço?",
    )

    assert response.suppress_response is False
    assert response.intent_id == "coleta_identificacao"


def test_identity_and_pending_question_survive_python_process_restart(tmp_path):
    store = ConversationStore(directory=tmp_path)
    context = ConversationContext(
        user_id="persistent-identity",
        identity_full_name="Ana Beatriz Souza",
        identity_unit="Maracanaú",
        awaiting_identity=True,
        pending_identity_question="Meu VA não caiu",
    )

    store.save(context)
    loaded = store.load("persistent-identity")

    assert loaded is not None
    assert loaded.identity_full_name == "Ana Beatriz Souza"
    assert loaded.identity_unit == "Maracanaú"
    assert loaded.awaiting_identity is True
    assert loaded.pending_identity_question == "Meu VA não caiu"
