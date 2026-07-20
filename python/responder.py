"""
responder.py
-------------
Orquestrador central do motor de busca. NÃO contém regras de negócio — apenas
compõe, na ordem correta, os módulos especializados de core/ e services/.
Isso é o que permite que cada camada evolua isoladamente (baixo acoplamento,
alta coesão) sem quebrar o restante do sistema.

Pipeline (reflete o fluxo pedido na especificação):

  Normalização -> Tokenização -> Correção ortográfica -> Expansão de sinônimos
  -> Extração de intenção -> Extração de entidades -> Classificação de domínio
  -> Classificação de categoria -> Contexto -> Busca de candidatos (índices)
  -> Ranking multi-camada -> Confiança -> Resposta ou Fallback -> Aprendizado/Logs
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from python.core.normalizer import Normalizer
from python.core.tokenizer import Tokenizer
from python.core.spell_corrector import SpellCorrector
from python.core.synonym_expander import SynonymExpander
from python.core.intent_extractor import IntentExtractor
from python.core.entity_extractor import EntityExtractor
from python.core.domain_classifier import DomainClassifier
from python.core.category_classifier import CategoryClassifier
from python.core.context_engine import ContextEngine
from python.core.ranking_engine import RankingEngine
from python.core.confidence_engine import ConfidenceEngine
from python.core.fallback_engine import FallbackEngine

from python.services.knowledge_service import KnowledgeService
from python.services.vector_service import VectorService
from python.services.logging_service import LoggingService
from python.services.learning_service import LearningService
from python.services.decision_cache import DecisionCache
from python.ai.openai_selector import MATCH_REJEITADO, OpenAICandidateSelector

from python.models.answer import EngineResponse, RankedCandidate
from python.models.conversation_state import ConversationContext, ConversationStatus
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config
from python.utils.text_utils import tokenize as raw_tokenize


class BenefitsEngine:
    """Motor de recuperação de conhecimento para dúvidas de benefícios."""

    def __init__(
        self,
        persist_conversations: bool = False,
        openai_selector: OpenAICandidateSelector | None = None,
        decision_cache: DecisionCache | None = None,
    ):
        self.cfg = get_config()
        self.persist_conversations = persist_conversations

        self.normalizer = Normalizer()
        self.tokenizer = Tokenizer()
        self.spell_corrector = SpellCorrector()
        self.synonym_expander = SynonymExpander()
        self.intent_extractor = IntentExtractor(self.tokenizer, self.synonym_expander)
        self.entity_extractor = EntityExtractor()
        self.domain_classifier = DomainClassifier()
        self.category_classifier = CategoryClassifier(self.synonym_expander)
        self.context_engine = ContextEngine()
        self.ranking_engine = RankingEngine()
        self.confidence_engine = ConfidenceEngine()
        self.fallback_engine = FallbackEngine()

        self.knowledge_service = KnowledgeService(self.synonym_expander)
        self.vector_service = VectorService()
        self.logging_service = LoggingService()
        self.learning_service = LearningService()
        self.openai_selector = openai_selector or OpenAICandidateSelector()
        self.decision_cache = decision_cache or DecisionCache()
        self.openai_high_confidence = float(
            self.cfg.get("openai.high_confidence_threshold", 0.9)
        )
        self.openai_ambiguity_margin = float(
            self.cfg.get("openai.ambiguity_margin", 0.15)
        )

        critical = read_json(self.cfg.knowledge_file("critical_terms.json"), {})
        self.critical_weights: dict[str, float] = critical.get("high_weight_terms", {})
        self.urgent_terms = [t.lower() for t in critical.get("urgent_terms", [])]
        self.urgent_message = critical.get("urgent_flag_message", "")

        self._conversations: dict[str, ConversationContext] = {}
        self._store = None
        if self.persist_conversations:
            from python.services.conversation_store import ConversationStore
            self._store = ConversationStore()

    # ------------------------------------------------------------------ #
    # Conversation state
    # ------------------------------------------------------------------ #
    def get_context(self, user_id: str) -> ConversationContext:
        ctx = self._conversations.get(user_id)
        if ctx is None and self._store is not None:
            ctx = self._store.load(user_id)
            if ctx is not None:
                self._conversations[user_id] = ctx
        if ctx is None:
            ctx = ConversationContext(user_id=user_id)
            self._conversations[user_id] = ctx
        else:
            elapsed = (datetime.now(timezone.utc) - ctx.last_interaction.replace(tzinfo=timezone.utc)).total_seconds() / 60
            reset_minutes = self.cfg.get("conversation.inactivity_reset_minutes", 30)
            if elapsed >= reset_minutes:
                ctx = ConversationContext(user_id=user_id)
                self._conversations[user_id] = ctx
        return ctx

    # ------------------------------------------------------------------ #
    # Main pipeline
    # ------------------------------------------------------------------ #
    def process(self, user_id: str, raw_text: str) -> EngineResponse:
        resp = self._process(user_id, raw_text)
        if self._store is not None:
            ctx = self._conversations.get(user_id)
            if ctx is not None:
                self._store.save(ctx)
        return resp

    def _process(self, user_id: str, raw_text: str) -> EngineResponse:
        start = time.perf_counter()
        ctx = self.get_context(user_id)

        if ctx.status == ConversationStatus.AGUARDANDO_ANALISTA:
            resp = EngineResponse(
                text="Sua solicitação já está em análise pela Equipe de Benefícios. "
                     "Por favor, aguarde o retorno para não perder a posição na fila.",
                matched=False, confidence=0.0, category=None, intent_id=None,
                top_candidate=None, fallback=True,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        # 1) Saudação pura -> mensagem de boas-vindas, nunca entra no ranking
        if self.normalizer.is_pure_greeting(raw_text) or not ctx.greeted:
            if self.normalizer.is_pure_greeting(raw_text) and not ctx.history:
                ctx.greeted = True
                ctx.history.append({"role": "user", "text": raw_text})
                greetings_data = read_json(self.cfg.knowledge_file("greetings.json"), {})
                resp = EngineResponse(
                    text=greetings_data.get("welcome_message", ""),
                    matched=True, confidence=1.0, category=None, intent_id=None,
                    top_candidate=None,
                )
                resp.processing_ms = (time.perf_counter() - start) * 1000
                ctx.last_interaction = datetime.now(timezone.utc)
                return resp

        # 2) Normalização + remoção de saudações
        text_no_greeting, had_greeting = self.normalizer.strip_greetings(raw_text)
        normalized = self.normalizer.clean(text_no_greeting or raw_text)

        if not normalized:
            resp = EngineResponse(
                text="Olá! Como posso ajudar com sua dúvida sobre benefícios?",
                matched=True, confidence=1.0, category=None, intent_id=None, top_candidate=None,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            return resp

        # 3) Tokenização (remove stopwords) + correção ortográfica leve
        tokens = self.tokenizer.tokenize(normalized)
        corrected_tokens = self.spell_corrector.correct_tokens(tokens)
        corrected_text = " ".join(corrected_tokens)

        # 4) Expansão de sinônimos -> conceitos canônicos (o expander é
        # tolerante a stopwords ausentes/presentes internamente)
        query_concepts = self.synonym_expander.concepts_in_text(corrected_text)

        # 5) Extração de intenção e entidades
        intent_match = self.intent_extractor.extract(corrected_text)
        entities = self.entity_extractor.extract(raw_text)

        # 6) Classificação de domínio: usa o texto normalizado (para pegar
        # termos negativos com stopwords, ex.: "como chegar") combinada com
        # os conceitos canônicos já reconhecidos (qualquer conceito de
        # negócio detectado já é, por si só, um forte sinal de domínio válido)
        domain_result = self.domain_classifier.classify(normalized, query_concepts)

        # 7) Classificação de categoria própria da pergunta
        own_category = self.category_classifier.best_category(corrected_text)

        # 8) Contexto
        context_decision = self.context_engine.evaluate(corrected_text, ctx, has_own_category=bool(own_category))
        effective_category = (
            own_category
            or context_decision.reinforced_category
            or (intent_match.category if intent_match else None)
        )
        effective_intent_id = (intent_match.intent_id if intent_match else None) or context_decision.reinforced_intent_id

        # Domínio inválido -> rejeita, a menos que o contexto anterior já esteja
        # claramente dentro do domínio (continuação de conversa válida).
        if not domain_result.is_valid and not context_decision.is_continuation:
            resp = EngineResponse(
                text="Não consegui identificar sua dúvida como relacionada aos benefícios "
                     "(Vale-Alimentação, Vale-Transporte, Plano de Saúde, Odontológico ou Seguro de Vida). "
                     "Poderia reformular sua pergunta?",
                matched=False, confidence=0.0, category=None, intent_id=None,
                top_candidate=None, domain_valid=False,
            )
            resp.processing_ms = (time.perf_counter() - start) * 1000
            self.logging_service.log_decision(user_id, raw_text, resp)
            return resp

        # 9) Os índices lexicais continuam disponíveis como fallback local,
        # mas o caminho normal é estritamente o Top 5 da busca vetorial.
        lexical_candidate_codes = self.knowledge_service.candidates_for(
            query_tokens=corrected_tokens,
            query_concepts=query_concepts,
            intent_id=effective_intent_id,
            category_hint=effective_category,
        )

        semantic_query_parts = [corrected_text]
        semantic_query_parts.extend(concept.replace("_", " ") for concept in sorted(query_concepts))
        if effective_intent_id:
            semantic_query_parts.append(effective_intent_id.replace("_", " "))
        semantic_query = " ".join(semantic_query_parts)
        semantic_scores = self.vector_service.semantic_scores(semantic_query)
        candidate_codes = list(semantic_scores.keys())[:5]
        if not candidate_codes:
            # Somente quando o backend vetorial está indisponível/sem resultado:
            # mantém compatibilidade com o mecanismo indexado existente.
            candidate_codes = list(lexical_candidate_codes)

        ranked: list[RankedCandidate] = []
        for code in candidate_codes:
            kb_item = self.knowledge_service.get(code)
            if not kb_item:
                continue
            item_concepts = self.knowledge_service.concepts_of(code)
            category_match = bool(effective_category) and kb_item.category == effective_category
            context_bonus = context_decision.is_continuation and category_match
            intent_score = intent_match.score if (intent_match and kb_item.intent_id == intent_match.intent_id) else 0.0

            candidate = self.ranking_engine.score_candidate(
                kb_item=kb_item,
                query_tokens=corrected_tokens,
                query_concepts=query_concepts,
                item_concepts=item_concepts,
                intent_match_score=intent_score,
                semantic_score=semantic_scores.get(code, 0.0),
                category_match=category_match,
                context_bonus=context_bonus,
                critical_weights=self.critical_weights,
                normalized_query=normalized,
            )
            ranked.append(candidate)

        ranked = self.ranking_engine.rank(ranked)

        top = ranked[0] if ranked else None
        second_score = ranked[1].score if len(ranked) > 1 else 0.0
        confidence = self.confidence_engine.compute(top.score, second_score) if top else 0.0
        should_answer = top is not None and self.confidence_engine.should_answer(confidence)
        decision_source = "rag"
        openai_used = False
        cache_hit = False

        is_exact = bool(top and top.details.get("exact"))
        score_margin = ((top.score - second_score) / 100.0) if top else 0.0
        is_extremely_high = (
            confidence >= self.openai_high_confidence
            and score_margin >= self.openai_ambiguity_margin
        )

        if is_exact:
            decision_source = "exact"
        elif is_extremely_high:
            decision_source = "rag_high_confidence"
        elif ranked and len(ranked) > 1 and self.openai_selector.available:
            candidate_codes_for_cache = [candidate.code for candidate in ranked]
            cached_decision = self.decision_cache.get(
                user_id,
                normalized,
                candidate_codes_for_cache,
                self.openai_selector.model,
            )
            if cached_decision is not None:
                cache_hit = True
                decision_source = "openai_cache"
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
                selection = self.openai_selector.select(raw_text, ranked)
                openai_used = selection.participated
                if selection.rejected:
                    top = None
                    should_answer = False
                    decision_source = "openai"
                    self.decision_cache.set(
                        user_id,
                        normalized,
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
                        decision_source = "openai"
                        self.decision_cache.set(
                            user_id,
                            normalized,
                            candidate_codes_for_cache,
                            self.openai_selector.model,
                            selected.code,
                        )
                elif selection.participated:
                    # Falha/timeout/saída inválida: preserva automaticamente a
                    # decisão original do RAG, sem propagar exceção.
                    decision_source = "rag_openai_fallback"

        is_urgent = any(term in corrected_text for term in self.urgent_terms)

        if should_answer:
            assert top is not None
            answer_text = top.answer

            resp = EngineResponse(
                text=answer_text,
                matched=True,
                confidence=confidence,
                category=top.category,
                intent_id=effective_intent_id,
                top_candidate=top,
                ranked_candidates=ranked,
                urgent=is_urgent,
                decision_status="MATCH_EXATO" if is_exact else "MATCH_APROXIMADO",
                decision_source=decision_source,
                openai_used=openai_used,
                cache_hit=cache_hit,
            )
            ctx.status = ConversationStatus.NORMAL
            ctx.last_category = top.category
            ctx.last_intent_id = effective_intent_id
            self.learning_service.register_answered(user_id, raw_text, resp)
        else:
            resp = EngineResponse(
                text=self.fallback_engine.build_message(),
                matched=False,
                confidence=confidence,
                category=effective_category,
                intent_id=effective_intent_id,
                top_candidate=top,
                ranked_candidates=ranked,
                fallback=True,
                urgent=is_urgent,
                decision_status="MATCH_REJEITADO",
                decision_source=decision_source,
                openai_used=openai_used,
                cache_hit=cache_hit,
            )
            ctx.status = ConversationStatus.AGUARDANDO_ANALISTA
            self.learning_service.register_unanswered(user_id, raw_text, corrected_text, ranked)

        ctx.history.append({"role": "user", "text": raw_text})
        ctx.last_interaction = datetime.now(timezone.utc)

        resp.processing_ms = (time.perf_counter() - start) * 1000
        self.logging_service.log_decision(user_id, raw_text, resp)
        return resp


_engine_singleton: BenefitsEngine | None = None


def get_engine() -> BenefitsEngine:
    global _engine_singleton
    if _engine_singleton is None:
        _engine_singleton = BenefitsEngine()
    return _engine_singleton
