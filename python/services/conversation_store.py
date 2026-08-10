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

from datetime import datetime, timedelta, timezone
from pathlib import Path

from python.models.conversation_state import ConversationContext, ConversationStatus
from python.utils.config_loader import get_config
from python.utils.file_utils import read_json, write_json


class ConversationStore:
    def __init__(self, directory: Path | None = None):
        cfg = get_config()
        self.dir = directory or (cfg.project_root / "data" / "conversations")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.history_max_turns = int(cfg.get("conversation.history_max_turns", 5))
        self.collect_then_handoff_codes = {
            str(code).strip()
            for code in cfg.get(
                "human_handoff.collect_then_handoff_candidate_codes",
                [],
            )
        }

    def _path(self, user_id: str):
        safe_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in user_id)
        return self.dir / f"{safe_id}.json"

    def load(self, user_id: str) -> ConversationContext | None:
        data = read_json(self._path(user_id), None)
        if not data:
            return None
        activity_raw = data.get("last_user_activity_at") or data.get("last_interaction")
        activity_at = (
            datetime.fromisoformat(activity_raw)
            if activity_raw
            else datetime.now(timezone.utc)
        )
        resolved_raw = data.get("last_resolved_at")
        pending_handoff_raw = data.get("pending_handoff_at")
        transition_excluded_raw = data.get("health_transition_excluded_at")
        pending_handoff_code = data.get("pending_handoff_candidate_code")
        if not pending_handoff_code and data.get("status", "NORMAL") == "NORMAL":
            last_history_code = next(
                (
                    str(turn.get("candidate_code") or "")
                    for turn in reversed(data.get("history", []))
                    if isinstance(turn, dict) and turn.get("candidate_code")
                ),
                "",
            )
            if last_history_code in self.collect_then_handoff_codes:
                pending_handoff_code = last_history_code
                pending_handoff_raw = resolved_raw
        return ConversationContext(
            user_id=data.get("user_id", user_id),
            status=ConversationStatus(data.get("status", "NORMAL")),
            last_category=data.get("last_category"),
            last_intent_id=data.get("last_intent_id"),
            last_candidate_code=data.get("last_candidate_code"),
            last_user_question=data.get("last_user_question"),
            pending_topic=data.get("pending_topic"),
            pending_question=data.get("pending_question"),
            pending_handoff_candidate_code=pending_handoff_code,
            pending_handoff_at=(
                datetime.fromisoformat(pending_handoff_raw)
                if pending_handoff_raw
                else None
            ),
            identity_full_name=data.get("identity_full_name"),
            identity_unit=data.get("identity_unit"),
            awaiting_identity=bool(data.get("awaiting_identity", False)),
            pending_identity_question=data.get("pending_identity_question"),
            clarification_turns=int(data.get("clarification_turns", 0)),
            last_user_activity_at=activity_at,
            last_resolved_at=datetime.fromisoformat(resolved_raw) if resolved_raw else None,
            health_transition_excluded_at=(
                datetime.fromisoformat(transition_excluded_raw)
                if transition_excluded_raw
                else None
            ),
            history=data.get("history", []),
            greeted=data.get("greeted", False),
        )

    def save(self, ctx: ConversationContext) -> None:
        write_json(self._path(ctx.user_id), {
            "schema_version": 2,
            "user_id": ctx.user_id,
            "status": ctx.status.value,
            "last_category": ctx.last_category,
            "last_intent_id": ctx.last_intent_id,
            "last_candidate_code": ctx.last_candidate_code,
            "last_user_question": ctx.last_user_question,
            "pending_topic": ctx.pending_topic,
            "pending_question": ctx.pending_question,
            "pending_handoff_candidate_code": (
                ctx.pending_handoff_candidate_code
            ),
            "pending_handoff_at": (
                ctx.pending_handoff_at.isoformat()
                if ctx.pending_handoff_at
                else None
            ),
            "identity_full_name": ctx.identity_full_name,
            "identity_unit": ctx.identity_unit,
            "awaiting_identity": ctx.awaiting_identity,
            "pending_identity_question": ctx.pending_identity_question,
            "clarification_turns": ctx.clarification_turns,
            "last_user_activity_at": ctx.last_user_activity_at.isoformat(),
            "last_resolved_at": (
                ctx.last_resolved_at.isoformat() if ctx.last_resolved_at else None
            ),
            "health_transition_excluded_at": (
                ctx.health_transition_excluded_at.isoformat()
                if ctx.health_transition_excluded_at
                else None
            ),
            "history": ctx.history[-self.history_max_turns:],
            "greeted": ctx.greeted,
        })

    def reset(
        self,
        user_id: str,
        now: datetime | None = None,
    ) -> ConversationContext:
        """Substitui o contexto persistido por uma conversa limpa."""
        ctx = ConversationContext(
            user_id=user_id,
            last_user_activity_at=now or datetime.now(timezone.utc),
        )
        self.save(ctx)
        return ctx

    def cleanup_expired(
        self,
        retention_days: int,
        now: datetime | None = None,
    ) -> int:
        """Remove sessões persistidas cuja última atividade excedeu a retenção."""
        if retention_days <= 0:
            return 0
        reference = now or datetime.now(timezone.utc)
        cutoff = reference - timedelta(days=retention_days)
        removed = 0
        for path in self.dir.glob("*.json"):
            data = read_json(path, None)
            activity_raw = (
                data.get("last_user_activity_at") or data.get("last_interaction")
                if isinstance(data, dict)
                else None
            )
            try:
                activity_at = (
                    datetime.fromisoformat(activity_raw)
                    if activity_raw
                    else datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                )
                if activity_at.tzinfo is None:
                    activity_at = activity_at.replace(tzinfo=timezone.utc)
                if activity_at < cutoff:
                    path.unlink()
                    removed += 1
            except (OSError, TypeError, ValueError):
                continue
        return removed

    def maybe_cleanup_expired(
        self,
        retention_days: int,
        now: datetime | None = None,
        interval_hours: int = 24,
    ) -> int:
        """Executa a manutenção no máximo uma vez por intervalo."""
        reference = now or datetime.now(timezone.utc)
        marker = self.dir / ".last_retention_cleanup.json"
        marker_data = read_json(marker, {})
        last_raw = marker_data.get("completed_at") if isinstance(marker_data, dict) else None
        try:
            if last_raw:
                last_run = datetime.fromisoformat(last_raw)
                if last_run.tzinfo is None:
                    last_run = last_run.replace(tzinfo=timezone.utc)
                if reference - last_run < timedelta(hours=interval_hours):
                    return 0
        except (TypeError, ValueError):
            pass
        removed = self.cleanup_expired(retention_days, reference)
        write_json(marker, {"completed_at": reference.isoformat(), "removed": removed})
        return removed
