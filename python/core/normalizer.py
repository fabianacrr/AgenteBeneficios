"""
normalizer.py
-------------
Responsabilidade única: normalizar texto bruto do usuário (lowercase, remoção
de acentos/pontuação, colapso de espaços) e remover saudações antes que elas
cheguem ao ranking, conforme exigido pela especificação.
"""
from __future__ import annotations

from python.utils.text_utils import basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


class Normalizer:
    def __init__(self):
        cfg = get_config()
        greetings_data = read_json(cfg.knowledge_file("greetings.json"), {"greetings": []})
        self.greetings = sorted(
            [basic_clean(g) for g in greetings_data.get("greetings", [])],
            key=len,
            reverse=True,  # remove frases mais longas primeiro
        )

    def clean(self, text: str) -> str:
        return basic_clean(text)

    def strip_greetings(self, text: str) -> tuple[str, bool]:
        """Remove blocos consecutivos de saudação do texto consolidado."""
        cleaned = basic_clean(text)
        found = False
        result = cleaned
        changed = True
        while result and changed:
            changed = False
            for greeting in self.greetings:
                if not greeting:
                    continue
                if result == greeting:
                    result = ""
                    found = True
                    changed = True
                    break
                # As mensagens do buffer são consolidadas na ordem de envio.
                # Removemos cada saudação das extremidades e repetimos até que
                # reste somente a pergunta efetiva.
                if result.startswith(greeting + " "):
                    result = result[len(greeting):].strip()
                    found = True
                    changed = True
                    break
                if result.endswith(" " + greeting):
                    result = result[: -len(greeting)].strip()
                    found = True
                    changed = True
                    break
        return result.strip(), found

    def is_pure_greeting(self, text: str) -> bool:
        remaining, found = self.strip_greetings(text)
        return found and not remaining
