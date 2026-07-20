"""
entity_extractor.py
--------------------
Extrai entidades simples (datas, dias da semana, parentesco, sigla de
benefício, valores monetários) usando padrões regex configuráveis em
knowledge/entities.json. Usado para logging/aprendizado e para reforçar o
contexto (ex.: detectar que a pergunta fala de um "parentesco" reforça a
intenção incluir_dependente).
"""
from __future__ import annotations

import re

from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


class EntityExtractor:
    def __init__(self):
        cfg = get_config()
        data = read_json(cfg.knowledge_file("entities.json"), {"entities": []})
        self.patterns = [
            (e["name"], re.compile(e["pattern"], re.IGNORECASE))
            for e in data.get("entities", [])
        ]

    def extract(self, raw_text: str) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for name, pattern in self.patterns:
            matches = pattern.findall(raw_text)
            if matches:
                flat = [m if isinstance(m, str) else m[0] for m in matches]
                found[name] = [m for m in flat if m]
        return found
