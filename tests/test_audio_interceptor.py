"""Testes do interceptor Python para tags de áudio/nota de voz."""
from __future__ import annotations

import pytest

from python.models.conversation_state import ConversationStatus


@pytest.mark.parametrize(
    "audio_tag",
    ["[audio]", "[VOICE]", "[mensagem_de_voz]", "[audio_message]", "[PtT]"],
)
def test_audio_tags_are_intercepted_before_rag(engine, audio_tag):
    response = engine.process(f"audio-user-{audio_tag}", audio_tag)

    assert response.matched is True
    assert response.confidence == 1.0
    assert response.category == "audio_intercept"
    assert response.intent_id == "orientacao_mensagem_texto"
    assert response.top_candidate is None
    assert "digite a sua dúvida em mensagem de texto" in response.text
    assert response.ranked_candidates == []


def test_audio_interceptor_detects_tag_inside_bridge_payload(engine):
    response = engine.process(
        "audio-payload-user",
        "Mensagem recebida pelo WhatsApp: [audio_message]",
    )

    assert response.category == "audio_intercept"


def test_waiting_for_human_has_priority_over_audio_interceptor(engine):
    user_id = "audio-waiting-user"
    engine.get_context(user_id).status = ConversationStatus.AGUARDANDO_ANALISTA

    response = engine.process(user_id, "[audio]")

    assert response.category is None
    assert response.fallback is True
    assert "já está em análise" in response.text
