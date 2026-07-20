import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# A suíte nunca consome a chave real nem faz chamadas externas. Os testes da
# integração OpenAI injetam explicitamente um cliente simulado.
os.environ["OPENAI_API_KEY"] = ""

import pytest
from python.responder import BenefitsEngine


@pytest.fixture(scope="session")
def engine():
    return BenefitsEngine()
