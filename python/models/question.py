from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class KnowledgeQuestion:
    """Representa um item da base de conhecimento (uma linha válida da planilha)."""
    code: str
    question: str
    answer: str
    category: str
    keywords: list[str] = field(default_factory=list)
    intent_id: str | None = None
    intent_inferred: bool = False
    row_number: int | None = None
