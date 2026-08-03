from python.models.conversation_state import ConversationContext, ConversationStatus
from python.services.conversation_store import ConversationStore


def test_reset_conversation_clears_persisted_fallback(tmp_path):
    store = ConversationStore()
    store.dir = tmp_path
    context = ConversationContext(
        user_id="5511999999999@s.whatsapp.net",
        status=ConversationStatus.AGUARDANDO_ANALISTA,
        last_category="vale_alimentacao",
        last_intent_id="va_nao_recebido",
        history=[{"role": "user", "text": "teste"}],
        greeted=True,
    )
    store.save(context)

    reset_context = store.reset(context.user_id)
    persisted = store.load(context.user_id)

    assert reset_context.status == ConversationStatus.NORMAL
    assert persisted is not None
    assert persisted.status == ConversationStatus.NORMAL
    assert persisted.history == []
    assert persisted.last_category is None
    assert persisted.last_intent_id is None
