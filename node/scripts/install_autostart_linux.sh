#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"

if ! command -v pm2 >/dev/null 2>&1; then
  echo "PM2 não encontrado. Instale com: npm install --global pm2" >&2
  exit 1
fi

cd "$project_root"
mkdir -p logs

pm2 start ecosystem.config.cjs --only agente-beneficios
pm2 save

echo
echo "O processo foi iniciado e salvo no PM2."
echo "Para completar a inicialização automática no Linux, execute:"
echo
pm2 startup
echo
echo "Copie e execute o comando com sudo exibido acima e depois rode:"
echo "  pm2 save"
