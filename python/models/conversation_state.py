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
    last_interaction: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    history: list[dict] = field(default_factory=list)
    greeted: bool = False
