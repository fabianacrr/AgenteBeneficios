from python.responder import BenefitsEngine
from python.ai.conversation_understanding import UnderstandingResult
from python.models.conversation_state import ConversationStatus
from python.utils.config_loader import get_config


class UnexpectedUnderstanding:
    def interpret_message(self, *args, **kwargs):
        raise AssertionError("A compreensão OpenAI não deve preceder a política temporária")

    def interpret(self, *args, **kwargs):
        raise AssertionError("A compreensão de mídia não deve preceder a política temporária")


class SemanticTransitionUnderstanding:
    def __init__(self, relation):
        self.relations = (
            list(relation)
            if isinstance(relation, (list, tuple))
            else [relation]
        )
        self.calls = []

    def interpret_message(self, message, history=None, *, has_image=False):
        self.calls.append({"message": message, "history": history})
        relation = (
            self.relations.pop(0)
            if len(self.relations) > 1
            else self.relations[0]
        )
        return UnderstandingResult(
            action="SEARCH_RAG",
            resolved_query=message,
            search_queries=(message,),
            participated=True,
            reason="model_classified",
            health_transition_relation=relation,
        )


def test_health_contact_request_returns_transition_once_with_semantic_policy():
    engine = BenefitsEngine(
        conversation_understanding=SemanticTransitionUnderstanding("APPLIES")
    )
    question = (
        "Rômulo, Nicolly, por favor, me informem o número de contato para "
        "tirar dúvidas sobre o plano de saúde para eu repassar aos colaboradores."
    )

    response = engine.process("health-contact", question)

    assert response.matched is True
    assert response.fallback is False
    assert response.category == "plano_saude"
    assert response.intent_id == "transicao_plano_saude"
    assert response.decision_source == "temporary_health_transition_semantic"
    assert response.decision_status == "POLICY_APPLIED"
    assert response.confidence < 1
    assert response.openai_used is True
    assert response.text == get_config().get("temporary_health_transition.message")
    assert "*Dúvida 1:*" not in response.text
    assert response.text.count("planodesaude@magnumtires.com.br") == 1
    assert response.text.count("+55 (81) 979048293") == 1


def test_health_followup_keeps_transition_policy_without_clarification():
    engine = BenefitsEngine(
        conversation_understanding=SemanticTransitionUnderstanding(
            ("APPLIES", "APPLIES")
        )
    )

    first = engine.process(
        "health-followup",
        "Quero tirar uma dúvida sobre o plano de saúde",
    )
    followup = engine.process("health-followup", "Como faço para trocar?")

    assert first.decision_source == "temporary_health_transition_semantic"
    assert followup.decision_source == "temporary_health_transition_semantic"
    assert followup.text == first.text
    assert "Qual é a sua dúvida" not in followup.text


def test_explicit_new_benefit_is_not_trapped_in_health_context():
    engine = BenefitsEngine()
    engine.process("health-switch", "Tenho uma dúvida sobre o plano de saúde")

    response = engine.process(
        "health-switch",
        "Quando cai o Vale Alimentação?",
    )

    assert response.matched is True
    assert response.category == "vale_alimentacao"
    assert response.top_candidate is not None
    assert response.decision_source == "exact"


def test_thanks_after_health_answer_is_social_not_repeated_transition():
    engine = BenefitsEngine()
    engine.process("health-thanks", "Dúvida sobre o convênio saúde")

    response = engine.process("health-thanks", "Muito obrigada")

    assert response.matched is True
    assert response.intent_id == "conclusao_satisfacao"
    assert response.decision_source == "conversation_understanding"


def test_explicit_denial_overrides_temporary_health_transition():
    understanding = SemanticTransitionUnderstanding(("UNCLEAR", "EXCLUDED"))
    engine = BenefitsEngine(conversation_understanding=understanding)
    first = engine.process(
        "health-denial",
        "Errei a mensagem, é sobre o plano de saúde",
    )

    denial = engine.process(
        "health-denial",
        "Não é sobre mudança de plano\nMinha unidade não é afetada",
    )

    assert first.decision_source == "temporary_health_transition"
    assert denial.decision_source != "temporary_health_transition"
    assert denial.text != first.text
    assert engine.get_context("health-denial").health_transition_excluded_at is not None
    assert understanding.calls


def test_transition_denial_blocks_context_contamination_for_followup():
    engine = BenefitsEngine(
        conversation_understanding=SemanticTransitionUnderstanding(
            ("APPLIES", "EXCLUDED", "EXCLUDED")
        )
    )
    engine.process("health-denial-followup", "Dúvida sobre o plano de saúde")
    engine.process(
        "health-denial-followup",
        "Não é sobre mudança de plano",
    )

    followup = engine.process(
        "health-denial-followup",
        "Minha unidade não é afetada",
    )

    assert followup.decision_source != "temporary_health_transition"


def test_explicit_change_request_reenables_transition_after_denial():
    engine = BenefitsEngine(
        conversation_understanding=SemanticTransitionUnderstanding(
            ("APPLIES", "EXCLUDED", "APPLIES")
        )
    )
    engine.process("health-denial-return", "Dúvida sobre o plano de saúde")
    engine.process(
        "health-denial-return",
        "Não é sobre mudança de plano",
    )
    # Em produção, um fallback pausa o Node até o analista concluir. Simulamos
    # aqui a liberação operacional para validar somente o TTL semântico.
    engine.get_context("health-denial-return").status = ConversationStatus.NORMAL

    response = engine.process(
        "health-denial-return",
        "Agora sim: é sobre a mudança de plano",
    )

    assert response.decision_source == "temporary_health_transition_semantic"
    assert engine.get_context("health-denial-return").health_transition_excluded_at is None


def test_semantic_denial_generalizes_beyond_configured_phrases():
    variations = (
        "Isso não me afeta",
        "Não foi a minha unidade",
        "Eu fiquei de fora dessa",
        "Sou de outra unidade, isso não tem nada a ver comigo",
    )
    for index, variation in enumerate(variations):
        understanding = SemanticTransitionUnderstanding(("APPLIES", "EXCLUDED"))
        engine = BenefitsEngine(conversation_understanding=understanding)
        user_id = f"health-semantic-denial-{index}"
        first = engine.process(user_id, "Dúvida sobre o plano de saúde")
        response = engine.process(user_id, variation)

        assert first.decision_source == "temporary_health_transition_semantic"
        assert response.decision_source not in {
            "temporary_health_transition",
            "temporary_health_transition_semantic",
        }
        assert understanding.calls[-1]["message"] == variation


def test_semantic_policy_does_not_claim_exact_match_or_full_confidence():
    understanding = SemanticTransitionUnderstanding("APPLIES")
    engine = BenefitsEngine(conversation_understanding=understanding)
    engine.process("health-semantic-apply", "Dúvida sobre o plano de saúde")

    response = engine.process(
        "health-semantic-apply",
        "Não sei se isso é sobre a mudança, mas preciso do contato",
    )

    assert response.decision_source == "temporary_health_transition_semantic"
    assert response.decision_status == "POLICY_APPLIED"
    assert 0 < response.confidence < 1
    assert response.openai_used is True
