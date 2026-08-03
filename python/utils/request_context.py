"""Contexto técnico da requisição, propagado sem alterar APIs internas."""
from __future__ import annotations

from contextvars import ContextVar


correlation_id_var: ContextVar[str | None] = ContextVar(
    "agente_beneficios_correlation_id",
    default=None,
)


def current_correlation_id() -> str | None:
    return correlation_id_var.get()

