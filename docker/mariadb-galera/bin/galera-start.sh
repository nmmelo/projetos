#!/bin/bash
# =============================================================================
# Entrypoint dos nós Galera (montado em /galera, só leitura). Decide como o nó arranca e depois chama o
# entrypoint da imagem oficial (docker-entrypoint.sh), que trata da 1.ª inicialização e arranca o mariadbd.
#
#   pedido do recover.sh (ficheiro galera-bootstrap em data/)   → cria o cluster a partir deste nó
#   data/ vazia: nó 1 sem outros nós ativos                     → cria um cluster novo
#                outros nós                                     → junta-se e recebe uma cópia completa (SST)
#   dados sem grastate.dat (importados de uma MariaDB sozinha): nó 1 sem outros ativos → cria o cluster com eles
#   safe_to_bootstrap: 1 (foi o último a parar com fecho limpo) e nenhum outro nó ativo → cria o cluster
#   gvwstate.dat (paragem sem fecho limpo)                      → espera pelos outros (pc.recovery)
#   restantes casos                                            → junta-se ao cluster
# "Outro nó ativo" = responde na porta SQL (3306): só acontece quando já faz parte de um cluster a funcionar.
# Um nó que não encontra o cluster termina e o Docker volta a arrancá-lo (restart: always).
# =============================================================================
set -uo pipefail
DATADIR="${GALERA_DATADIR:-/var/lib/mysql}"
NODE="${GALERA_NODE_ID:?falta GALERA_NODE_ID}"
PORT="${GALERA_PEER_PORT:-3306}"
TRIES="${GALERA_PEER_TRIES:-3}"
read -r -a PEERS <<< "${GALERA_PEERS:-}"
log() { echo "galera-start[nó $NODE]: $*" >&2; }

peer_running() { # mostra o IP do primeiro outro nó que aceita ligações SQL
  local try ip
  for ((try = 1; try <= TRIES; try++)); do
    for ip in "${PEERS[@]}"; do
      if timeout 2 bash -c "exec 3<>/dev/tcp/$ip/$PORT" 2>/dev/null; then echo "$ip"; return 0; fi
    done
    [ "$try" -lt "$TRIES" ] && sleep "${GALERA_PEER_SLEEP:-2}"
  done
  return 1
}

EXTRA=()
bootstrap_if_alone() {
  local ip
  if ip="$(peer_running)"; then
    log "$1, mas o nó $ip já está ativo: junta-se ao cluster."
  else
    log "$1 e nenhum outro nó ativo: cria o cluster (--wsrep-new-cluster)."
    EXTRA+=(--wsrep-new-cluster)
  fi
}

GRA="$DATADIR/grastate.dat"
if [ -f "$DATADIR/galera-bootstrap" ]; then
  rm -f "$DATADIR/galera-bootstrap"
  [ -f "$GRA" ] && sed -i 's/^safe_to_bootstrap:.*/safe_to_bootstrap: 1/' "$GRA"
  log "pedido do recover.sh: cria o cluster a partir deste nó (--wsrep-new-cluster)."
  EXTRA+=(--wsrep-new-cluster)
elif [ ! -d "$DATADIR/mysql" ]; then
  if [ "$NODE" = "1" ]; then bootstrap_if_alone "data/ vazia (cluster novo)"
  else log "data/ vazia: junta-se ao cluster e recebe uma cópia completa (SST)."; fi
elif [ ! -f "$GRA" ]; then
  if [ "$NODE" = "1" ]; then bootstrap_if_alone "dados sem grastate.dat (importados)"
  else log "dados sem grastate.dat: junta-se ao cluster (são substituídos por uma cópia completa)."; fi
elif grep -Eq '^safe_to_bootstrap:[[:space:]]*1' "$GRA" && [ ! -f "$DATADIR/gvwstate.dat" ]; then
  bootstrap_if_alone "foi o último nó a parar (safe_to_bootstrap: 1)"
elif [ -f "$DATADIR/gvwstate.dat" ]; then
  log "parou sem fecho limpo: espera pelos outros nós para refazer o cluster (pc.recovery). Se não voltar: scripts/recover.sh"
else
  log "junta-se ao cluster."
fi

# Agente para o HAProxy (porta 9200, só na rede interna): "up" quando o nó está Synced.
if [ -z "${GALERA_NO_AGENT:-}" ]; then
  if command -v socat >/dev/null 2>&1; then
    socat TCP-LISTEN:9200,reuseaddr,fork EXEC:/galera/galera-agent.sh >/dev/null 2>&1 &
  else
    log "socat não encontrado: o HAProxy só verifica se a porta 3306 responde."
  fi
fi

exec "${GALERA_ENTRYPOINT:-docker-entrypoint.sh}" "$@" "${EXTRA[@]}"
