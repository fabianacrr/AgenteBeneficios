from datetime import datetime, timedelta, timezone

from python.models.conversation_state import ConversationContext, ConversationStatus
from python.responder import BenefitsEngine
from python.services.conversation_store import ConversationStore


class ControlledClock:
    def __init__(self, current: datetime):
        self.current = current

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> None:
        self.current += timedelta(**kwargs)


def make_engine(tmp_path, clock):
    store = ConversationStore(directory=tmp_path)
    return BenefitsEngine(
        persist_conversations=True,
        conversation_store=store,
        clock=clock,
    )


def test_normal_context_resets_after_inactivity(tmp_path):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("inactive-user")
    context.last_category = "vale_alimentacao"
    context.last_candidate_code = "VA006"
    context.history.append({"question": "pergunta anterior"})

    clock.advance(minutes=31)
    reset = engine.get_context("inactive-user")

    assert reset.status == ConversationStatus.NORMAL
    assert reset.last_category is None
    assert reset.last_candidate_code is None
    assert reset.history == []


def test_context_resets_at_local_midnight_even_inside_inactivity_ttl(tmp_path):
    # 02:55 UTC = 23:55 em Recife; 03:05 UTC = 00:05 do dia seguinte.
    clock = ControlledClock(datetime(2026, 7, 23, 2, 55, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("midnight-user")
    context.last_category = "vale_transporte"

    clock.advance(minutes=10)
    reset = engine.get_context("midnight-user")

    assert reset.last_category is None
    assert reset.last_user_activity_at == clock.current


def test_human_handoff_does_not_expire_in_python(tmp_path):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("handoff-user")
    context.status = ConversationStatus.AGUARDANDO_ANALISTA
    context.last_category = "plano_saude"

    clock.advance(days=2)
    preserved = engine.get_context("handoff-user")

    assert preserved is context
    assert preserved.status == ConversationStatus.AGUARDANDO_ANALISTA
    assert preserved.last_category == "plano_saude"


def test_continuation_uses_two_global_searches_and_rrf(tmp_path, monkeypatch):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("followup-user")
    context.last_category = "vale_alimentacao"
    context.last_intent_id = "va_data_credito"
    context.last_candidate_code = "VA001"
    context.last_user_question = "Quando o vale cai?"
    context.last_resolved_at = clock.current
    context.history.append({
        "question": context.last_user_question,
        "official_answer": "O crédito ocorre no primeiro dia do mês.",
        "candidate_code": "VA001",
    })
    calls = []

    def fake_retrieve(query):
        calls.append(query)
        if query.startswith("Pergunta anterior:"):
            scores = {"VA001": 0.90, "VA002": 0.75}
            return scores, list(scores)
        scores = {"VA002": 0.62, "VT001": 0.50}
        return scores, list(scores)

    monkeypatch.setattr(engine.vector_service, "retrieve", fake_retrieve)
    scores, codes, decision = engine._semantic_retrieval(
        "e se cair no sabado",
        "e cair sabado",
        context,
    )

    assert decision.is_continuation is True
    assert len(calls) == 2
    assert codes[:2] == ["VA002", "VA001"]
    assert scores["VA001"] == 0.90
    assert "Categoria anterior: vale_alimentacao" in calls[1]


def test_followup_context_expires_before_full_session(tmp_path, monkeypatch):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("stale-followup")
    context.last_category = "vale_alimentacao"
    context.last_candidate_code = "VA001"
    context.last_resolved_at = clock.current
    clock.advance(minutes=16)
    calls = []

    def fake_scores(query):
        calls.append(query)
        return {"VT001": 0.60}

    monkeypatch.setattr(engine.vector_service, "semantic_scores", fake_scores)
    _, _, decision = engine._semantic_retrieval(
        "e se cair no sabado",
        "e cair sabado",
        context,
    )

    assert decision.is_continuation is False
    assert calls == ["e se cair no sabado"]
    assert engine.get_context("stale-followup") is context


def test_successful_answer_registers_complete_official_turn(tmp_path):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    item = next(
        item
        for item in engine.knowledge_service.all_items()
        if item.category == "vale_alimentacao"
    )

    response = engine.process("turn-user", item.question)
    context = engine.get_context("turn-user")
    turn = context.history[-1]

    assert response.matched is True
    assert turn["question"] == item.question
    assert turn["official_answer"] == item.answer
    assert turn["candidate_code"] == item.code
    assert context.last_resolved_at == clock.current


def test_explicit_reset_clears_memory_and_persistence(tmp_path):
    clock = ControlledClock(datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc))
    engine = make_engine(tmp_path, clock)
    context = engine.get_context("reset-user")
    context.status = ConversationStatus.AGUARDANDO_ANALISTA
    context.last_category = "plano_saude"
    engine._store.save(context)

    reset = engine.reset_context("reset-user")
    persisted = engine._store.load("reset-user")

    assert reset.status == ConversationStatus.NORMAL
    assert reset.last_category is None
    assert persisted is not None
    assert persisted.status == ConversationStatus.NORMAL


def test_persisted_retention_removes_only_expired_sessions(tmp_path):
    now = datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)
    store = ConversationStore(directory=tmp_path)
    old = ConversationContext(
        user_id="old",
        last_user_activity_at=now - timedelta(days=31),
    )
    current = ConversationContext(
        user_id="current",
        last_user_activity_at=now - timedelta(days=29),
    )
    store.save(old)
    store.save(current)

    removed = store.cleanup_expired(30, now)

    assert removed == 1
    assert store.load("old") is None
    assert store.load("current") is not None


def test_store_loads_legacy_last_interaction_format(tmp_path):
    from python.utils.file_utils import write_json

    store = ConversationStore(directory=tmp_path)
    legacy_at = datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
    write_json(store._path("legacy"), {
        "user_id": "legacy",
        "status": "NORMAL",
        "last_category": "vale_transporte",
        "last_interaction": legacy_at.isoformat(),
        "history": [{"role": "user", "text": "teste"}],
    })

    loaded = store.load("legacy")

    assert loaded is not None
    assert loaded.last_user_activity_at == legacy_at
    assert loaded.last_category == "vale_transporte"


def test_store_persists_pending_collect_then_handoff_state(tmp_path):
    now = datetime(2026, 8, 10, 11, 33, tzinfo=timezone.utc)
    store = ConversationStore(directory=tmp_path)
    context = ConversationContext(
        user_id="vt-pending",
        last_user_activity_at=now,
        pending_handoff_candidate_code="VT004",
        pending_handoff_at=now,
    )

    store.save(context)
    loaded = store.load("vt-pending")

    assert loaded is not None
    assert loaded.pending_handoff_candidate_code == "VT004"
    assert loaded.pending_handoff_at == now


def test_store_migrates_active_vt_collection_from_schema_v2_history(tmp_path):
    from python.utils.file_utils import write_json

    now = datetime(2026, 8, 10, 11, 36, tzinfo=timezone.utc)
    store = ConversationStore(directory=tmp_path)
    write_json(store._path("legacy-vt-collection"), {
        "schema_version": 2,
        "user_id": "legacy-vt-collection",
        "status": "NORMAL",
        "last_user_activity_at": now.isoformat(),
        "last_resolved_at": now.isoformat(),
        "history": [{"candidate_code": "VT004", "matched": True}],
    })

    loaded = store.load("legacy-vt-collection")

    assert loaded is not None
    assert loaded.pending_handoff_candidate_code == "VT004"
    assert loaded.pending_handoff_at == now
