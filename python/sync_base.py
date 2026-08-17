#!/usr/bin/env python3
"""
sync_base.py
------------
Ponto de entrada de linha de comando. Executa TODO o processo de
sincronização exigido pela especificação:

  python python/sync_base.py

Sempre que a planilha for alterada, basta rodar este comando — nenhuma
alteração de código é necessária para adicionar/editar perguntas.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.sync_service import SyncService  # noqa: E402
from python.services.google_sheets_sync import GoogleSheetsSyncService  # noqa: E402
from python.utils.config_loader import get_config  # noqa: E402


def main() -> int:
    print("=" * 70)
    print("AgenteBeneficios — Sincronização da Base de Conhecimento")
    print("=" * 70)

    cfg = get_config()
    try:
        if cfg.get("google_sheets.enabled", False) is True:
            result = GoogleSheetsSyncService().sync_once()
            print(f"\nStatus                  : {result.get('status')}")
            print(f"Registros               : {result.get('records', 'sem alteração')}")
            print(f"Adicionados             : {len(result.get('added', []))}")
            print(f"Alterados               : {len(result.get('changed', []))}")
            print(f"Removidos               : {len(result.get('removed', []))}")
            print(f"Tempo                    : {result.get('duration_ms', 0)} ms")
            if result.get("ok") is False:
                print("\nNova versão não publicada; a última base válida permanece ativa.")
                return 1
            print("\nSincronização Google Sheets concluída.")
            return 0
        report = SyncService().run()
    except Exception as exc:
        print(f"\n[ERRO FATAL] Não foi possível sincronizar: {exc}")
        return 1

    print(f"\nLinhas lidas na planilha : {report['total_rows']}")
    print(f"Linhas válidas           : {report['valid_rows']}")
    print(f"Itens gravados na base   : {report['items_written_to_base']}")
    print(f"Erros                    : {report['errors']}")
    print(f"Avisos                   : {report['warnings']}")
    print(f"Backend vetorial usado   : {report['vector_backend_used']}")

    if report["issues"]:
        print("\nInconsistências encontradas:")
        for issue in report["issues"]:
            row = f"linha {issue['row']}" if issue["row"] else "geral"
            print(f"  [{issue['severity'].upper():7}] ({row}) {issue['rule']}: {issue['message']}")
    else:
        print("\nNenhuma inconsistência encontrada.")

    print(f"\nRelatório completo salvo em: config/settings.json -> paths.sync_report_file")
    print("Sincronização concluída." if report["errors"] == 0 else "Sincronização concluída COM ERROS (linhas inválidas foram excluídas da base).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
