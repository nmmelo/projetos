#!/bin/bash
# =============================================================================
# Volta a arrancar o cluster quando nenhum nó está Primary (ex.: falha de energia e o pc.recovery não chegou).
#   bash recover.sh [--yes]
#
# 1. Confirma que nenhum nó está Synced num cluster Primary (se estiver, não há nada a recuperar).
# 2. Para os três nós.
# 3. Lê a última transação de cada nó (grastate.dat; se for -1, corre mariadbd --wsrep-recover).
# 4. Escolhe o nó mais avançado (empate: o de número mais baixo), arranca-o a criar o cluster e depois os outros,
#    um de cada vez (recebem só o que falta ou uma cópia completa).
# =============================================================================
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root
YES=0
case "${1:-}" in --yes) YES=1 ;; -h|--help) sed -n '3,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;; '') ;; *) die "opção desconhecida: $1" ;; esac

for n in "${NODES[@]}"; do
  if [ "$(node_state "$n")" = "4" ]; then
    die "o nó galera$n está Synced: o cluster está a funcionar. Use status.sh; para um nó parado basta: docker start $(node_container "$n")"
  fi
done

confirm() { [ "$YES" -eq 1 ] && return 0; local a; read -r -p "$1 [s/N] " a < /dev/tty || a=""; [[ "$a" =~ ^[sS]$ ]]; }

confirm "Nenhum nó está Synced. Parar os três nós para escolher o mais avançado?" || die "cancelado."
compose stop galera1 galera2 galera3 >/dev/null 2>&1 || true

declare -A SEQ=()
for n in "${NODES[@]}"; do
  gra="$BASE_DIR/node$n/data/grastate.dat"
  seq="-1"
  [ -f "$gra" ] && seq="$(awk -F': *' '/^seqno/{print $2}' "$gra")"
  if [ "${seq:--1}" = "-1" ]; then
    echo "› galera$n: grastate.dat sem posição; a ler com --wsrep-recover…"
    pos="$(compose run --rm --no-deps -T --entrypoint mariadbd "galera$n" --user=mysql --wsrep-recover 2>&1 \
      | grep -o 'Recovered position: [^ ]*' | tail -n1 | sed 's/^Recovered position: [^:]*://; s/,.*//')"
    seq="${pos:--1}"
  fi
  [[ "$seq" =~ ^-?[0-9]+$ ]] || seq="-1"
  SEQ[$n]="$seq"
done

BEST=""
printf '%-8s %s\n' "Nó" "Última transação (seqno)"
for n in "${NODES[@]}"; do
  printf '%-8s %s\n' "galera$n" "${SEQ[$n]}"
  if [ -z "$BEST" ] || [ "${SEQ[$n]}" -gt "${SEQ[$BEST]}" ]; then BEST="$n"; fi
done
[ "${SEQ[$BEST]}" != "-1" ] || die "nenhum nó tem posição conhecida: ver docker logs $(node_container 1) e o README (Problemas)."

confirm "Criar o cluster a partir de galera$BEST (seqno ${SEQ[$BEST]}) e depois juntar os outros?" || die "cancelado."
touch "$BASE_DIR/node$BEST/data/galera-bootstrap"
compose up -d --no-deps "galera$BEST" || die "não foi possível arrancar galera$BEST."
echo "› À espera que galera$BEST fique Synced…"
wait_synced "$BEST" 600 || die "galera$BEST não ficou Synced: docker logs $(node_container "$BEST")"
echo "✔ galera$BEST Synced."
for n in "${NODES[@]}"; do
  [ "$n" = "$BEST" ] && continue
  compose up -d --no-deps "galera$n" || die "não foi possível arrancar galera$n."
  echo "› À espera que galera$n fique Synced…"
  wait_synced "$n" 1800 || die "galera$n não ficou Synced: docker logs $(node_container "$n")"
  echo "✔ galera$n Synced."
done
compose up -d --no-deps haproxy >/dev/null 2>&1 || true
echo "✔ Cluster recuperado a partir de galera$BEST."
