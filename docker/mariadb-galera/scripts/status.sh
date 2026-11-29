#!/bin/bash
# =============================================================================
# Estado do cluster.
#   bash status.sh            nós (container, saúde, cluster, tamanho, estado), grastate.dat e portas do HAProxy
#   bash status.sh --schema   também as tabelas que não são InnoDB ou não têm chave primária (o Galera precisa das duas)
# Sai com código 1 se o cluster não estiver completo (3 nós Synced num componente Primary).
# =============================================================================
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root
SCHEMA=0
case "${1:-}" in --schema) SCHEMA=1 ;; -h|--help) sed -n '3,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;; '') ;; *) die "opção desconhecida: $1" ;; esac

# (os títulos com acentos levam mais um espaço: printf conta bytes)
printf '%-9s %-12s %-10s %-11s %-9s %-6s %-14s %-12s %s\n' "Nó" "Container" "Estado" "Saúde" "Cluster" "Nós" "wsrep" "Commit" "grastate (seqno/safe)"
SYNCED=0
for n in "${NODES[@]}"; do
  c="$(node_container "$n")"
  st="$("$DOCKER" inspect -f '{{.State.Status}}' "$c" 2>/dev/null || echo "inexistente")"
  hl="$("$DOCKER" inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' "$c" 2>/dev/null || echo "-")"
  declare -A W=()
  if node_running "$n"; then
    while IFS=$'\t' read -r k v; do W["$k"]="$v"; done < <(echo "SHOW GLOBAL STATUS WHERE Variable_name IN ('wsrep_cluster_status','wsrep_cluster_size','wsrep_local_state_comment','wsrep_last_committed','wsrep_local_state')" | node_sql "$n" 2>/dev/null)
  fi
  gra="$BASE_DIR/node$n/data/grastate.dat"
  gs="-"
  [ -f "$gra" ] && gs="$(awk -F': *' '/^seqno/{s=$2} /^safe_to_bootstrap/{b=$2} END{print s "/" b}' "$gra")"
  printf '%-8s %-12s %-10s %-10s %-9s %-5s %-14s %-12s %s\n' "galera$n" "$c" "$st" "$hl" \
    "${W[wsrep_cluster_status]:--}" "${W[wsrep_cluster_size]:--}" "${W[wsrep_local_state_comment]:--}" "${W[wsrep_last_committed]:--}" "$gs"
  [ "${W[wsrep_local_state]:-}" = "4" ] && [ "${W[wsrep_cluster_status]:-}" = "Primary" ] && SYNCED=$((SYNCED + 1))
  unset W
done

echo
for p in "${WRITE_PORT:-3306}:escrita" "${READ_PORT:-3307}:leitura" "${HAPROXY_STATS_PORT:-8404}:estado"; do
  port="${p%%:*}"; what="${p#*:}"
  if timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null; then echo "HAProxy porta $port ($what): responde"
  else echo "HAProxy porta $port ($what): NÃO responde (a de estado só responde no endereço HAPROXY_STATS_BIND)"; fi
done

if [ "$SCHEMA" -eq 1 ]; then
  echo
  if NODE="$(pick_node 3 2 1)"; then
    echo "== Tabelas que não são InnoDB ou sem chave primária (nó galera$NODE)"
    out="$(node_sql "$NODE" <<'EOSQL'
SELECT CONCAT(t.TABLE_SCHEMA, '.', t.TABLE_NAME, '  motor=', IFNULL(t.ENGINE, '?'),
              IF(k.TABLE_NAME IS NULL, '  SEM CHAVE PRIMÁRIA', ''))
FROM information_schema.TABLES t
LEFT JOIN information_schema.TABLE_CONSTRAINTS k
  ON k.TABLE_SCHEMA = t.TABLE_SCHEMA AND k.TABLE_NAME = t.TABLE_NAME AND k.CONSTRAINT_TYPE = 'PRIMARY KEY'
WHERE t.TABLE_TYPE = 'BASE TABLE'
  AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')
  AND (t.ENGINE <> 'InnoDB' OR k.TABLE_NAME IS NULL)
ORDER BY 1;
EOSQL
)"
    if [ -n "$out" ]; then echo "$out"; else echo "nenhuma (todas InnoDB com chave primária)"; fi
  else
    echo "== Esquema: nenhum nó Synced para consultar."
  fi
fi

echo
if [ "$SYNCED" -eq 3 ]; then echo "✔ Cluster completo: 3 nós Synced (Primary)."; exit 0; fi
echo "⚠ Só $SYNCED de 3 nós Synced. Logs: docker logs ${CLUSTER}1 (2, 3). Depois de uma falha de energia: bash $BASE_DIR/scripts/recover.sh"
exit 1
