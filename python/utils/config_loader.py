"""
config_loader.py
-----------------
Carrega config/settings.json uma única vez (singleton) e resolve todos os
caminhos relativos ao root do projeto. Nenhum outro módulo deve conter
valores fixos (paths, thresholds, mensagens) — tudo vem daqui.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # o sistema continua sem OpenAI se a dependência não existir
    load_dotenv = None


class ConfigLoader:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
        return cls._instance

    def __init__(self, project_root: str | None = None):
        if self._initialized:
            return
        self.project_root = Path(project_root or self._detect_root()).resolve()
        if load_dotenv is not None:
            load_dotenv(self.project_root / ".env", override=False)
        settings_path = self.project_root / "config" / "settings.json"
        with open(settings_path, "r", encoding="utf-8") as f:
            self._settings: dict[str, Any] = json.load(f)
        self._initialized = True

    @staticmethod
    def _detect_root() -> str:
        # python/utils/config_loader.py -> project root is two levels up
        return str(Path(__file__).resolve().parents[2])

    def get(self, dotted_key: str, default: Any = None) -> Any:
        node: Any = self._settings
        for part in dotted_key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path(self, dotted_key: str) -> Path:
        """Resolve a path stored in settings relative to the project root."""
        raw = self.get(dotted_key)
        if raw is None:
            raise KeyError(f"Path key not found in settings: {dotted_key}")
        p = Path(raw)
        return p if p.is_absolute() else (self.project_root / p)

    def knowledge_file(self, filename: str) -> Path:
        return self.path("paths.knowledge_dir") / filename

    @property
    def all(self) -> dict:
        return self._settings

    @property
    def environment(self) -> str:
        """Ambiente efetivo, sobrescrevível sem editar settings.json."""
        value = os.getenv("AGENTE_ENV", self.get("app.env", "development"))
        normalized = str(value).strip().lower()
        aliases = {"dev": "development", "prod": "production", "testing": "test"}
        return aliases.get(normalized, normalized)


def get_config(project_root: str | None = None) -> ConfigLoader:
    return ConfigLoader(project_root)
