#!/bin/bash
# =============================================================================
# Reinicia um nó de cada vez (galera3, galera2, galera1) e espera que cada um volte a Synced antes do seguinte.
# Para aplicar alterações em conf/ ou no .env (ex.: MARIADB_VERSION=11.4.x mais recente): o cluster continua a
# responder durante todo o processo.
#   bash rolling-restart.sh [--pull]   --pull descarrega antes a imagem da versão do .env
# =============================================================================
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root
case "${1:-}" in --pull) compose pull galera1 || die "falhou o pull da imagem." ;; -h|--help) sed -n '3,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;; '') ;; *) die "opção desconhecida: $1" ;; esac

for n in "${NODES[@]}"; do
  [ "$(node_state "$n")" = "4" ] || die "galera$n não está Synced: resolva primeiro (status.sh). Nada foi reiniciado."
done
for n in 3 2 1; do
  echo "› galera$n: a recriar/reiniciar…"
  compose up -d --no-deps --force-recreate "galera$n" || die "falhou galera$n."
  wait_synced "$n" 1800 || die "galera$n não voltou a Synced: docker logs $(node_container "$n"). Os outros nós continuam ativos."
  echo "✔ galera$n Synced."
done
compose up -d --no-deps haproxy >/dev/null 2>&1 || true
echo "✔ Os três nós foram reiniciados, um de cada vez."
