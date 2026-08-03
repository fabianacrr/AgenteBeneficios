"""
responder.py
-------------
Orquestrador central do motor de busca. NÃO contém regras de negócio — apenas
compõe, na ordem correta, os módulos especializados de core/ e services/.
Isso é o que permite que cada camada evolua isoladamente (baixo acoplamento,
alta coesão) sem quebrar o restante do sistema.

Pipeline: normalização -> busca vetorial global -> Top 8 -> reranking restrito
OpenAI (quando necessário) -> resolução do código na base oficial -> redação
humanizada fundamentada -> resposta ou fallback -> aprendizado/logs. Categoria
e intenção nunca filtram a busca.
"""
from __future__ import annotations

import time
import hashlib
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from python.core.normalizer import Normalizer
from python.core.tokenizer import Tokenizer
from python.core.spell_corrector import SpellCorrector
from python.core.synonym_expander import SynonymExpander
from python.core.intent_extractor import IntentExtractor
from python.core.category_classifier import CategoryClassifier
from python.core.domain_classifier import DomainClassifier
from python.core.ranking_engine import RankingEngine
from python.core.confidence_engine import ConfidenceEngine
from python.core.fallback_engine import FallbackEngine
from python.core.context_engine import ContextDecision, ContextEngine

from python.services.knowledge_service import KnowledgeService
from python.services.vector_service import VectorService
from python.services.logging_service import LoggingService
from python.services.learning_service import LearningService
from python.services.decision_cache import DecisionCache
from python.services.semantic_cache import SemanticDecisionCache
from python.services.feature_flags import FeatureFlags
from python.ai.openai_selector import MATCH_REJEITADO, OpenAICandidateSelector
from python.ai.generative_layer import GenerativeLayer
from python.ai.conversation_understanding import ConversationUnderstandingLayer

from python.models.answer import EngineResponse, RankedCandidate
from python.models.conversation_state import ConversationContext, ConversationStatus
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config
from python.utils.file_utils import append_jsonl
from python.utils.request_context import correlation_id_var


class BenefitsEngine:
    """Motor de recuperação de conhecimento para dúvidas de benefícios."""

    def __init__(
        self,
        persist_conversations: bool = False,
        openai_selector: OpenAICandidateSelector | None = None,
        generative_layer: GenerativeLayer | None = None,
        conversation_understanding: ConversationUnderstandingLayer | None = None,
        decision_cache: DecisionCache | None = None,
        semantic_cache: SemanticDecisionCache | None = None,
        clock: Callable[[], datetime] | None = None,
        conversation_store=None,
    ):
        self.cfg = get_config()
        self.persist_conversations = persist_conversations
        self._clock = clock or (lambda: datetime.now(timezone.utc))

        self.normalizer = Normalizer()
        self.tokenizer = Tokenizer()
        self.spell_corrector = SpellCorrector()
        self.synonym_expander = SynonymExpander()
        self.intent_extractor = IntentExtractor(self.tokenizer, self.synonym_expander)
        self.category_classifier = CategoryClassifier(self.synonym_expander)
        self.domain_classifier = DomainClassifier()
        self.ranking_engine = RankingEngine()
        self.confidence_engine = ConfidenceEngine()
        self.fallback_engine = FallbackEngine()
        self.context_engine = ContextEngine()

        self.knowledge_service = KnowledgeService(self.synonym_expander)
        self.vector_service = VectorService()
        self.logging_service = LoggingService()
        self.learning_service = LearningService()
        self.openai_selector = openai_selector or OpenAICandidateSelector()
        self.generative_layer = generative_layer or GenerativeLayer()
        self.conversation_understanding = (
            conversation_understanding or ConversationUnderstandingLayer()
        )
        self.decision_cache = decision_cache or DecisionCache()
        self.semantic_cache = semantic_cache or SemanticDecisionCache()
        # Quem injeta um cache de decisão está assumindo explicitamente o
        # controle dessa política (testes e integrações customizadas). Evita
        # que o cache semântico global contamine ambientes isolados.
        if decision_cache is not None and semantic_cache is None:
            self.semantic_cache.enabled = False
        self.feature_flags = FeatureFlags()
        self.decision_mode = self.feature_flags.decision_mode
        self.shadow_log_path = self.cfg.path("paths.shadow_decisions_file")
        self.openai_high_confidence = float(
            self.cfg.get("openai.high_confidence_threshold", 0.9)
        )
        self.openai_ambiguity_margin = float(
            self.cfg.get("openai.ambiguity_margin", 0.15)
        )
        self.reranker_min_similarity = float(
            self.cfg.get("openai.reranker_min_similarity", 0.1)
        )
        self.min_vector_similarity = float(
            self.cfg.get("ranking.min_vector_similarity", 0.12)
        )

        critical = read_json(self.cfg.knowledge_file("critical_terms.json"), {})
        self.critical_weights: dict[str, float] = critical.get("high_weight_terms", {})
        self.urgent_terms = [t.lower() for t in critical.get("urgent_terms", [])]
        self.urgent_message = critical.get("urgent_flag_message", "")

        self._conversations: dict[str, ConversationContext] = {}
        self._store = conversation_store
        if self.persist_conversations and self._store is None:
            from python.services.conversation_store import ConversationStore
            self._store = ConversationStore()
        if self._store is not None:
            self._store.maybe_cleanup_expired(
                int(self.cfg.get("conversation.persisted_retention_days", 30)),
                self._now(),
            )

        timezone_name = self.cfg.get(
            "conversation.timezone",
            self.cfg.get("app.timezone", "America/Recife"),
        )
        self.conversation_timezone = ZoneInfo(str(timezone_name))
        self.followup_ttl_minutes = float(
            self.cfg.get("conversation.followup_context_ttl_minutes", 15)
        )
        self.reset_on_local_day_change = bool(
            self.cfg.get("conversation.reset_on_local_day_change", True)
        )
        self.history_max_turns = int(
            self.cfg.get("conversation.history_max_turns", 5)
        )
        self.rrf_k = int(self.cfg.get("conversation.rrf_k", 60))

    # ------------------------------------------------------------------ #
    # Conversation state
    # ------------------------------------------------------------------ #
    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    @staticmethod
    def _as_aware(value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    def _new_context(self, user_id: str, now: datetime | None = None) -> ConversationContext:
        return ConversationContext(
            user_id=user_id,
            last_user_activity_at=now or self._now(),
        )

    def get_context(self, user_id: str) -> ConversationContext:
        now = self._now()
        ctx = self._conversations.get(user_id)
        if ctx is None and self._store is not None:
            ctx = self._store.load(user_id)
            if ctx is not None:
                self._conversations[user_id] = ctx
        if ctx is None:
            ctx = self._new_context(user_id, now)
            self._conversations[user_id] = ctx
        else:
            activity_at = self._as_aware(ctx.last_user_activity_at)
            elapsed = (now - activity_at).total_seconds() / 60
            reset_minutes = float(
                self.cfg.get("conversation.inactivity_reset_minutes", 30)
            )
            operational_handoff = ctx.status in {
                ConversationStatus.AGUARDANDO_ANALISTA,
                ConversationStatus.EM_ATENDIMENTO,
            }
            local_day_changed = (
                self.reset_on_local_day_change
                and activity_at.astimezone(self.conversation_timezone).date()
                != now.astimezone(self.conversation_timezone).date()
            )
            if not operational_handoff and (
                elapsed >= reset_minutes or local_day_changed
            ):
                ctx = self._new_context(user_id, now)
                self._conversations[user_id] = ctx
                if self._store is not None:
                    self._store.save(ctx)
        return ctx

    def reset_context(self, user_id: str) -> ConversationContext:
        """Limpa memória curta e persistência sem alterar estado global do Node."""
        now = self._now()
        ctx = self._new_context(user_id, now)
        self._conversations[user_id] = ctx
        if self._store is not None:
            self._store.save(ctx)
        return ctx

    def _followup_context_is_fresh(
        self,
        ctx: ConversationContext,
        now: datetime | None = None,
    ) -> bool:
        if ctx.last_resolved_at is None or not ctx.last_candidate_code:
            return False
        reference = now or self._now()
        resolved_at = self._as_aware(ctx.last_resolved_at)
        elapsed = (reference - resolved_at).total_seconds() / 60
        same_local_day = (
            resolved_at.astimezone(self.conversation_timezone).date()
            == reference.astimezone(self.conversation_timezone).date()
        )
        return 0 <= elapsed <= self.followup_ttl_minutes and same_local_day

    @staticmethod
    def reciprocal_rank_fusion(
        rankings: list[list[str]],
        limit: int,
        rrf_k: int = 60,
    ) -> list[str]:
        scores: dict[str, float] = {}
        for ranking in rankings:
            for rank, code in enumerate(ranking, start=1):
                scores[code] = scores.get(code, 0.0) + 1.0 / (rrf_k + rank)
        return [
            code
            for code, _ in sorted(
                scores.items(),
                key=lambda item: (-item[1], item[0]),
            )[:limit]
        ]

    def _contextual_query(
        self,
        normalized: str,
        ctx: ConversationContext,
    ) -> str:
        last_turn = self._last_official_turn(ctx) or {}
        official_answer = last_turn.get("official_answer", "")
        return (
            f"Pergunta anterior: {ctx.last_user_question or ''}. "
            f"Resposta oficial anterior: {official_answer}. "
            f"Código anterior: {ctx.last_candidate_code or ''}. "
            f"Categoria anterior: {ctx.last_category or ''}. "
            f"Continuação do usuário: {normalized}"
        ).strip()

    @staticmethod
    def _last_official_turn(ctx: ConversationContext) -> dict | None:
        for turn in reversed(ctx.history):
            if turn.get("official_answer") and turn.get("candidate_code"):
                return turn
        return None

    def _reranker_context(
        self,
        ctx: ConversationContext,
        decision: ContextDecision,
    ) -> dict | None:
        if not decision.is_continuation:
            return None
        last_turn = self._last_official_turn(ctx)
        if not last_turn:
            return None
        return {
            "previous_user_question": last_turn.get("question"),
            "previous_official_answer": last_turn.get("official_answer"),
            "previous_candidate_code": last_turn.get("candidate_code"),
            "previous_category": last_turn.get("category") or ctx.last_category,
            "previous_intent_id": last_turn.get("intent_id") or ctx.last_intent_id,
        }

    def _semantic_retrieval(
        self,
        normalized: str,
        corrected_text: str,
        ctx: ConversationContext,
    ) -> tuple[dict[str, float], list[str], ContextDecision]:
        current_scores, current_codes = self.vector_service.retrieve(normalized)
        no_context = ContextDecision(False, False, None, None)
        if not self._followup_context_is_fresh(ctx):
            return current_scores, current_codes, no_context

        own_category = self.category_classifier.best_category(corrected_text)
        decision = self.context_engine.evaluate(
            normalized,
            ctx,
            has_own_category=own_category is not None,
        )
        if not decision.is_continuation:
            return current_scores, current_codes, decision

        context_scores, context_codes = self.vector_service.retrieve(
            self._contextual_query(normalized, ctx)
        )
        fused_codes = self.reciprocal_rank_fusion(
            [current_codes, context_codes],
            self.vector_service.top_k,
            self.rrf_k,
        )
        # A fusão decide quais documentos chegam ao reranker. A similaridade
        # permanece na escala original dos embeddings para não inflar confiança.
        combined_scores = {
            code: max(
                current_scores.get(code, 0.0),
                context_scores.get(code, 0.0),
            )
            for code in fused_codes
        }
        return combined_scores, fused_codes, decision

    def _append_turn(
        self,
        ctx: ConversationContext,
        *,
        question: str,
        delivered_answer: str,
        official_answer: str | None,
        candidate_code: str | None,
        category: str | None,
        intent_id: str | None,
        matched: bool,
        at: datetime,
    ) -> None:
        ctx.history.append({
            "question": question,
            "delivered_answer": delivered_answer,
            "official_answer": official_answer,
            "candidate_code": candidate_code,
            "category": category,
            "intent_id": intent_id,
            "matched": matched,
            "created_at": at.isoformat(),
        })
        ctx.history = ctx.history[-self.history_max_turns:]

    @staticmethod
    def _clear_pending_clarification(ctx: ConversationContext) -> None:
        ctx.pending_topic = None
        ctx.pending_question = None
        ctx.clarification_turns = 0

    def _clarification_message(self, topic: str | None) -> str:
        """Monta esclarecimentos apenas com tópicos controlados pela aplicação."""
        clean_topic = " ".join(str(topic or "").split()).strip()
        if clean_topic:
            template = self.cfg.get(
                "conversation.topic_clarification_template",
                "Qual é a sua dúvida específica sobre {topic}?",
            )
            try:
                return str(template).format(topic=clean_topic)
            except (KeyError, ValueError):
                return f"Qual é a sua dúvida específica sobre {clean_topic}?"
        return self.cfg.get(
            "conversation.clarification_message",
            "Quero entender direitinho para te ajudar melhor. Você pode me "
            "contar um pouco mais sobre a sua dúvida?",
        )

    @staticmethod
    def _informational_no_response(
        start: float,
        *,
        openai_used: bool = False,
    ) -> EngineResponse:
        resp = EngineResponse(
            text="",
            matched=True,
            confidence=1.0,
            category="conversation",
            intent_id="atualizacao_informativa",
            top_candidate=None,
            domain_valid=True,
            openai_used=openai_used,
            decision_status="IGNORADO",
            decision_source="conversation_understanding",
            suppress_response=True,
        )
        resp.processing_ms = (time.perf_counter() - start) * 1000
        return resp

    def _combined_pending_query(
        self,
        ctx: ConversationContext,
        current_message: str,
        inferred_topic: str | None = None,
    ) -> str:
        parts = [
            inferred_topic or ctx.pending_topic,
            ctx.pending_question,
            current_message,
        ]
        combined: list[str] = []
        seen: set[str] = set()
        for part in parts:
            clean_part = str(part or "").strip()
            normalized_part = self.normalizer.clean(clean_part)
            if not clean_part or not normalized_part or normalized_part in seen:
                continue
            combined.append(clean_part)
            seen.add(normalized_part)
        return ". ".join(combined)

    def _should_use_temporary_health_transition(
        self,
        raw_text: str,
        ctx: ConversationContext,
        now: datetime,
        understanding=None,
    ) -> bool:
        if self.cfg.get("temporary_health_transition.enabled", True) is not True:
            return False

        normalized = self.normalizer.clean(raw_text)
        if not normalized or self.normalizer.is_pure_greeting(raw_text):
            return False

        exclusion_phrases = [
            self.normalizer.clean(phrase)
            for phrase in self.cfg.get(
                "temporary_health_transition.exclusion_phrases",
                [],
            )
        ]
        semantic_relation = str(
            getattr(understanding, "health_transition_relation", "UNCLEAR")
        ).upper()
        semantic_result_is_valid = bool(
            understanding is not None
            and getattr(understanding, "reason", "") == "model_classified"
        )
        semantically_excludes_transition = bool(
            semantic_result_is_valid
            and semantic_relation == "EXCLUDED"
        )
        explicitly_excludes_transition = any(
            phrase and phrase in normalized
            for phrase in exclusion_phrases
        )
        if semantically_excludes_transition or explicitly_excludes_transition:
            # A correção explícita do colaborador sempre vence a política
            # temporária e o contexto do turno anterior.
            ctx.health_transition_excluded_at = now
            if ctx.last_intent_id == "transicao_plano_saude":
                ctx.last_intent_id = None
                ctx.last_candidate_code = None
                ctx.last_resolved_at = None
            return False

        completion_phrases = {
            self.normalizer.clean(phrase)
            for phrase in self.cfg.get(
                "human_attendance.acknowledgement_phrases",
                [],
            )
        }
        completion_phrases.update({
            "consegui",
            "deu certo",
            "funcionou",
            "chegou aqui",
        })
        if normalized in completion_phrases:
            return False

        configured_terms = [
            self.normalizer.clean(term)
            for term in self.cfg.get("temporary_health_transition.terms", [])
        ]
        explicit_health = any(
            term and term in normalized
            for term in configured_terms
        )
        if semantic_result_is_valid and semantic_relation == "APPLIES":
            ctx.health_transition_excluded_at = None
            return True

        excluded_at = ctx.health_transition_excluded_at
        if excluded_at is not None:
            excluded_at = self._as_aware(excluded_at)
            exclusion_elapsed = (now - excluded_at).total_seconds() / 60
            exclusion_ttl = float(
                self.cfg.get(
                    "temporary_health_transition.exclusion_ttl_minutes",
                    self.followup_ttl_minutes,
                )
            )
            same_local_day = (
                excluded_at.astimezone(self.conversation_timezone).date()
                == now.astimezone(self.conversation_timezone).date()
            )
            exclusion_is_fresh = (
                0 <= exclusion_elapsed <= exclusion_ttl and same_local_day
            )
            explicitly_returns_to_transition = any(
                term in normalized
                for term in ("mudanca de plano", "troca de plano")
            )
            if exclusion_is_fresh and not explicitly_returns_to_transition:
                return False
            if not exclusion_is_fresh or explicitly_returns_to_transition:
                ctx.health_transition_excluded_at = None

        current_category = self.category_classifier.best_category(normalized)
        early_intent = self.intent_extractor.extract(normalized)
        intent_identifies_health = bool(
            early_intent
            and early_intent.category == "plano_saude"
            and early_intent.score
            >= float(
                self.cfg.get(
                    "temporary_health_transition.min_intent_score",
                    0.5,
                )
            )
        )
        if explicit_health or current_category == "plano_saude":
            return True
        pending_topic = self.normalizer.clean(ctx.pending_topic or "")
        if pending_topic == "plano odontologico":
            return False
        if intent_identifies_health:
            return True

        if (
            ctx.last_intent_id != "transicao_plano_saude"
            or ctx.last_resolved_at is None
        ):
            return False

        resolved_at = self._as_aware(ctx.last_resolved_at)
        elapsed = (now - resolved_at).total_seconds() / 60
        same_local_day = (
            resolved_at.astimezone(self.conversation_timezone).date()
            == now.astimezone(self.conversation_timezone).date()
        )
        if not (0 <= elapsed <= self.followup_ttl_minutes and same_local_day):
            return False

        # Uma categoria nova e explícita sempre vence o contexto anterior.
        if current_category and current_category != "plano_saude":
            return False
        decision = self.context_engine.evaluate(
            normalized,
            ctx,
            has_own_category=current_category is not None,
        )
        return decision.is_continuation

    def _needs_semantic_health_transition_check(
        self,
        raw_text: str,
        ctx: ConversationContext,
    ) -> bool:
        """Encaminha todo possível contexto de saúde à compreensão semântica.

        Não tentamos adivinhar localmente se existe uma negação: isso apenas
        deslocaria o mesmo problema para outra lista de frases. Quando a API
        não está disponível, o resultado local mantém a política determinística
        e as exclusões configuradas continuam sendo a contingência.
        """
        normalized = self.normalizer.clean(raw_text)
        if not normalized:
            return False
        configured_terms = [
            self.normalizer.clean(term)
            for term in self.cfg.get("temporary_health_transition.terms", [])
        ]
        mentions_health = any(
            term and term in normalized for term in configured_terms
        )
        has_transition_context = bool(
            ctx.last_intent_id == "transicao_plano_saude"
            or ctx.last_category == "plano_saude"
            or ctx.health_transition_excluded_at is not None
        )
        return mentions_health or has_transition_context

    def _temporary_health_transition_response(
        self,
        ctx: ConversationContext,
        raw_text: str,
        received_at: datetime,
        start: float,
        *,
        openai_used: bool = False,
        semantic_policy: bool = False,
    ) -> EngineResponse:
        message = self.cfg.get("temporary_health_transition.message", "")
        resp = EngineResponse(
            text=message,
            matched=True,
            confidence=float(
                self.cfg.get(
                    "temporary_health_transition.semantic_policy_confidence"
                    if semantic_policy
                    else "temporary_health_transition.deterministic_policy_confidence",
                    0.9 if semantic_policy else 0.75,
                )
            ),
            category="plano_saude",
            intent_id="transicao_plano_saude",
            top_candidate=None,
            domain_valid=True,
            decision_status="POLICY_APPLIED",
            decision_source=(
                "temporary_health_transition_semantic"
                if semantic_policy
                else "temporary_health_transition"
            ),
            openai_used=openai_used,
        )
        ctx.status = ConversationStatus.NORMAL
        ctx.last_category = "plano_saude"
        ctx.last_intent_id = "transicao_plano_saude"
        ctx.last_candidate_code = None
        ctx.last_user_question = raw_text
        ctx.last_resolved_at = received_at
        ctx.health_transition_excluded_at = None
        self._clear_pending_clarification(ctx)
        self._append_turn(
            ctx,
            question=raw_text,
            delivered_answer=message,
            official_answer=message,
            candidate_code=None,
            category="plano_saude",
            intent_id="transicao_plano_saude",
            matched=True,
            at=received_at,
        )
        resp.processing_ms = (time.perf_counter() - start) * 1000
        self.logging_service.log_decision(ctx.user_id, raw_text, resp)
        return resp

    # ------------------------------------------------------------------ #
    # Main pipeline
    # ------------------------------------------------------------------ #
    def process(
        self,
        user_id: str,
        raw_text: str,
        correlation_id: str | None = None,
    ) -> EngineResponse:
        correlation_id = correlation_id or str(uuid.uuid4())
        token = correlation_id_var.set(correlation_id)
        try:
            resp = self._process(user_id, raw_text)
            resp.correlation_id = correlation_id
            if self._store is not None:
                ctx = self._conversations.get(user_id)
                if ctx is not None:
                    self._store.save(ctx)
            return resp
        finally:
            correlation_id_var.reset(token)

    def _process(
        self,
        user_id: str,
        raw_text: str,
        *,
        skip_understanding: bool = False,
    ) -> EngineResponse:
        start = time.perf_counter()
        ctx = self.get_context(user_id)
        received_at = self._now()
        ctx.last_user_activity_at = received_at
        understanding_openai_used = False
        understanding_applied = False
        transition_understanding = None
        planned_queries: tuple[str, ...] = ()

        if ctx.status == ConversationStatus.AGUARDANDO_ANALISTA:
            resp = EngineResponse(
                text="Sua solicitação já está em análise pela Equipe de Benefícios. "
                     "Por favor, aguarde o retorno e evite mandar novas mensagens consecutivas para não perder a posição na fila.",
                matched=False, confidence=0.0, category=None, intent_id=None,
                top_candidate=None, fallback=True,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        # =========================================================================
        # 0) INTERCEPTOR DE ÁUDIO / NOTA DE VOZ
        # =========================================================================
        raw_lower = raw_text.strip().lower()
        tags_audio = ["[audio]", "[voice]", "[mensagem_de_voz]", "[audio_message]", "[ptt]"]
        if any(tag in raw_lower for tag in tags_audio):
            msg_audio = (
                "Olá! Sou o Agente de Benefícios e vou te ajudar com essa dúvida.\n\n"
                "Para garantir a precisão no atendimento sobre seus benefícios, "
                "no momento eu não consigo processar mensagens de áudio.\n\n"
                "Por favor, *digite a sua dúvida em mensagem de texto* para que "
                "eu possa te responder imediatamente!\n\n"
                "Caso ainda tenha dúvidas ou precise de mais detalhes, basta aguardar "
                "que a nossa Equipe de Benefícios entrará em contato com você!"
            )
            resp = EngineResponse(
                text=msg_audio,
                matched=True,
                confidence=1.0,
                category="audio_intercept",
                intent_id="orientacao_mensagem_texto",
                top_candidate=None,
                domain_valid=True,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        # Comunicados operacionais evidentes entre colegas não são dúvidas de
        # benefícios. Essa guarda vem antes da política temporária de saúde
        # para que uma simples menção a plano/operadora não provoque resposta.
        informational_detector = getattr(
            self.conversation_understanding,
            "looks_like_informational_update",
            None,
        )
        if callable(informational_detector) and informational_detector(raw_text):
            return self._informational_no_response(start)

        if self._needs_semantic_health_transition_check(raw_text, ctx):
            transition_understanding = (
                self.conversation_understanding.interpret_message(
                    raw_text,
                    ctx.history,
                    has_image=False,
                )
            )
            understanding_openai_used = transition_understanding.participated
            self.logging_service.log_policy_evaluation(
                user_id=user_id,
                policy="temporary_health_transition",
                relation=transition_understanding.health_transition_relation,
                model_used=bool(
                    transition_understanding.reason == "model_classified"
                ),
                reason=transition_understanding.reason,
            )

        # Política temporária de negócio: qualquer dúvida identificável como
        # Plano de Saúde deve receber o contato de transição antes de RAG,
        # compreensão OpenAI, decomposição multi-intent ou humanização.
        if self._should_use_temporary_health_transition(
            raw_text,
            ctx,
            received_at,
            transition_understanding,
        ):
            semantic_policy = bool(
                transition_understanding is not None
                and transition_understanding.reason == "model_classified"
                and transition_understanding.health_transition_relation == "APPLIES"
            )
            return self._temporary_health_transition_response(
                ctx,
                raw_text,
                received_at,
                start,
                openai_used=semantic_policy,
                semantic_policy=semantic_policy,
            )

        # =========================================================================
        # 0.1) SINALIZAÇÃO LEVE DE IMAGEM (SEM VISÃO / SEM DOWNLOAD DA MÍDIA)
        # =========================================================================
        image_marker = str(
            self.cfg.get("conversation.image_marker", "[imagem_enviada]")
        )
        marker_pattern = re.compile(re.escape(image_marker), re.IGNORECASE)
        if marker_pattern.search(raw_text):
            image_caption = marker_pattern.sub(" ", raw_text).strip()
            if not image_caption or self.normalizer.is_pure_greeting(image_caption):
                message = self.cfg.get(
                    "conversation.image_without_caption_message",
                    "Recebi sua imagem! Me conta um pouquinho: qual é a sua dúvida "
                    "ou o que você precisa de ajuda em relação a ela?",
                )
                resp = EngineResponse(
                    text=message,
                    matched=True,
                    confidence=1.0,
                    category="conversation",
                    intent_id="imagem_aguardando_contexto",
                    top_candidate=None,
                    domain_valid=True,
                )
                self._append_turn(
                    ctx,
                    question=raw_text,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category="conversation",
                    intent_id="imagem_aguardando_contexto",
                    matched=True,
                    at=received_at,
                )
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            understanding = self.conversation_understanding.interpret(
                image_caption,
                ctx.history,
            )
            understanding_openai_used = understanding.participated
            understanding_applied = True

            if understanding.action == "NO_RESPONSE":
                return self._informational_no_response(
                    start,
                    openai_used=understanding.participated,
                )

            if understanding.action == "SOCIAL_SUCCESS":
                message = self.cfg.get(
                    "conversation.image_success_message",
                    "Que ótimo! Fico muito feliz que deu certo! 🎉 Se precisar "
                    "de ajuda com seus benefícios no futuro, é só me chamar.",
                )
                resp = EngineResponse(
                    text=message,
                    matched=True,
                    confidence=1.0,
                    category="conversation",
                    intent_id="conclusao_satisfacao",
                    top_candidate=None,
                    domain_valid=True,
                    openai_used=understanding.participated,
                    decision_source="conversation_understanding",
                )
                self._append_turn(
                    ctx,
                    question=image_caption,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category="conversation",
                    intent_id="conclusao_satisfacao",
                    matched=True,
                    at=received_at,
                )
                # A conversa foi concluída; não deixe o último assunto induzir
                # uma futura mensagem curta a herdar contexto já encerrado.
                ctx.last_category = None
                ctx.last_intent_id = None
                ctx.last_candidate_code = None
                ctx.last_user_question = None
                ctx.last_resolved_at = None
                self._clear_pending_clarification(ctx)
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            if understanding.action == "HUMAN_HANDOFF":
                message = self.fallback_engine.build_message()
                resp = EngineResponse(
                    text=message,
                    matched=False,
                    confidence=0.0,
                    category=None,
                    intent_id=None,
                    top_candidate=None,
                    fallback=True,
                    domain_valid=False,
                    openai_used=understanding.participated,
                    decision_status="MATCH_REJEITADO",
                    decision_source="conversation_understanding",
                )
                ctx.status = ConversationStatus.AGUARDANDO_ANALISTA
                self._append_turn(
                    ctx,
                    question=image_caption,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category=None,
                    intent_id=None,
                    matched=False,
                    at=received_at,
                )
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            if understanding.action == "ASK_CLARIFICATION":
                message = self._clarification_message(
                    understanding.context_topic
                )
                resp = EngineResponse(
                    text=message,
                    matched=True,
                    confidence=1.0,
                    category="conversation",
                    intent_id="aguardando_esclarecimento",
                    top_candidate=None,
                    domain_valid=True,
                    openai_used=understanding.participated,
                    decision_source="conversation_understanding",
                )
                self._append_turn(
                    ctx,
                    question=image_caption,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category="conversation",
                    intent_id="aguardando_esclarecimento",
                    matched=True,
                    at=received_at,
                )
                if understanding.context_topic:
                    ctx.pending_topic = understanding.context_topic
                ctx.pending_question = ctx.pending_question or image_caption
                ctx.clarification_turns += 1
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            # A imagem não é analisada. Somente a consulta textual interpretada
            # segue pelo pipeline global de RAG e pelo reranker restrito.
            planned_queries = understanding.search_queries
            raw_text = understanding.resolved_query or image_caption

        # 1) O Message Buffer já entregou o lote completo. Só agora separamos
        # saudações/small talk da pergunta efetiva.
        text_no_greeting, had_greeting = self.normalizer.strip_greetings(raw_text)
        normalized = self.normalizer.clean(text_no_greeting)

        if not normalized:
            greetings_data = read_json(self.cfg.knowledge_file("greetings.json"), {})
            ctx.greeted = True
            self._append_turn(
                ctx,
                question=raw_text,
                delivered_answer=greetings_data.get("welcome_message", ""),
                official_answer=None,
                candidate_code=None,
                category=None,
                intent_id=None,
                matched=True,
                at=received_at,
            )
            resp = EngineResponse(
                text=greetings_data.get("welcome_message", ""),
                matched=True, confidence=1.0, category=None, intent_id=None, top_candidate=None,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        if had_greeting:
            ctx.greeted = True

        # 2) Compreensão conversacional anterior ao RAG. Perguntas oficiais
        # exatas preservam o caminho rápido e não consomem uma chamada OpenAI.
        exact_before_understanding = self.knowledge_service.exact_match(normalized)
        if (
            not skip_understanding
            and not understanding_applied
            and exact_before_understanding is None
        ):
            understanding = (
                transition_understanding
                or self.conversation_understanding.interpret_message(
                    raw_text,
                    ctx.history,
                    has_image=False,
                )
            )
            understanding_openai_used = understanding.participated
            understanding_applied = True

            if understanding.action == "NO_RESPONSE":
                return self._informational_no_response(
                    start,
                    openai_used=understanding.participated,
                )

            if understanding.action == "SOCIAL_SUCCESS":
                message = self.cfg.get(
                    "conversation.image_success_message",
                    "Que ótimo! Fico muito feliz que deu certo! 🎉 Se precisar "
                    "de ajuda com seus benefícios no futuro, é só me chamar.",
                )
                resp = EngineResponse(
                    text=message,
                    matched=True,
                    confidence=1.0,
                    category="conversation",
                    intent_id="conclusao_satisfacao",
                    top_candidate=None,
                    domain_valid=True,
                    openai_used=understanding.participated,
                    decision_source="conversation_understanding",
                )
                self._append_turn(
                    ctx,
                    question=raw_text,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category="conversation",
                    intent_id="conclusao_satisfacao",
                    matched=True,
                    at=received_at,
                )
                ctx.last_category = None
                ctx.last_intent_id = None
                ctx.last_candidate_code = None
                ctx.last_user_question = None
                ctx.last_resolved_at = None
                self._clear_pending_clarification(ctx)
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            if understanding.action == "ASK_CLARIFICATION":
                max_clarifications = max(
                    0,
                    int(self.cfg.get("conversation.max_clarification_turns", 1)),
                )
                must_resolve_pending = bool(
                    ctx.pending_question
                    and ctx.clarification_turns >= max_clarifications
                )
                if must_resolve_pending:
                    # Depois de uma pergunta de esclarecimento, a resposta
                    # seguinte obrigatoriamente vira consulta. Se a base ainda
                    # não sustentar uma resposta, o fluxo fará handoff em vez
                    # de iniciar um ciclo de novas confirmações.
                    pending_query = self._combined_pending_query(
                        ctx,
                        raw_text,
                        understanding.context_topic,
                    )
                    planned_queries = (pending_query,)
                    raw_text = pending_query
                    text_no_greeting, had_greeting = (
                        self.normalizer.strip_greetings(raw_text)
                    )
                    normalized = self.normalizer.clean(text_no_greeting)
                else:
                    message = self._clarification_message(
                        understanding.context_topic
                    )
                    resp = EngineResponse(
                        text=message,
                        matched=True,
                        confidence=1.0,
                        category="conversation",
                        intent_id="aguardando_esclarecimento",
                        top_candidate=None,
                        domain_valid=True,
                        openai_used=understanding.participated,
                        decision_source="conversation_understanding",
                    )
                    self._append_turn(
                        ctx,
                        question=raw_text,
                        delivered_answer=message,
                        official_answer=None,
                        candidate_code=None,
                        category="conversation",
                        intent_id="aguardando_esclarecimento",
                        matched=True,
                        at=received_at,
                    )
                    if understanding.context_topic:
                        ctx.pending_topic = understanding.context_topic
                    ctx.pending_question = ctx.pending_question or raw_text
                    ctx.clarification_turns += 1
                    resp.processing_ms = (time.perf_counter() - start) * 1000
                    return resp

            if understanding.action == "HUMAN_HANDOFF":
                message = (
                    self.fallback_engine.build_message()
                )
                resp = EngineResponse(
                    text=message,
                    matched=False,
                    confidence=0.0,
                    category=None,
                    intent_id=None,
                    top_candidate=None,
                    fallback=True,
                    domain_valid=False,
                    openai_used=understanding.participated,
                    decision_status="MATCH_REJEITADO",
                    decision_source="conversation_understanding",
                )
                ctx.status = ConversationStatus.AGUARDANDO_ANALISTA
                self._clear_pending_clarification(ctx)
                self._append_turn(
                    ctx,
                    question=raw_text,
                    delivered_answer=message,
                    official_answer=None,
                    candidate_code=None,
                    category=None,
                    intent_id=None,
                    matched=False,
                    at=received_at,
                )
                resp.processing_ms = (time.perf_counter() - start) * 1000
                return resp

            if understanding.action == "SEARCH_RAG":
                planned_queries = understanding.search_queries
                if ctx.pending_question:
                    raw_text = self._combined_pending_query(
                        ctx,
                        raw_text,
                        understanding.context_topic,
                    )
                    planned_queries = (raw_text,)
                else:
                    raw_text = understanding.resolved_query or raw_text
                text_no_greeting, had_greeting = self.normalizer.strip_greetings(raw_text)
                normalized = self.normalizer.clean(text_no_greeting)

        if len(planned_queries) > 1:
            responses: list[EngineResponse] = []
            max_queries = int(
                self.cfg.get("openai.conversation_understanding_max_queries", 3)
            )
            for query in planned_queries[:max_queries]:
                response = self._process(
                    user_id,
                    query,
                    skip_understanding=True,
                )
                responses.append(response)
                if response.fallback:
                    break

            combined_text = "\n\n".join(
                f"*Dúvida {index}:*\n{response.text}"
                for index, response in enumerate(responses, start=1)
            )
            matched_responses = [response for response in responses if response.matched]
            resp = EngineResponse(
                text=combined_text,
                matched=bool(matched_responses) and all(
                    response.matched for response in responses
                ),
                confidence=min(
                    (response.confidence for response in responses),
                    default=0.0,
                ),
                category=(
                    responses[0].category
                    if len({response.category for response in responses}) == 1
                    else "multiple"
                ),
                intent_id="multiple_intents",
                top_candidate=responses[0].top_candidate if responses else None,
                ranked_candidates=[
                    candidate
                    for response in responses
                    for candidate in response.ranked_candidates
                ],
                fallback=any(response.fallback for response in responses),
                domain_valid=all(response.domain_valid for response in responses),
                openai_used=True,
                reranker_used=any(response.reranker_used for response in responses),
                humanization_used=any(
                    response.humanization_used for response in responses
                ),
                decision_status=(
                    "MATCH_REJEITADO"
                    if any(response.fallback for response in responses)
                    else "MATCH_APROXIMADO"
                ),
                decision_source="conversation_understanding_multi",
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        # 3) Tokenização (remove stopwords) + correção ortográfica leve
        tokens = self.tokenizer.tokenize(normalized)
        corrected_tokens = self.spell_corrector.correct_tokens(tokens)
        corrected_text = " ".join(corrected_tokens)

        # 4) Sinais auxiliares. Eles não filtram a base nem determinam categoria.
        query_concepts = self.synonym_expander.concepts_in_text(corrected_text)
        domain_result = self.domain_classifier.classify(normalized, query_concepts)

        # 5) Busca global. A pergunta não recebe categoria/intenção artificial.
        exact_item = self.knowledge_service.exact_match(normalized)
        if exact_item is not None:
            semantic_scores = {exact_item.code: 1.0}
            candidate_codes = [exact_item.code]
            context_decision = ContextDecision(False, False, None, None)
        else:
            semantic_scores, candidate_codes, context_decision = (
                self._semantic_retrieval(normalized, corrected_text, ctx)
            )
        # Classificação auxiliar somente após a recuperação global. Ela pode
        # desempatar candidatos, mas jamais retirar documentos da disputa.
        intent_match = self.intent_extractor.extract(corrected_text)

        ranked: list[RankedCandidate] = []
        for code in candidate_codes:
            kb_item = self.knowledge_service.get(code)
            if not kb_item:
                continue
            item_concepts = self.knowledge_service.concepts_of(code)
            intent_support = (
                intent_match.score
                if (
                    intent_match
                    and kb_item.intent_id == intent_match.intent_id
                    and kb_item.category == intent_match.category
                )
                else 0.0
            )
            if kb_item.intent_inferred:
                intent_support *= 0.8
            candidate = self.ranking_engine.score_candidate(
                kb_item=kb_item,
                query_tokens=corrected_tokens,
                query_concepts=query_concepts,
                item_concepts=item_concepts,
                semantic_score=semantic_scores.get(code, 0.0),
                intent_match_score=intent_support,
                normalized_query=normalized,
            )
            ranked.append(candidate)

        ranked = self.ranking_engine.rank(ranked)

        top = ranked[0] if ranked else None
        second_score = ranked[1].score if len(ranked) > 1 else 0.0
        confidence = self.confidence_engine.compute(top.score, second_score) if top else 0.0
        top_similarity = float(top.details.get("semantic_score", 0.0)) if top else 0.0
        top_intent_support = float(top.details.get("intent_support", 0.0)) if top else 0.0
        should_answer = bool(
            top
            and self.confidence_engine.should_answer(confidence)
            and (
                top_similarity >= self.min_vector_similarity
                or top_intent_support >= 0.8
            )
        )
        decision_source = "rag"
        openai_used = understanding_openai_used
        reranker_used = False
        cache_hit = False
        semantic_cache_hit = False
        shadow_selected_code = None
        shadow_agreement = None
        shadow_reason = None
        pipeline_metrics = dict(self.vector_service.last_retrieval_metrics)
        reranker_ms = 0.0
        humanization_ms = 0.0
        reranker_context = self._reranker_context(ctx, context_decision)
        effective_domain_valid = bool(
            domain_result.is_valid or context_decision.is_continuation
        )

        is_exact = bool(top and top.details.get("exact"))
        score_margin = ((top.score - second_score) / 100.0) if top else 0.0
        is_extremely_high = (
            confidence >= self.openai_high_confidence
            and score_margin >= self.openai_ambiguity_margin
        )

        if is_exact:
            decision_source = "exact"
            should_answer = True
        elif not effective_domain_valid:
            should_answer = False
            decision_source = "rag_domain_rejected"
        elif is_extremely_high:
            decision_source = "rag_high_confidence"
        elif (
            ranked
            and (
                top_similarity >= self.reranker_min_similarity
                or top_intent_support >= 0.8
            )
            and self.openai_selector.available
            and self.feature_flags.enabled("reranker", True)
            and self.decision_mode == "active"
        ):
            candidate_codes_for_cache = [candidate.code for candidate in ranked]
            cache_query = normalized
            if reranker_context:
                cache_query = (
                    f"{normalized}|context:"
                    f"{reranker_context.get('previous_candidate_code')}:"
                    f"{reranker_context.get('previous_user_question')}"
                )
            cached_decision = self.decision_cache.get(
                user_id,
                cache_query,
                candidate_codes_for_cache,
                self.openai_selector.model,
            )
            if cached_decision is None:
                cached_decision = self.semantic_cache.get(
                    candidate_codes_for_cache,
                    self.openai_selector.model,
                )
                semantic_cache_hit = cached_decision is not None
            if cached_decision is not None:
                cache_hit = True
                decision_source = (
                    "semantic_cache" if semantic_cache_hit else "openai_cache"
                )
                if cached_decision == MATCH_REJEITADO:
                    top = None
                    should_answer = False
                else:
                    cached_candidate = next(
                        (candidate for candidate in ranked if candidate.code == cached_decision),
                        None,
                    )
                    if cached_candidate is not None:
                        top = cached_candidate
                        should_answer = True
            else:
                reranker_started = time.perf_counter()
                selection = self.openai_selector.select(
                    raw_text,
                    ranked,
                    conversation_context=reranker_context,
                )
                reranker_ms = (time.perf_counter() - reranker_started) * 1000
                openai_used = openai_used or selection.participated
                reranker_used = selection.participated
                if selection.rejected:
                    top = None
                    should_answer = False
                    decision_source = "openai"
                    self.decision_cache.set(
                        user_id,
                        cache_query,
                        candidate_codes_for_cache,
                        self.openai_selector.model,
                        MATCH_REJEITADO,
                    )
                elif selection.selected_code:
                    selected = next(
                        (candidate for candidate in ranked if candidate.code == selection.selected_code),
                        None,
                    )
                    if selected is not None:
                        top = selected
                        should_answer = True
                        confidence = min(max(selected.score / 100.0, 0.0), 1.0)
                        decision_source = "openai"
                        self.decision_cache.set(
                            user_id,
                            cache_query,
                            candidate_codes_for_cache,
                            self.openai_selector.model,
                            selected.code,
                        )
                        self.semantic_cache.set(
                            cache_query,
                            candidate_codes_for_cache,
                            self.openai_selector.model,
                            selected.code,
                        )
                elif selection.participated:
                    # Falha/timeout/saída inválida: preserva automaticamente a
                    # decisão original do RAG, sem propagar exceção.
                    decision_source = "rag_openai_fallback"

        if not ranked:
            decision_source = "rag_no_candidates"
        elif not should_answer and decision_source == "rag":
            decision_source = "rag_low_similarity"

        # Rede de segurança do fallback local: uma intenção muito clara sem
        # produto explícito não pode migrar silenciosamente para outra área.
        # Isso acontece após a busca global e nunca elimina candidatos antes
        # do reranker OpenAI.

        explicit_category = self.category_classifier.best_category(corrected_text)
        if (
            top is not None
            and intent_match is not None
            and intent_match.score >= 0.55
            and explicit_category is None
            and top.category != intent_match.category
            and decision_source not in {"openai", "openai_cache", "semantic_cache"}
        ):
            should_answer = False
            decision_source = "rag_intent_conflict"

        shadow_eligible = bool(
            self.decision_mode == "shadow"
            and self.feature_flags.enabled("shadow", True)
            and self.openai_selector.available
            and ranked
            and effective_domain_valid
            and not is_exact
        )
        if shadow_eligible:
            shadow_started = time.perf_counter()
            shadow = self.openai_selector.select(
                raw_text,
                ranked,
                conversation_context=reranker_context,
            )
            shadow_duration_ms = (time.perf_counter() - shadow_started) * 1000
            reranker_ms += shadow_duration_ms
            shadow_selected_code = (
                MATCH_REJEITADO if shadow.rejected else shadow.selected_code
            )
            pipeline_selected_code = (
                top.code if should_answer and top is not None else MATCH_REJEITADO
            )
            shadow_agreement = shadow_selected_code == pipeline_selected_code
            shadow_reason = shadow.reason
            openai_used = openai_used or shadow.participated
            reranker_used = reranker_used or shadow.participated
            append_jsonl(self.shadow_log_path, {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "correlation_id": correlation_id_var.get(),
                "user_id": user_id,
                "query": raw_text,
                "pipeline_selected_code": pipeline_selected_code,
                "openai_selected_code": shadow_selected_code,
                "agreement": shadow_agreement,
                "confidence": confidence,
                "duration_ms": round(shadow_duration_ms, 3),
                "reason": shadow.reason,
                "candidate_codes": [candidate.code for candidate in ranked],
            })

        is_urgent = any(term in corrected_text for term in self.urgent_terms)
        resolved_intent_id = top.intent_id if top else None

        if should_answer:
            assert top is not None
            answer_text = top.answer
            humanization_used = False
            humanization_cache_hit = False
            humanization_reason = "unavailable"
            official_hash = hashlib.sha256(top.answer.encode("utf-8")).hexdigest()
            humanization_cache_codes = ["HUMANIZE", top.code, official_hash]
            cached_humanization = self.decision_cache.get(
                user_id,
                normalized,
                humanization_cache_codes,
                self.generative_layer.model,
            )
            if cached_humanization is not None:
                answer_text = cached_humanization
                humanization_used = True
                humanization_cache_hit = True
                humanization_reason = "cache"
            else:
                humanization_started = time.perf_counter()
                humanization = self.generative_layer.humanize(top.answer, raw_text)
                humanization_ms = (time.perf_counter() - humanization_started) * 1000
                answer_text = humanization.text
                humanization_used = humanization.used
                humanization_reason = humanization.reason
                openai_used = openai_used or humanization.participated
                if humanization.used:
                    self.decision_cache.set(
                        user_id,
                        normalized,
                        humanization_cache_codes,
                        self.generative_layer.model,
                        humanization.text,
                    )
            resp = EngineResponse(
                text=answer_text,
                matched=True,
                confidence=confidence,
                category=top.category,
                intent_id=resolved_intent_id,
                top_candidate=top,
                ranked_candidates=ranked,
                urgent=is_urgent,
                decision_status="MATCH_EXATO" if is_exact else "MATCH_APROXIMADO",
                decision_source=decision_source,
                openai_used=openai_used,
                reranker_used=reranker_used,
                humanization_used=humanization_used,
                humanization_reason=humanization_reason,
                humanization_cache_hit=humanization_cache_hit,
                cache_hit=cache_hit,
                semantic_cache_hit=semantic_cache_hit,
                shadow_selected_code=shadow_selected_code,
                shadow_agreement=shadow_agreement,
                shadow_reason=shadow_reason,
                routing_category=None,
                category_scores={},
                domain_valid=effective_domain_valid,
            )
            ctx.status = ConversationStatus.NORMAL
            ctx.last_category = top.category
            ctx.last_intent_id = resolved_intent_id
            ctx.last_candidate_code = top.code
            ctx.last_user_question = raw_text
            ctx.last_resolved_at = received_at
            self._clear_pending_clarification(ctx)
            self.learning_service.register_answered(user_id, raw_text, resp)
        else:
            resp = EngineResponse(
                text=self.fallback_engine.build_message(),
                matched=False,
                confidence=confidence,
                category=None,
                intent_id=resolved_intent_id,
                top_candidate=top,
                ranked_candidates=ranked,
                fallback=True,
                urgent=is_urgent,
                decision_status="MATCH_REJEITADO",
                decision_source=decision_source,
                openai_used=openai_used,
                cache_hit=cache_hit,
                semantic_cache_hit=semantic_cache_hit,
                shadow_selected_code=shadow_selected_code,
                shadow_agreement=shadow_agreement,
                shadow_reason=shadow_reason,
                routing_category=None,
                category_scores={},
                domain_valid=effective_domain_valid,
            )
            ctx.status = ConversationStatus.AGUARDANDO_ANALISTA
            self._clear_pending_clarification(ctx)
            self.learning_service.register_unanswered(user_id, raw_text, corrected_text, ranked)

        self._append_turn(
            ctx,
            question=raw_text,
            delivered_answer=resp.text,
            official_answer=top.answer if should_answer and top is not None else None,
            candidate_code=top.code if should_answer and top is not None else None,
            category=top.category if should_answer and top is not None else None,
            intent_id=resolved_intent_id,
            matched=should_answer,
            at=received_at,
        )

        resp.processing_ms = (time.perf_counter() - start) * 1000
        resp.metrics = {
            **pipeline_metrics,
            "reranker_ms": round(reranker_ms, 3),
            "humanization_ms": round(humanization_ms, 3),
            "openai_ms": round(reranker_ms + humanization_ms, 3),
            "python_total_ms": round(resp.processing_ms, 3),
        }
        self.logging_service.log_decision(user_id, raw_text, resp)
        return resp


_engine_singleton: BenefitsEngine | None = None


def get_engine() -> BenefitsEngine:
    global _engine_singleton
    if _engine_singleton is None:
        _engine_singleton = BenefitsEngine()
    return _engine_singleton
