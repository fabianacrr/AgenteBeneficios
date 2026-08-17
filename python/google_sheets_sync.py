#!/usr/bin/env python3
"""Entrada interna para uma verificação do Google Sheets."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.google_sheets_sync import GoogleSheetsSyncService  # noqa: E402


def main() -> int:
    result = GoogleSheetsSyncService().sync_once()
    print(json.dumps(result, ensure_ascii=False))
    # Indisponibilidade remota não derruba o bot: a última base válida segue ativa.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
