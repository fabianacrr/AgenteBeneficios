"""
test_precision.py
------------------
Executa o conjunto de benchmark/benchmark_questions.json e garante que a
precisão geral e por categoria não caia abaixo de limites mínimos aceitáveis.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.run_benchmark import run_benchmark  # noqa: E402

MIN_OVERALL_ACCURACY = 90.0


def test_overall_precision_above_threshold():
    report = run_benchmark(verbose=False)
    assert report["accuracy_percent"] >= MIN_OVERALL_ACCURACY, (
        f"Precisão caiu para {report['accuracy_percent']}% "
        f"(mínimo aceitável: {MIN_OVERALL_ACCURACY}%). Falhas: {report['failures']}"
    )


def test_domain_rejection_precision():
    """Perguntas fora do domínio precisam ser sempre rejeitadas (regra crítica)."""
    report = run_benchmark(verbose=False)
    reject_group = report["coverage_by_group"].get("REJECT")
    assert reject_group is not None
    assert reject_group["accuracy_percent"] == 100.0, (
        "Alguma pergunta fora do domínio de benefícios foi aceita indevidamente."
    )
