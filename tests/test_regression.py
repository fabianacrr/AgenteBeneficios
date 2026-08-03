"""
test_regression.py
-------------------
Guarda um snapshot (baseline) do resultado do benchmark. Sempre que a base de
conhecimento ou o motor forem alterados, este teste compara o resultado atual
com o baseline e falha se alguma pergunta que antes acertava passou a errar
(regressão), conforme exigido pela especificação: "Caso uma atualização faça
alguma pergunta antiga piorar, o sistema deverá detectar."

Para atualizar o baseline intencionalmente (após confirmar que as mudanças
são desejadas), rode:
    python tests/test_regression.py --update-baseline
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.run_benchmark import run_benchmark  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402

BASELINE_PATH = Path(__file__).resolve().parent / "regression_baseline.json"


def _current_pass_set(report: dict) -> set[str]:
    failed_queries = {f["query"] for f in report["failures"]}
    cfg = get_config()
    from python.utils.file_utils import read_json
    cases = read_json(cfg.path("paths.benchmark_dir") / "benchmark_questions.json", {"cases": []})["cases"]
    all_queries = {c["query"] for c in cases}
    return all_queries - failed_queries


def test_no_regression_against_baseline():
    if not BASELINE_PATH.exists():
        # Nenhum baseline definido ainda — cria um automaticamente na primeira
        # execução para permitir comparações futuras.
        report = run_benchmark(verbose=False)
        BASELINE_PATH.write_text(
            json.dumps({"passing_queries": sorted(_current_pass_set(report))}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    baseline_passing = set(baseline["passing_queries"])

    # Um baseline não pode exigir que o motor devolva códigos removidos da
    # base oficial: isso incentivaria a fabricação de respostas. Mantemos os
    # casos no benchmark, mas a trava de regressão cobre somente documentos
    # que existem na versão atual da planilha sincronizada.
    cfg = get_config()
    from python.utils.file_utils import read_json
    benchmark_cases = read_json(
        cfg.path("paths.benchmark_dir") / "benchmark_questions.json",
        {"cases": []},
    )["cases"]
    expected_by_query = {case["query"]: case["expected_code"] for case in benchmark_cases}
    base = read_json(cfg.path("paths.base_conhecimento_file"), {"items": []})
    available_codes = {item["code"] for item in base["items"]}
    baseline_passing = {
        query for query in baseline_passing
        if expected_by_query.get(query) in available_codes
        or expected_by_query.get(query) in {"REJECT", "FALLBACK"}
    }

    report = run_benchmark(verbose=False)
    current_passing = _current_pass_set(report)

    regressed = baseline_passing - current_passing
    assert not regressed, (
        f"Regressão detectada: {len(regressed)} pergunta(s) que antes eram respondidas "
        f"corretamente agora falham: {sorted(regressed)}"
    )


if __name__ == "__main__":
    if "--update-baseline" in sys.argv:
        report = run_benchmark(verbose=True)
        BASELINE_PATH.write_text(
            json.dumps({"passing_queries": sorted(_current_pass_set(report))}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nBaseline de regressão atualizado em {BASELINE_PATH}")
