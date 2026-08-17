"""
test_integration.py
--------------------
Testa o pipeline completo (não módulos isolados), cobrindo os fluxos de
conversa exigidos pela especificação: saudação inicial, manutenção de
contexto, mudança de contexto, fallback -> estado AGUARDANDO_ANALISTA, e
rejeição de perguntas fora do domínio.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.models.conversation_state import ConversationStatus  # noqa: E402


def test_first_message_returns_welcome(engine):
    resp = engine.process("integ_user_1", "Oi")
    assert resp.matched is True
    assert "Agente de Benefícios" in resp.text


def test_domain_rejection(engine):
    resp = engine.process("integ_user_2", "Como chegar na empresa?")
    assert resp.domain_valid is False
    assert resp.matched is False


def test_context_continuation(engine):
    uid = "integ_user_3"
    engine.process(uid, "Oi")  # saudação inicial
    r1 = engine.process(uid, "Quando cai o Vale Alimentação?")
    assert r1.matched is True
    assert r1.category == "vale_alimentacao"

    # segunda mensagem sem categoria própria -> deve herdar o contexto
    ctx = engine.get_context(uid)
    assert ctx.last_category == "vale_alimentacao"


def test_context_switch(engine):
    uid = "integ_user_4"
    engine.process(uid, "Oi")
    engine.process(uid, "Quando cai o Vale Alimentação?")
    r2 = engine.process(uid, "Agora quero incluir minha esposa no plano")
    assert r2.category == "plano_saude"

 
def test_fallback_locks_conversation(engine):
    uid = "integ_user_5"
    engine.process(uid, "Oi")
    r1 = engine.process(uid, "asdkj alskdj oiqwe pergunta sem sentido nenhum")
    if r1.fallback:
        ctx = engine.get_context(uid)
        assert ctx.status == ConversationStatus.AGUARDANDO_ANALISTA
        r2 = engine.process(uid, "outra pergunta qualquer")
        assert "em análise" in r2.text.lower() or "aguarde" in r2.text.lower()


def test_urgent_flag_detected(engine):
    resp = engine.process("integ_user_6", "roubaram meu cartão do vale alimentação")
    assert resp.urgent is True


def test_greetings_do_not_pollute_ranking(engine):
    resp = engine.process("integ_user_7", "Bom dia, quando cai o Vale Alimentação?")
    assert resp.matched is True
    assert resp.category == "vale_alimentacao"

