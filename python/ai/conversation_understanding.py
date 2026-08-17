"""Planejamento conversacional anterior ao RAG.

A camada interpreta linguagem livre e contexto recente, resolve referências,
separa dúvidas e decide quando esclarecer ou concluir socialmente. Quando o
Baileys sinaliza uma imagem, somente a legenda participa: o modelo não enxerga,
baixa ou descreve o arquivo e nunca produz fatos sobre benefícios.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from python.utils.config_loader import get_config


SYSTEM_PROMPT = """Você interpreta uma conversa de atendimento de Benefícios.
Você NÃO recebe nem enxerga a imagem; analise somente a legenda escrita pelo
usuário e o pequeno histórico fornecido.

Escolha exatamente uma ação:
- NO_RESPONSE: atualização operacional, relato informativo ou coordenação entre
  colegas, sem pergunta, pedido de ajuda ou problema dirigido ao agente. Não
  responda e não pesquise. Exemplos: informar deslocamento, dizer que enviará
  uma relação depois, ou avisar que um contrato foi encaminhado para validação.
- SOCIAL_SUCCESS: resposta curta e direta a uma ajuda anterior do agente,
  comunicando claramente agradecimento, resolução ou encerramento. Não use
  esta ação para atualizações de trabalho ou mensagens entre colegas.
- SEARCH_RAG: existe dúvida, problema, pedido ou informação útil que deve ser
  pesquisada na base oficial. Produza de uma a três consultas curtas e fiéis à
  mensagem, separando dúvidas independentes e resolvendo referências somente
  quando o histórico permitir.
- ASK_CLARIFICATION: a mensagem é uma seleção de menu sem uma dúvida completa,
  uma confirmação/negação sem referência segura, ou está ambígua entre
  benefícios. Identifique `context_topic`, quando possível, mas deixe
  `clarification_question` vazio: a aplicação redige a pergunta com um modelo
  seguro e não permite acrescentar operadora, produto ou detalhe ausente.
- HUMAN_HANDOFF: a mensagem possui texto, mas é impossível compreender o pedido
  mesmo considerando o histórico, OU o usuário rejeita explicitamente uma
  resposta oficial anterior do bot (por exemplo: "não foi essa minha dúvida",
  "não era isso que perguntei", "essa resposta não resolveu"). Nesse segundo
  caso, não peça para explicar novamente e não repita a pesquisa: encaminhe ao
  atendimento humano.
- COMPLETE_HANDOFF: a última resposta oficial pediu informações para concluir
  uma solicitação ou encaminhá-la à Equipe de Benefícios, e a mensagem atual
  fornece essas informações ou confirma que as verificações solicitadas já
  foram feitas. Use o histórico completo para reconhecer respostas distribuídas
  em dois ou mais turnos. Não use esta ação para uma nova dúvida ou mudança de
  assunto.
- WAIT_ANALYST: a mensagem está claramente dirigida a uma analista humana pelo
  nome, ou responde/confirma algo perguntado manualmente por ela. O bot deve
  permanecer em silêncio e devolver a conversa ao atendimento humano. Exemplos:
  "Bom dia Priscila, foi sim", "Nicolly, já conferi". Não use quando o nome é
  apenas citado em terceira pessoa dentro de uma dúvida feita ao bot.

Regras de contexto:
- Leia também as mensagens do assistente. Se ele apresentou um menu, resolva
  números e ordinais pela posição das opções apresentadas.
- "sim", "não", "esse", "ele", "o primeiro" e frases semelhantes só podem
  herdar significado quando o histórico realmente sustentar a referência.
- Preserve produto, problema, negação, valor e condição escritos pelo usuário.
- Ao resolver uma continuação, preserve também toda informação nova do turno
  atual (por exemplo mês, data, valor, unidade ou confirmação). Nunca substitua
  "junho e julho" apenas pela dúvida anterior; combine assunto anterior e dados
  atuais na consulta resolvida.
- Se a última resposta do assistente pediu dados e o usuário os forneceu, trate
  a mensagem como SEARCH_RAG contextualizado, sem repetir nem apagar os dados.
- Preencha `context_topic` com o benefício discutido quando ele puder ser
  identificado pela mensagem atual ou pelo histórico. Não peça novamente qual
  é o benefício quando o histórico já informar o tópico.
- `multi_intent` só pode ser verdadeiro quando o usuário escreveu duas ou mais
  solicitações independentes na mesma mensagem, por exemplo uma dúvida de VA
  e outra de VT. Nunca crie consultas alternativas, sinônimos ou variações da
  mesma dúvida dentro de `search_queries`.
- Quando `multi_intent` for falso, retorne exatamente uma entrada em
  `search_queries`.
- Não transforme uma seleção de categoria, como "1", em uma regra inventada:
  confirme a categoria e peça que a pessoa descreva a dúvida.
- Citar benefício, operadora, contrato ou mudança de plano não transforma uma
  atualização interna em solicitação ao agente.
- Mensagens declarativas como "encaminhei para validação", "assim que chegar
  compartilho" e "retornarei às 15h" devem ser NO_RESPONSE.

Classifique também `health_transition_relation`:
- APPLIES: a mensagem atual realmente trata da transição/troca/mudança do
  Plano de Saúde ou confirma que esse é o assunto.
- EXCLUDED: o usuário corrige ou nega semanticamente essa relação, inclusive
  com variações como "isso não me afeta", "não foi a minha unidade", "fiquei
  de fora dessa mudança", "não tem nada a ver comigo" ou "sou de outra
  unidade". Considere o histórico para resolver "isso", "essa" e "comigo".
- UNRELATED: a mensagem não trata da transição do Plano de Saúde.
- UNCLEAR: existe menção ao Plano de Saúde ou uma continuação possível, mas
  não é seguro afirmar nem negar que se trata da transição.

Classifique `previous_answer_relation` comparando a mensagem atual com a última
resposta oficial do assistente:
- REJECTED: o usuário diz, mesmo com outras palavras, que a resposta não tratou
  da dúvida, não resolveu, entendeu errado ou não foi o que ele perguntou.
- ACCEPTED: o usuário confirma explicitamente que a resposta resolveu.
- UNRELATED: existe uma nova dúvida sem contestar a resposta anterior.
- UNCLEAR: não é possível determinar. Nunca marque REJECTED apenas porque a
  pessoa fez uma pergunta de continuação.

Não responda à dúvida factual. Não invente conteúdo da imagem, categoria,
regra, valor, prazo ou informação ausente. Se houver pedido, dúvida ou relato
de problema, prefira SEARCH_RAG a NO_RESPONSE. Em caso de dúvida entre
SOCIAL_SUCCESS e NO_RESPONSE, escolha NO_RESPONSE."""

IDENTITY_PROMPT = """Extraia somente dados de identificação explicitamente
escritos pelo colaborador. Não invente, complete ou deduza nomes e unidades.
`full_name` deve conter nome e sobrenome de uma pessoa. `unit` é a unidade,
filial, cidade ou local de trabalho informado. Texto que não pertença a esses
campos deve ir em `remaining_message`. Retorne strings vazias quando o dado
não estiver presente."""


@dataclass(frozen=True)
class UnderstandingResult:
    action: str
    resolved_query: str
    search_queries: tuple[str, ...] = ()
    clarification_question: str = ""
    context_topic: str | None = None
    participated: bool = False
    reason: str = "local_fallback"
    health_transition_relation: str = "UNCLEAR"


@dataclass(frozen=True)
class IdentityResult:
    full_name: str = ""
    unit: str = ""
    remaining_message: str = ""
    participated: bool = False
    reason: str = "local_fallback"


class ConversationUnderstandingLayer:
    ACTIONS = (
        "NO_RESPONSE",
        "SOCIAL_SUCCESS",
        "SEARCH_RAG",
        "ASK_CLARIFICATION",
        "HUMAN_HANDOFF",
        "COMPLETE_HANDOFF",
        "WAIT_ANALYST",
    )

    def __init__(self, client: Any = None) -> None:
        cfg = get_config()
        self.enabled = (
            cfg.get("openai.enabled", False) is True
            and cfg.get("openai.conversation_understanding_enabled", True) is True
        )
        self.model = cfg.get(
            "openai.conversation_understanding_model",
            cfg.get("openai.model", "gpt-4o-mini"),
        )
        self.timeout_seconds = float(
            cfg.get("openai.conversation_understanding_timeout_seconds", 5)
        )
        self.max_retries = int(
            cfg.get("openai.conversation_understanding_max_retries", 0)
        )
        self.max_output_tokens = int(
            cfg.get("openai.conversation_understanding_max_output_tokens", 220)
        )
        env_name = cfg.get("openai.api_key_env_var", "OPENAI_API_KEY")
        self.api_key = os.getenv(env_name)
        self.client = client

        if self.client is None and self.enabled and self.api_key:
            try:
                from openai import OpenAI

                self.client = OpenAI(
                    api_key=self.api_key,
                    timeout=self.timeout_seconds,
                    max_retries=self.max_retries,
                )
            except Exception:
                self.client = None

    @property
    def available(self) -> bool:
        return bool(self.enabled and self.api_key and self.client is not None)

    @staticmethod
    def _valid_full_name(value: str) -> str:
        clean = " ".join(str(value or "").split()).strip(" ,;:-")
        words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]+", clean)
        if len(words) < 2 or any(character.isdigit() for character in clean):
            return ""
        return clean[:160]

    @staticmethod
    def _valid_unit(value: str) -> str:
        clean = " ".join(str(value or "").split()).strip(" ,;:-")
        if not clean or len(clean) > 160:
            return ""
        return clean

    @classmethod
    def _local_identity_fallback(cls, message: str) -> IdentityResult:
        """Contingência segura para o formato solicitado na mensagem do bot."""
        name_match = re.search(
            r"(?im)^\s*nome(?:\s+completo)?\s*[:\-]\s*(.+?)\s*$",
            message,
        )
        unit_match = re.search(
            r"(?im)^\s*(?:unidade|filial)\s*[:\-]\s*(.+?)\s*$",
            message,
        )
        return IdentityResult(
            full_name=cls._valid_full_name(
                name_match.group(1) if name_match else ""
            ),
            unit=cls._valid_unit(unit_match.group(1) if unit_match else ""),
        )

    def extract_identity(self, message: str) -> IdentityResult:
        message = str(message or "").strip()
        if not message:
            return IdentityResult()
        if not self.available:
            return self._local_identity_fallback(message)
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=160,
                messages=[
                    {"role": "system", "content": IDENTITY_PROMPT},
                    {"role": "user", "content": message},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "employee_identity",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "full_name": {"type": "string"},
                                "unit": {"type": "string"},
                                "remaining_message": {"type": "string"},
                            },
                            "required": [
                                "full_name",
                                "unit",
                                "remaining_message",
                            ],
                            "additionalProperties": False,
                        },
                    },
                },
            )
            data = json.loads(response.choices[0].message.content)
            return IdentityResult(
                full_name=self._valid_full_name(data.get("full_name", "")),
                unit=self._valid_unit(data.get("unit", "")),
                remaining_message=str(
                    data.get("remaining_message", "") or ""
                ).strip()[:1000],
                participated=True,
                reason="model_extracted",
            )
        except Exception as exc:
            fallback = self._local_identity_fallback(message)
            return IdentityResult(
                full_name=fallback.full_name,
                unit=fallback.unit,
                remaining_message=fallback.remaining_message,
                participated=True,
                reason=f"api_error:{type(exc).__name__}",
            )

    @staticmethod
    def is_explicit_social_success(message: str) -> bool:
        normalized = " ".join(str(message or "").lower().split())
        success_phrases = (
            "consegui",
            "deu certo",
            "chegou aqui",
            "resolvido",
            "resolvida",
            "funcionou",
            "muito obrigado",
            "muito obrigada",
        )
        return bool(
            len(normalized.split()) <= 24
            and any(phrase in normalized for phrase in success_phrases)
        )

    @staticmethod
    def is_explicit_answer_rejection(message: str) -> bool:
        """Reconhece somente contestações inequívocas da resposta anterior."""
        import unicodedata

        normalized = unicodedata.normalize("NFKD", str(message or ""))
        normalized = "".join(
            character for character in normalized
            if not unicodedata.combining(character)
        ).lower()
        normalized = " ".join(normalized.split())
        patterns = (
            r"\bnao (?:foi|era) (?:essa|esta|isso)(?: a)? minha duvida\b",
            r"\bnao (?:foi|era) (?:essa|esta|isso) que (?:eu )?perguntei\b",
            r"\b(?:essa|esta) (?:nao e|nao era) minha duvida\b",
            r"\b(?:essa|esta) resposta nao (?:resolveu|respondeu|ajudou)\b",
            r"\bnao respondeu (?:a )?minha duvida\b",
            r"\bvoce nao entendeu (?:a )?minha duvida\b",
        )
        return any(re.search(pattern, normalized) for pattern in patterns)

    @staticmethod
    def _has_recent_official_answer(history: list[dict] | None) -> bool:
        return any(
            turn.get("matched") is True
            and bool(turn.get("candidate_code"))
            and bool(turn.get("official_answer"))
            for turn in (history or [])[-3:]
        )

    @staticmethod
    def _local_fallback(
        caption: str,
        history: list[dict] | None = None,
    ) -> UnderstandingResult:
        if (
            ConversationUnderstandingLayer.is_explicit_answer_rejection(caption)
            and ConversationUnderstandingLayer._has_recent_official_answer(history)
        ):
            return UnderstandingResult(
                "HUMAN_HANDOFF",
                "",
                reason="previous_answer_rejected",
            )
        if ConversationUnderstandingLayer.is_explicit_social_success(caption):
            return UnderstandingResult("SOCIAL_SUCCESS", "")
        if ConversationUnderstandingLayer.looks_like_informational_update(caption):
            return UnderstandingResult("NO_RESPONSE", "")
        return UnderstandingResult(
            "SEARCH_RAG",
            caption.strip(),
            search_queries=(caption.strip(),),
        )

    @staticmethod
    def looks_like_informational_update(message: str) -> bool:
        """Filtro conservador para comunicados internos sem pedido ao agente."""
        normalized = " ".join(str(message or "").lower().split())
        if not normalized:
            return False
        request_signals = (
            "?",
            "tenho uma duvida",
            "gostaria de",
            "quero saber",
            "preciso de ajuda",
            "pode me",
            "poderia me",
            "como faco",
            "como faço",
            "o que faco",
            "o que faço",
            "qual ",
            "quando ",
            "nao consigo",
            "não consigo",
            "nao caiu",
            "não caiu",
            "deu erro",
            "esta errado",
            "está errado",
        )
        if any(signal in normalized for signal in request_signals):
            return False
        operational_signals = (
            "assim que ela enviar",
            "assim que receber",
            "assim que chegar",
            "compartilho",
            "estou indo para",
            "retornarei por volta",
            "retorno por volta",
            "encaminhou para a validacao",
            "encaminhou para a validação",
            "encaminhou para validação",
            "encaminhei para a validacao",
            "encaminhei para a validação",
            "encaminhei para validação",
            "para ciencia dela",
            "para ciência dela",
            "para ciencia dele",
            "para ciência dele",
            "pedi a relacao",
            "pedi a relação",
        )
        return any(signal in normalized for signal in operational_signals)

    @staticmethod
    def _safe_clarification(value: str) -> str:
        value = " ".join(str(value or "").split()).strip()
        lowered = value.lower()
        forbidden = ("http://", "https://", "@")
        if (
            not value
            or len(value) > 300
            or any(character.isdigit() for character in value)
            or any(token in lowered for token in forbidden)
        ):
            return ""
        return value

    @staticmethod
    def _topic_clarification(topic: str | None) -> str:
        """Redige sem permitir que o modelo acrescente fatos ao tópico."""
        clean_topic = " ".join(str(topic or "").split()).strip()
        if not clean_topic:
            return ""
        return f"Qual é a sua dúvida específica sobre {clean_topic}?"

    @staticmethod
    def _menu_selection(
        message: str,
        history: list[dict] | None,
    ) -> str | None:
        normalized = " ".join(message.lower().split())
        ordinal_numbers = {
            "primeiro": 1,
            "primeira": 1,
            "segundo": 2,
            "segunda": 2,
            "terceiro": 3,
            "terceira": 3,
            "quarto": 4,
            "quarta": 4,
            "quinto": 5,
            "quinta": 5,
        }
        numeric_match = re.fullmatch(r"(?:opcao|opção)?\s*(\d{1,2})", normalized)
        selected_number = (
            int(numeric_match.group(1))
            if numeric_match
            else ordinal_numbers.get(normalized)
        )
        if selected_number is None:
            return None

        for turn in reversed(history or []):
            assistant = str(turn.get("delivered_answer") or "")
            options = {
                int(number): label.strip()
                for number, label in re.findall(
                    r"(?m)^\s*(\d{1,2})[.)-]\s*(.+?)\s*$",
                    assistant,
                )
            }
            if selected_number in options:
                return options[selected_number]
        return None

    def interpret_message(
        self,
        message: str,
        history: list[dict] | None = None,
        *,
        has_image: bool = False,
    ) -> UnderstandingResult:
        message = message.strip()
        if not message:
            return UnderstandingResult("HUMAN_HANDOFF", "")
        if (
            self.is_explicit_answer_rejection(message)
            and self._has_recent_official_answer(history)
        ):
            return UnderstandingResult(
                "HUMAN_HANDOFF",
                "",
                reason="previous_answer_rejected",
            )
        if not self.available:
            return self._local_fallback(message, history)

        recent_history = [
            {
                "user": str(turn.get("question") or "")[:500],
                "assistant": str(turn.get("delivered_answer") or "")[:1200],
                "category": turn.get("category"),
                "intent_id": turn.get("intent_id"),
                "official_answer": str(
                    turn.get("official_answer") or ""
                )[:1200],
                "candidate_code": turn.get("candidate_code"),
            }
            for turn in (history or [])[-3:]
        ]
        selected_menu_option = self._menu_selection(message, history)
        payload = json.dumps(
            {
                "image_attached_but_not_visible_to_model": has_image,
                "user_message": message,
                "recent_conversation": recent_history,
                "structured_hints": {
                    "selected_menu_option": selected_menu_option,
                },
            },
            ensure_ascii=False,
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=self.max_output_tokens,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": payload},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "conversation_understanding",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "action": {
                                    "type": "string",
                                    "enum": list(self.ACTIONS),
                                },
                                "resolved_query": {"type": "string"},
                                "search_queries": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "maxItems": 3,
                                },
                                "multi_intent": {"type": "boolean"},
                                "clarification_question": {"type": "string"},
                                "context_topic": {
                                    "type": "string",
                                    "enum": [
                                        "",
                                        "Vale-Alimentação",
                                        "Vale-Transporte",
                                        "Plano de Saúde",
                                        "Plano Odontológico",
                                        "Seguro de Vida",
                                        "RH",
                                    ],
                                },
                                "health_transition_relation": {
                                    "type": "string",
                                    "enum": [
                                        "APPLIES",
                                        "EXCLUDED",
                                        "UNRELATED",
                                        "UNCLEAR",
                                    ],
                                },
                                "previous_answer_relation": {
                                    "type": "string",
                                    "enum": [
                                        "REJECTED",
                                        "ACCEPTED",
                                        "UNRELATED",
                                        "UNCLEAR",
                                    ],
                                },
                            },
                            "required": [
                                "action",
                                "resolved_query",
                                "search_queries",
                                "multi_intent",
                                "clarification_question",
                                "context_topic",
                                "health_transition_relation",
                                "previous_answer_relation",
                            ],
                            "additionalProperties": False,
                        },
                    },
                },
            )
            data = json.loads(response.choices[0].message.content)
            action = data["action"]
            resolved_query = str(data.get("resolved_query", "")).strip()
            search_queries = tuple(
                query.strip()
                for query in data.get("search_queries", [])
                if isinstance(query, str) and query.strip()
            )[:3]
            multi_intent = data.get("multi_intent") is True
            if action == "SEARCH_RAG" and not search_queries:
                search_queries = (resolved_query or message,)
            if action == "SEARCH_RAG" and not resolved_query:
                resolved_query = search_queries[0]
            if action == "SEARCH_RAG" and not multi_intent:
                search_queries = (resolved_query or search_queries[0],)
            clarification = self._safe_clarification(
                data.get("clarification_question", "")
            )
            context_topic = str(data.get("context_topic", "")).strip() or None
            health_transition_relation = str(
                data.get("health_transition_relation", "UNCLEAR")
            ).strip().upper()
            if health_transition_relation not in {
                "APPLIES",
                "EXCLUDED",
                "UNRELATED",
                "UNCLEAR",
            }:
                health_transition_relation = "UNCLEAR"
            previous_answer_relation = str(
                data.get("previous_answer_relation", "UNCLEAR")
            ).strip().upper()
            if previous_answer_relation not in {
                "REJECTED",
                "ACCEPTED",
                "UNRELATED",
                "UNCLEAR",
            }:
                previous_answer_relation = "UNCLEAR"
            if (
                previous_answer_relation == "REJECTED"
                and self._has_recent_official_answer(history)
            ):
                action = "HUMAN_HANDOFF"
                resolved_query = ""
                search_queries = ()
                clarification = ""
            if (
                action == "SOCIAL_SUCCESS"
                and not self.is_explicit_social_success(message)
            ):
                # O modelo não pode inferir "deu certo" sem uma evidência
                # textual. Comunicados internos conhecidos ficam em silêncio;
                # nos demais casos, a mensagem segue ao RAG por segurança.
                if self.looks_like_informational_update(message):
                    action = "NO_RESPONSE"
                    resolved_query = ""
                    search_queries = ()
                else:
                    action = "SEARCH_RAG"
                    resolved_query = message
                    search_queries = (message,)
            if selected_menu_option:
                action = "ASK_CLARIFICATION"
                resolved_query = ""
                search_queries = ()
                context_topic = selected_menu_option
            if action == "ASK_CLARIFICATION":
                # O modelo decide se falta contexto e identifica o benefício,
                # mas não redige texto livre. Isso impede inferências como
                # "Hapivida" quando o usuário disse apenas "plano odonto".
                clarification = self._topic_clarification(context_topic)
            return UnderstandingResult(
                action=action,
                resolved_query=resolved_query,
                search_queries=search_queries,
                clarification_question=clarification,
                context_topic=context_topic,
                participated=True,
                reason="model_classified",
                health_transition_relation=health_transition_relation,
            )
        except Exception as exc:
            fallback = self._local_fallback(message, history)
            return UnderstandingResult(
                action=fallback.action,
                resolved_query=fallback.resolved_query,
                search_queries=fallback.search_queries,
                participated=True,
                reason=f"api_error:{type(exc).__name__}",
            )

    def interpret(
        self,
        caption: str,
        history: list[dict] | None = None,
    ) -> UnderstandingResult:
        """Compatibilidade com a primeira versão, específica para imagens."""
        return self.interpret_message(caption, history, has_image=True)
