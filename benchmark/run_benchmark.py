#!/usr/bin/env python3
"""
run_benchmark.py
-----------------
Executa o conjunto de perguntas em benchmark/benchmark_questions.json contra
o motor, e gera um relatório de precisão (ex.: "600 testes, 595 corretos,
99,2%"), cobertura por categoria e lista de falhas.

Uso:
    python benchmark/run_benchmark.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.responder import BenefitsEngine  # noqa: E402
from python.utils.file_utils import read_json, write_json  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402


def run_benchmark(verbose: bool = True) -> dict:
    cfg = get_config()
    cases_path = cfg.path("paths.benchmark_dir") / "benchmark_questions.json"
    data = read_json(cases_path, {"cases": []})
    cases = data.get("cases", [])
    base = read_json(cfg.path("paths.base_conhecimento_file"), {"items": []})
    category_by_code = {
        item.get("code"): item.get("category")
        for item in base.get("items", [])
    }

    engine = BenefitsEngine()

    total = len(cases)
    correct = 0
    failures = []
    durations = []
    per_category_total: dict[str, int] = {}
    per_category_correct: dict[str, int] = {}

    for i, case in enumerate(cases):
        query = case["query"]
        expected = case["expected_code"]
        user_id = f"benchmark_user_{i}"  # usuário isolado por caso, evita contaminação de contexto/estado

        t0 = time.perf_counter()
        resp = engine.process(user_id, query)
        elapsed = (time.perf_counter() - t0) * 1000
        durations.append(elapsed)

        if expected == "REJECT":
            got_ok = not resp.domain_valid
            got_code = "REJECT" if not resp.domain_valid else (resp.top_candidate.code if resp.top_candidate else "NONE")
        elif expected == "FALLBACK":
            got_ok = resp.fallback
            got_code = "FALLBACK" if resp.fallback else (resp.top_candidate.code if resp.top_candidate else "NONE")
        else:
            got_code = resp.top_candidate.code if (resp.matched and resp.top_candidate) else "NONE"
            temporary_health_policy = bool(
                resp.matched
                and resp.decision_source == "temporary_health_transition"
                and category_by_code.get(expected) == "plano_saude"
            )
            if temporary_health_policy:
                got_code = "TEMP_HEALTH_TRANSITION"
            got_ok = got_code == expected or temporary_health_policy

        bucket = expected if expected in ("REJECT", "FALLBACK") else expected[:2]
        per_category_total[bucket] = per_category_total.get(bucket, 0) + 1
        if got_ok:
            correct += 1
            per_category_correct[bucket] = per_category_correct.get(bucket, 0) + 1
        else:
            failures.append({
                "query": query,
                "expected": expected,
                "got": got_code,
                "confidence": resp.confidence,
            })

    accuracy = (correct / total * 100) if total else 0.0
    avg_ms = sum(durations) / len(durations) if durations else 0.0

    report = {
        "total_cases": total,
        "correct": correct,
        "incorrect": total - correct,
        "accuracy_percent": round(accuracy, 2),
        "avg_response_ms": round(avg_ms, 2),
        "coverage_by_group": {
            k: {
                "total": per_category_total[k],
                "correct": per_category_correct.get(k, 0),
                "accuracy_percent": round(per_category_correct.get(k, 0) / per_category_total[k] * 100, 2),
            }
            for k in per_category_total
        },
        "failures": failures,
    }

    write_json(cfg.path("paths.logs_dir") / "benchmark_report.json", report)

    if verbose:
        print("=" * 70)
        print("AgenteBeneficios — Relatório de Benchmark")
        print("=" * 70)
        print(f"Total de testes : {total}")
        print(f"Corretos        : {correct}")
        print(f"Incorretos      : {total - correct}")
        print(f"Precisão        : {accuracy:.2f}%")
        print(f"Tempo médio     : {avg_ms:.2f} ms")
        print("\nCobertura por grupo:")
        for k, v in report["coverage_by_group"].items():
            print(f"  {k:10} {v['correct']}/{v['total']} ({v['accuracy_percent']:.1f}%)")
        if failures:
            print(f"\nFalhas ({len(failures)}):")
            for f in failures:
                print(f"  - {f['query']!r} | esperado={f['expected']} obtido={f['got']} conf={f['confidence']:.3f}")
        print(f"\nRelatório completo salvo em logs/benchmark_report.json")

    return report


if __name__ == "__main__":
    report = run_benchmark()
    sys.exit(0 if report["accuracy_percent"] >= 90 else 1)
