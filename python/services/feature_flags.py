"""Feature flags centralizadas e tolerantes a configurações antigas."""
from __future__ import annotations

from python.utils.config_loader import get_config


class FeatureFlags:
    def __init__(self) -> None:
        self.cfg = get_config()

    def enabled(self, name: str, default: bool = False) -> bool:
        value = self.cfg.get(f"feature_flags.{name}", default)
        return value is True

    @property
    def decision_mode(self) -> str:
        mode = str(self.cfg.get("openai.decision_mode", "active")).lower().strip()
        return mode if mode in {"off", "shadow", "active"} else "active"

