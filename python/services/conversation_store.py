"""
conversation_store.py
----------------------
O motor Python roda como um processo por mensagem quando chamado a partir do
Node.js (ver python/cli_respond.py). Para que o contexto da conversa
(categoria/intenção anterior, estado AGUARDANDO_ANALISTA etc.) sobreviva
entre chamadas, persistimos o ConversationContext em disco, um arquivo JSON
por usuário, em data/conversations/.
"""
from __future__ import annotations

from datetime import datetime, timezone

from python.models.conversation_state import ConversationContext, ConversationStatus
from python.utils.config_loader import get_config
from python.utils.file_utils import read_json, write_json


class ConversationStore:
    def __init__(self):
        cfg = get_config()
        self.dir = cfg.project_root / "data" / "conversations"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str):
        safe_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in user_id)
        return self.dir / f"{safe_id}.json"

    def load(self, user_id: str) -> ConversationContext | None:
        data = read_json(self._path(user_id), None)
        if not data:
            return None
        return ConversationContext(
            user_id=data["user_id"],
            status=ConversationStatus(data.get("status", "NORMAL")),
            last_category=data.get("last_category"),
            last_intent_id=data.get("last_intent_id"),
            last_interaction=datetime.fromisoformat(data["last_interaction"]),
            history=data.get("history", []),
            greeted=data.get("greeted", False),
        )

    def save(self, ctx: ConversationContext) -> None:
        write_json(self._path(ctx.user_id), {
            "user_id": ctx.user_id,
            "status": ctx.status.value,
            "last_category": ctx.last_category,
            "last_intent_id": ctx.last_intent_id,
            "last_interaction": ctx.last_interaction.isoformat(),
            "history": ctx.history[-20:],  # mantém só o histórico recente
            "greeted": ctx.greeted,
        })
