"""
spreadsheet_validator.py
-------------------------
Valida os dados brutos lidos da planilha ANTES de construir a base de
conhecimento. Detecta:
  - perguntas duplicadas
  - respostas vazias
  - categorias inexistentes
  - códigos repetidos
  - perguntas conflitantes (mesma pergunta, respostas diferentes)
  - respostas conflitantes (mesma resposta associada a códigos diferentes,
    o que costuma indicar copy/paste indevido)
  - campos vazios (código, pergunta, categoria)
  - palavras-chave duplicadas dentro da mesma linha
  - perguntas extremamente parecidas (possível duplicidade não exata)

Gera um relatório detalhado apontando o número da linha de cada problema.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from python.utils.text_utils import basic_clean, jaccard_similarity
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config

SIMILARITY_THRESHOLD = 0.85  # perguntas com Jaccard >= 0.85 são consideradas "extremamente parecidas"


@dataclass
class ValidationIssue:
    severity: str  # "error" | "warning"
    rule: str
    row: int | None
    message: str


@dataclass
class ValidationReport:
    total_rows: int
    valid_rows: int
    issues: list[ValidationIssue] = field(default_factory=list)

    def has_errors(self) -> bool:
        return any(i.severity == "error" for i in self.issues)

    def to_dict(self) -> dict:
        return {
            "total_rows": self.total_rows,
            "valid_rows": self.valid_rows,
            "total_issues": len(self.issues),
            "errors": len([i for i in self.issues if i.severity == "error"]),
            "warnings": len([i for i in self.issues if i.severity == "warning"]),
            "issues": [
                {"severity": i.severity, "rule": i.rule, "row": i.row, "message": i.message}
                for i in self.issues
            ],
        }


class SpreadsheetValidator:
    def __init__(self):
        cfg = get_config()
        cats = read_json(cfg.knowledge_file("categories.json"), {"valid_categories": []})
        self.valid_categories = set(cats.get("valid_categories", []))

    def validate(self, rows: list[dict]) -> ValidationReport:
        issues: list[ValidationIssue] = []

        seen_codes: dict[str, int] = {}
        seen_questions: dict[str, int] = {}
        question_to_answer: dict[str, tuple[str, int]] = {}
        answer_to_codes: dict[str, list[tuple[str, int]]] = defaultdict(list)
        normalized_questions: list[tuple[int, str, list[str]]] = []
        invalid_row_numbers: set[int] = set()

        for row in rows:
            row_num = row["row_number"]
            code = (row.get("code") or "").strip()
            question = (row.get("question") or "").strip()
            answer = (row.get("answer") or "").strip()
            category = (row.get("category") or "").strip()
            keywords = row.get("keywords") or []

            # Campos vazios
            if not code:
                issues.append(ValidationIssue("error", "campo_vazio", row_num, "Código vazio."))
                invalid_row_numbers.add(row_num)
            if not question:
                issues.append(ValidationIssue("error", "campo_vazio", row_num, "Pergunta vazia."))
                invalid_row_numbers.add(row_num)
            if not category:
                issues.append(ValidationIssue("error", "campo_vazio", row_num, "Categoria vazia."))
                invalid_row_numbers.add(row_num)

            # Resposta vazia
            if not answer:
                issues.append(ValidationIssue("error", "resposta_vazia", row_num, f"Resposta vazia para o código '{code}'."))
                invalid_row_numbers.add(row_num)

            # Categoria inexistente
            if category and self.valid_categories and category not in self.valid_categories:
                issues.append(ValidationIssue(
                    "error", "categoria_inexistente", row_num,
                    f"Categoria '{category}' não está entre as categorias válidas: {sorted(self.valid_categories)}."
                ))
                invalid_row_numbers.add(row_num)

            # Código repetido
            if code:
                if code in seen_codes:
                    issues.append(ValidationIssue(
                        "error", "codigo_repetido", row_num,
                        f"Código '{code}' já utilizado na linha {seen_codes[code]}."
                    ))
                    invalid_row_numbers.add(row_num)
                else:
                    seen_codes[code] = row_num

            # Pergunta duplicada (exata, normalizada)
            norm_q = basic_clean(question)
            if norm_q:
                if norm_q in seen_questions:
                    issues.append(ValidationIssue(
                        "warning", "pergunta_duplicada", row_num,
                        f"Pergunta idêntica à da linha {seen_questions[norm_q]}."
                    ))
                else:
                    seen_questions[norm_q] = row_num

                # Pergunta conflitante: mesma pergunta, resposta diferente
                if norm_q in question_to_answer:
                    prev_answer, prev_row = question_to_answer[norm_q]
                    if basic_clean(prev_answer) != basic_clean(answer):
                        issues.append(ValidationIssue(
                            "error", "pergunta_conflitante", row_num,
                            f"Mesma pergunta da linha {prev_row} com resposta diferente."
                        ))
                        invalid_row_numbers.add(row_num)
                else:
                    question_to_answer[norm_q] = (answer, row_num)

                normalized_questions.append((row_num, norm_q, norm_q.split(" ")))

            # Resposta conflitante (mesma resposta em códigos claramente distintos
            # e categorias diferentes — sinal de copy/paste indevido)
            norm_a = basic_clean(answer)
            if norm_a:
                answer_to_codes[norm_a].append((code, row_num))

            # Palavras-chave duplicadas na mesma linha
            norm_keywords = [basic_clean(k) for k in keywords if k]
            dupes = {k for k in norm_keywords if norm_keywords.count(k) > 1}
            if dupes:
                issues.append(ValidationIssue(
                    "warning", "palavra_chave_duplicada", row_num,
                    f"Palavras-chave duplicadas na mesma linha: {sorted(dupes)}."
                ))

        # Respostas conflitantes: mesma resposta associada a 3+ códigos diferentes
        for norm_a, code_rows in answer_to_codes.items():
            distinct_codes = {c for c, _ in code_rows}
            if len(distinct_codes) >= 3:
                rows_str = ", ".join(str(r) for _, r in code_rows)
                issues.append(ValidationIssue(
                    "warning", "resposta_conflitante", None,
                    f"A mesma resposta aparece em {len(distinct_codes)} códigos diferentes (linhas {rows_str}). Verifique possível copy/paste indevido."
                ))

        # Perguntas extremamente parecidas (não exatas).
        # Otimização: agrupamos por "blocking key" (tokens relevantes) antes de
        # comparar pares, evitando O(n²) sobre a planilha inteira — só
        # comparamos perguntas que já compartilham ao menos um token.
        blocks: dict[str, list[tuple[int, str, list[str]]]] = defaultdict(list)
        for row_num, norm_q, tokens in normalized_questions:
            for tok in set(tokens):
                if len(tok) > 2:
                    blocks[tok].append((row_num, norm_q, tokens))

        reported_pairs: set[tuple[int, int]] = set()
        for block_items in blocks.values():
            if len(block_items) < 2 or len(block_items) > 200:
                continue  # blocos gigantes (termos muito comuns) são ignorados por custo/benefício
            for i in range(len(block_items)):
                row_i, q_i, tokens_i = block_items[i]
                for j in range(i + 1, len(block_items)):
                    row_j, q_j, tokens_j = block_items[j]
                    pair_key = tuple(sorted((row_i, row_j)))
                    if pair_key in reported_pairs or q_i == q_j:
                        continue
                    sim = jaccard_similarity(tokens_i, tokens_j)
                    if sim >= SIMILARITY_THRESHOLD:
                        reported_pairs.add(pair_key)
                        issues.append(ValidationIssue(
                            "warning", "pergunta_muito_parecida", max(row_i, row_j),
                            f"Pergunta muito parecida (similaridade {sim:.2f}) com a linha {min(row_i, row_j)}."
                        ))

        total_rows = len(rows)
        valid_rows = total_rows - len(invalid_row_numbers)

        return ValidationReport(total_rows=total_rows, valid_rows=valid_rows, issues=issues)
