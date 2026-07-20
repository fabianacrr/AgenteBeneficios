"""
context_engine.py
------------------
Mantém o contexto da conversa (última categoria/intenção) e decide, a partir
de marcadores linguísticos configuráveis (knowledge/question_patterns.json),
se a pergunta atual é uma CONTINUAÇÃO do assunto anterior ou uma MUDANÇA de
contexto. Isso resolve casos como:

  "Quando cai meu vale?" -> "E se cair sábado?" (continuação)
  "Quando cai meu vale?" -> "Agora quero incluir minha esposa." (mudança)
"""
from __future__ import annotations

from dataclasses import dataclass

from python.utils.text_utils import basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config
from python.models.conversation_state import ConversationContext


@dataclass
class ContextDecision:
    is_continuation: bool
    is_explicit_switch: bool
    reinforced_category: str | None
    reinforced_intent_id: str | None


class ContextEngine:
    def __init__(self):
        cfg = get_config()
        data = read_json(cfg.knowledge_file("question_patterns.json"), {})
        self.switch_markers = [basic_clean(m) for m in data.get("context_switch_markers", [])]
        self.continuation_markers = [basic_clean(m) for m in data.get("context_continuation_markers", [])]

    def evaluate(self, normalized_text: str, ctx: ConversationContext, has_own_category: bool) -> ContextDecision:
        padded = f" {normalized_text} "

        explicit_switch = any(f" {m} " in padded or normalized_text.startswith(m) for m in self.switch_markers)
        explicit_continuation = any(f" {m} " in padded or normalized_text.startswith(m) for m in self.continuation_markers)

        # Regra: se a pergunta atual já carrega sua própria categoria clara,
        # e não é um marcador de continuação, tratamos como possível mudança.
        # Se não tem categoria própria (ex: "e se cair sábado?"), herda contexto anterior.
        has_prior_context = ctx.last_category is not None

        if explicit_switch:
            is_continuation = False
        elif explicit_continuation or not has_own_category:
            is_continuation = has_prior_context and ctx.status.value != "FINALIZADO"
        else:
            is_continuation = False

        return ContextDecision(
            is_continuation=is_continuation,
            is_explicit_switch=explicit_switch,
            reinforced_category=ctx.last_category if is_continuation else None,
            reinforced_intent_id=ctx.last_intent_id if is_continuation else None,
        )
