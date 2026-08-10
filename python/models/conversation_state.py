from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class ConversationStatus(str, Enum):
    NORMAL = "NORMAL"
    BOT_RESPONDENDO = "BOT_RESPONDENDO"
    AGUARDANDO_ANALISTA = "AGUARDANDO_ANALISTA"
    EM_ATENDIMENTO = "EM_ATENDIMENTO"
    FINALIZADO = "FINALIZADO"


@dataclass
class ConversationContext:
    user_id: str
    status: ConversationStatus = ConversationStatus.NORMAL
    last_category: str | None = None
    last_intent_id: str | None = None
    last_candidate_code: str | None = None
    last_user_question: str | None = None
    pending_topic: str | None = None
    pending_question: str | None = None
    pending_handoff_candidate_code: str | None = None
    pending_handoff_at: datetime | None = None
    identity_full_name: str | None = None
    identity_unit: str | None = None
    awaiting_identity: bool = False
    pending_identity_question: str | None = None
    clarification_turns: int = 0
    last_user_activity_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_resolved_at: datetime | None = None
    health_transition_excluded_at: datetime | None = None
    history: list[dict] = field(default_factory=list)
    greeted: bool = False

    @property
    def last_interaction(self) -> datetime:
        """Alias temporário para consumidores do formato anterior."""
        return self.last_user_activity_at

    @last_interaction.setter
    def last_interaction(self, value: datetime) -> None:
        self.last_user_activity_at = value
