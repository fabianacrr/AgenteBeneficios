"""Seleção restrita de um candidato oficial por meio da OpenAI.

O modelo nunca produz a resposta ao usuário. A saída aceita pelo sistema é
somente um dos códigos enviados pela busca global ou ``MATCH_REJEITADO``.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from python.models.answer import RankedCandidate
from python.utils.config_loader import get_config


MATCH_REJEITADO = "MATCH_REJEITADO"

SYSTEM_PROMPT = """Você é um reranker e classificador de intenções.
Sua única função é ler a dúvida completa e escolher qual candidato retornado
pelo mecanismo vetorial atende melhor ao significado real da pergunta.
Nunca invente informações. Nunca utilize conhecimento externo. Nunca escreva
uma resposta própria. Escolha apenas um candidato fornecido.
Considere pergunta, resposta oficial, categoria, palavras-chave e código de
cada candidato. Não escolha por uma palavra isolada: avalie o contexto total.
Quando CONVERSATION_CONTEXT estiver presente, a pergunta atual é uma
continuação confirmada. Use somente esse último turno oficial para resolver
referências curtas como "e se", "e para dependente?" ou "nesse caso".
O contexto anterior ajuda a interpretar a pergunta, mas a escolha final ainda
deve ser exclusivamente um dos candidatos fornecidos.
Priorize o candidato que explica a causa específica relatada, e não um texto
genérico que apenas repete um sintoma como "desconto" ou "erro".
Quando houver atendimento médico, consulta, exame, internação, emergência ou
pronto-socorro seguido de cobrança/desconto, diferencie coparticipação por uso,
mensalidade do plano e desconto desconhecido no holerite. Escolha o candidato
cuja resposta descreve a mesma relação causal e temporal da dúvida.
Caso nenhum candidato seja adequado, escolha MATCH_REJEITADO."""


@dataclass(frozen=True)
class SelectionResult:
    selected_code: str | None
    rejected: bool = False
    participated: bool = False
    reason: str = "unavailable"


class OpenAICandidateSelector:
    def __init__(self, client: Any = None):
        cfg = get_config()
        self.enabled = cfg.get("openai.enabled", False) is True
        self.model = cfg.get("openai.model", "gpt-4o-mini")
        self.timeout_seconds = float(cfg.get("openai.timeout_seconds", 5))
        self.max_retries = int(cfg.get("openai.max_retries", 0))
        self.max_output_tokens = int(cfg.get("openai.max_output_tokens", 30))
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

    def select(
        self,
        user_query: str,
        candidates: list[RankedCandidate],
        conversation_context: dict[str, Any] | None = None,
    ) -> SelectionResult:
        if not self.available or not candidates:
            return SelectionResult(selected_code=None)

        allowed_codes = [candidate.code for candidate in candidates]
        allowed_outputs = allowed_codes + [MATCH_REJEITADO]
        candidate_payload = [
            {
                "code": candidate.code,
                "question": candidate.question,
                "answer": candidate.answer,
                "category": candidate.category,
                "intent_id": candidate.intent_id,
                "keywords": candidate.keywords,
                "vector_score": round(
                    float(candidate.details.get("semantic_score", 0.0)), 6
                ),
            }
            for candidate in candidates
        ]
        request_payload: dict[str, Any] = {
            "user_question": user_query,
            "candidates": candidate_payload,
        }
        if conversation_context:
            request_payload["conversation_context"] = conversation_context
        payload = json.dumps(request_payload, ensure_ascii=False)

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
                        "name": "candidate_selection",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "selected_code": {
                                    "type": "string",
                                    "enum": allowed_outputs,
                                }
                            },
                            "required": ["selected_code"],
                            "additionalProperties": False,
                        },
                    },
                },
            )
            content = response.choices[0].message.content
            selected_code = json.loads(content)["selected_code"]
        except Exception as exc:
            return SelectionResult(
                selected_code=None,
                participated=True,
                reason=f"api_error:{type(exc).__name__}",
            )

        if selected_code == MATCH_REJEITADO:
            return SelectionResult(
                selected_code=None,
                rejected=True,
                participated=True,
                reason="model_rejected",
            )
        if selected_code not in allowed_codes:
            return SelectionResult(
                selected_code=None,
                participated=True,
                reason="invalid_output",
            )
        return SelectionResult(
            selected_code=selected_code,
            participated=True,
            reason="model_selected",
        )
