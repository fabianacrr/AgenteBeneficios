import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


os.environ["OPENAI_API_KEY"] = ""

import pytest
from python.utils.config_loader import get_config

# A coleta de identificação é um gate de produção. Os testes históricos do RAG
# exercitam o pipeline diretamente e habilitam o gate apenas nos casos próprios.
get_config().all["conversation"]["identity_collection"]["enabled"] = False

from python.responder import BenefitsEngine


@pytest.fixture(scope="session")
def engine():
    return BenefitsEngine()
