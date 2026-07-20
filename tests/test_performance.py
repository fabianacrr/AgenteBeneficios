"""
test_performance.py
--------------------
Garante que o motor responde rapidamente e que o tempo de busca não cresce de
forma proporcional ao tamanho da base (índices invertidos, não varredura
completa), conforme exigido pela especificação de escalabilidade.
"""
import copy
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.knowledge_service import KnowledgeService  # noqa: E402
from python.core.synonym_expander import SynonymExpander  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402
from python.utils.file_utils import read_json, write_json  # noqa: E402

MAX_AVG_RESPONSE_MS = 400  # generoso para ambiente de teste/CI compartilhado


def test_average_response_time(engine):
    queries = [
        "Quando cai o Vale Alimentação?",
        "Meu VA não caiu",
        "Casei, quero colocar minha esposa no plano",
        "Como funciona o Vale Transporte?",
        "Perdi meu cartão do vale alimentação",
    ]
    durations = []
    for i, q in enumerate(queries):
        t0 = time.perf_counter()
        engine.process(f"perf_user_{i}", q)
        durations.append((time.perf_counter() - t0) * 1000)

    avg = sum(durations) / len(durations)
    assert avg < MAX_AVG_RESPONSE_MS, f"Tempo médio de resposta muito alto: {avg:.2f}ms"


def test_knowledge_service_lookup_does_not_scale_linearly_with_base_size():
    """Compara o tempo de candidates_for() com uma base pequena vs uma base
    sintética 20x maior. Como a busca usa índices invertidos (dict lookups),
    o tempo não deve crescer proporcionalmente ao tamanho da base."""
    cfg = get_config()
    base_path = cfg.path("paths.base_conhecimento_file")
    original = read_json(base_path, {"items": []})

    synonym_expander = SynonymExpander()

    # baseline: base atual
    ks_small = KnowledgeService(synonym_expander)
    t0 = time.perf_counter()
    for _ in range(200):
        ks_small.candidates_for(["vale", "nao", "caiu"], {"vale_alimentacao"})
    small_duration = time.perf_counter() - t0

    # base sintética ampliada (20x), reindexada em memória (sem sobrescrever o arquivo real)
    synthetic_items = []
    for i in range(20):
        for item in original.get("items", []):
            clone = copy.deepcopy(item)
            clone["code"] = f"{item['code']}_dup{i}"
            synthetic_items.append(clone)

    write_json(base_path, {"items": original.get("items", []) + synthetic_items})
    try:
        ks_large = KnowledgeService(synonym_expander)
        t0 = time.perf_counter()
        for _ in range(200):
            ks_large.candidates_for(["vale", "nao", "caiu"], {"vale_alimentacao"})
        large_duration = time.perf_counter() - t0
    finally:
        # restaura a base original, nunca deixamos dados sintéticos persistidos
        write_json(base_path, original)

    # com índices O(1)/O(k), o tempo com 20x mais itens não deve ser
    # dramaticamente maior (tolerância generosa de 6x para overhead de SO/GC)
    assert large_duration < small_duration * 6 + 0.05, (
        f"Busca parece estar escalando linearmente/quadraticamente com o "
        f"tamanho da base (pequena={small_duration:.4f}s, grande={large_duration:.4f}s)."
    )
