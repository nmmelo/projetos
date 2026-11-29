#!/bin/bash
# Funções comuns aos scripts (carregado por status.sh, backup.sh, create-db.sh, restore.sh, recover.sh e
# rolling-restart.sh).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_DIR="$(dirname "$SCRIPT_DIR")"
if [ -f "$BASE_DIR/.env" ]; then
  # Só as linhas VAR=valor (sem executar nada do ficheiro).
  while IFS='=' read -r key value; do
    case "$key" in ''|\#*) continue ;; esac
    [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] || continue
    value="${value%$'\r'}"
    case "$value" in \"*\") value="${value#\"}"; value="${value%\"}" ;; \'*\') value="${value#\'}"; value="${value%\'}" ;; esac
    [ -z "${!key+x}" ] && export "$key=$value"
  done < "$BASE_DIR/.env"
fi
CLUSTER="${CLUSTER_NAME:-galera}"
NODES=(1 2 3)
if [ -z "${DOCKER:-}" ]; then
  DOCKER="$(command -v docker 2>/dev/null || true)"
  [ -n "$DOCKER" ] || DOCKER=/usr/local/bin/docker
fi

die() { echo "ERRO: $*" >&2; exit 1; }

require_root() { [ "$(id -u)" -eq 0 ] || die "corra como root (sudo -i ou o Agendador de tarefas como root)."; }

compose() {
  if "$DOCKER" compose version >/dev/null 2>&1; then "$DOCKER" compose --project-directory "$BASE_DIR" "$@"
  elif command -v docker-compose >/dev/null 2>&1; then (cd "$BASE_DIR" && docker-compose "$@")
  else die "Docker Compose não encontrado."; fi
}

node_container() { echo "${CLUSTER}$1"; }
node_running() { [ "$("$DOCKER" inspect -f '{{.State.Running}}' "$(node_container "$1")" 2>/dev/null)" = "true" ]; }
# SQL lido da entrada (não aparece na lista de processos), como root pelo socket dentro do container.
node_sql() { local n="$1"; shift; "$DOCKER" exec -i "$(node_container "$n")" mariadb -uroot --batch --skip-column-names "$@"; }
# wsrep_local_state do nó (4 = Synced) ou vazio se não responder.
node_state() {
  node_running "$1" || return 0
  echo "SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='WSREP_LOCAL_STATE'" \
    | node_sql "$1" 2>/dev/null || true
}
# pick_node 1 2 3 → o primeiro nó Synced, por esta ordem.
pick_node() { local n; for n in "$@"; do [ "$(node_state "$n")" = "4" ] && { echo "$n"; return 0; }; done; return 1; }
# Escolhe o nó onde os scripts trabalham: NODE e CONTAINER.
require_node() {
  if ! NODE="$(pick_node "$@")"; then
    # Nó a correr mas sem root pelo socket (cluster criado antes desta correção): corrigir num nó replica para todos.
    local n
    for n in "$@"; do
      node_running "$n" || continue
      echo "SELECT 1" | node_sql "$n" >/dev/null 2>&1 && continue
      fix_root_socket "$(node_container "$n")" && break
    done
  fi
  NODE="${NODE:-}"; [ -n "$NODE" ] || NODE="$(pick_node "$@")" || die "nenhum nó Synced (ver: bash $BASE_DIR/scripts/status.sh). O root entra pelo socket?"
  CONTAINER="$(node_container "$NODE")"
}
sql() { node_sql "$NODE" "$@"; }

# Espera até o nó ficar Synced (healthcheck). wait_synced <nó> [segundos]
wait_synced() {
  local n="$1" limit="${2:-900}" waited=0
  while [ "$waited" -lt "$limit" ]; do
    [ "$(node_state "$n")" = "4" ] && return 0
    sleep 5; waited=$((waited + 5))
  done
  return 1
}

# Base de dados criada antes de o root entrar pelo socket: pede a password do root UMA vez e acrescenta o socket
# (a password mantém-se). Só com terminal; no Agendador de tarefas falha com a mensagem habitual.
fix_root_socket() { # fix_root_socket <container>
  { : < /dev/tty; } 2>/dev/null || return 1
  local pw q
  echo "O root da MariaDB no container '$1' ainda não entra pelo socket (base de dados criada antes desta correção)." >&2
  read -r -s -p "Password do root da MariaDB (a escolhida no setup) para corrigir agora; vazio = cancelar: " pw < /dev/tty || return 1
  echo >&2
  [ -n "$pw" ] || return 1
  q="${pw//\\/\\\\}"; q="${q//\'/\'\'}"
  if echo "ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('$q') OR unix_socket; FLUSH PRIVILEGES;" \
      | MYSQL_PWD="$pw" "$DOCKER" exec -i -e MYSQL_PWD "$1" mariadb -uroot --batch >/dev/null 2>&1; then
    echo "✔ root@localhost passa a entrar também pelo socket (a password mantém-se)." >&2
    return 0
  fi
  echo "Password errada (ou o root@localhost não existe): nada foi alterado." >&2
  return 1
}

# Texto seguro dentro de '...' em SQL.
sql_quote() { local v="${1//\\/\\\\}"; printf '%s' "${v//\'/\'\'}"; }
