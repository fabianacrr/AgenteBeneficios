#!/usr/bin/env python3
"""
run_tests.py
------------
Ponto de entrada único exigido pela especificação:

    python run_tests.py

Executa toda a suíte (precisão, regressão, integração, performance) via
pytest e imprime um resumo. Retorna código de saída != 0 se algo falhar,
para uso em pipelines de CI.
"""
import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    print("=" * 70)
    print("AgenteBeneficios — Suíte de Testes Automatizados")
    print("=" * 70)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(ROOT / "tests"), "-v", "--tb=short"],
        cwd=str(ROOT),
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
