"""
tokenizer.py
------------
Responsabilidade única: transformar texto normalizado em tokens relevantes,
removendo stopwords (que não carregam significado discriminante).
"""
from __future__ import annotations

from python.utils.text_utils import tokenize as raw_tokenize, basic_clean
from python.utils.file_utils import read_json
from python.utils.config_loader import get_config


class Tokenizer:
    def __init__(self):
        cfg = get_config()
        data = read_json(cfg.knowledge_file("stopwords.json"), {"stopwords": []})
        self.stopwords = set(basic_clean(w) for w in data.get("stopwords", []))

    def tokenize(self, text: str, remove_stopwords: bool = True) -> list[str]:
        tokens = raw_tokenize(text)
        if remove_stopwords:
            tokens = [t for t in tokens if t not in self.stopwords and t.strip()]
        return tokens

    def filter_stopwords(self, tokens: list[str]) -> list[str]:
        return [t for t in tokens if t not in self.stopwords and t.strip()]
