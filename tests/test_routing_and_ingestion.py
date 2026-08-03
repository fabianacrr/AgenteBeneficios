"""Regressões do roteamento contextual e da ingestão de metadados."""
from __future__ import annotations

from openpyxl import Workbook

from python.core.category_classifier import CategoryClassifier
from python.services.sync_service import _read_spreadsheet_rows
from python.services.vector_service import VectorService
from python.utils.config_loader import get_config
from python.utils.file_utils import read_json


BLOCKED_VT_QUERY = (
    "O meu cartão do vale-transporte deu erro de leitura no ônibus hoje de manhã. "
    "Acho que foi bloqueado, o que devo fazer?"
)


def test_transport_context_outweighs_generic_vale_term():
    classifier = CategoryClassifier()

    scores = classifier.classify(BLOCKED_VT_QUERY)

    assert classifier.best_category(BLOCKED_VT_QUERY) == "vale_transporte"
    assert scores["vale_transporte"] > scores.get("vale_alimentacao", 0) * 10


def test_blocked_transport_card_retrieves_official_document(engine):
    response = engine.process("routing-vt-blocked", BLOCKED_VT_QUERY)

    assert response.matched is True
    assert response.category == "vale_transporte"
    assert response.routing_category is None
    assert response.top_candidate.code == "VT012"
    assert response.intent_id == "vt_bloqueado"
    assert response.text == engine.knowledge_service.get("VT012").answer


def test_spreadsheet_reader_accepts_aliases_and_preserves_empty_values(tmp_path):
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["code", "category", "question", "answer", "keywords", "intent"])
    worksheet.append([
        "VT999",
        "vale_transporte",
        "Meu cartão foi bloqueado",
        "Resposta oficial",
        "cartão, bloqueado, ônibus",
        None,
    ])
    path = tmp_path / "base.xlsx"
    workbook.save(path)

    rows = _read_spreadsheet_rows(str(path))

    assert rows == [{
        "row_number": 2,
        "code": "VT999",
        "category": "vale_transporte",
        "question": "Meu cartão foi bloqueado",
        "answer": "Resposta oficial",
        "keywords": ["cartão", "bloqueado", "ônibus"],
        "intent_id": None,
    }]


def test_vector_document_contains_full_official_context():
    text = VectorService._document_text({
        "code": "PS999",
        "category": "plano_saude",
        "question": "Houve atendimento no pronto-socorro?",
        "answer": "Consultas e exames possuem coparticipação.",
        "keywords": ["urgência", "desconto"],
    })

    assert "[Categoria: plano_saude]" in text
    assert "[Código: PS999]" in text
    assert "Pergunta: Houve atendimento no pronto-socorro?" in text
    assert "Resposta: Consultas e exames possuem coparticipação." in text
    assert "Palavras-chave: urgência, desconto" in text


def test_global_search_does_not_use_category_candidate_filter(engine, monkeypatch):
    def forbidden_filter(*args, **kwargs):
        raise AssertionError("o filtro por categoria não deve ser chamado")

    monkeypatch.setattr(engine.knowledge_service, "candidates_for", forbidden_filter)
    response = engine.process(
        "global-search-no-filter",
        "Meu cartão do transporte falhou durante a viagem de ônibus",
    )

    assert response.ranked_candidates
    assert len(response.ranked_candidates) <= 8


def test_chromadb_is_synchronized_and_contains_metadata(engine):
    base = read_json(get_config().path("paths.base_conhecimento_file"), {"items": []})
    assert engine.knowledge_service.size() == len(base["items"])
    if engine.vector_service.backend_name != "chromadb":
        return

    collection = engine.vector_service.backend.collection
    result = collection.get(ids=["VT012"], include=["metadatas"])

    assert collection.count() == engine.knowledge_service.size()
    assert result["metadatas"][0]["code"] == "VT012"
    assert result["metadatas"][0]["category"] == "vale_transporte"
    assert result["metadatas"][0]["intent_id"] == "cartao_bloqueado"


def test_global_search_rejects_candidate_when_intent_has_no_adequate_document(engine):
    response = engine.process("routing-address-safety", "Como atualizo meu endereço?")

    assert response.matched is False
    assert response.fallback is True
    assert response.decision_source == "rag_intent_conflict"
