#!/bin/bash
# Funções comuns aos scripts (carregado por backup.sh, create-db.sh e restore.sh).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_DIR="$(dirname "$SCRIPT_DIR")"
if [ -f "$BASE_DIR/.env" ]; then
  # Só as linhas VAR=valor (sem executar nada do ficheiro).
  while IFS='=' read -r key value; do
    case "$key" in ''|\#*) continue ;; esac
    [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] || continue
    value="${value%$'\r'}"; value="${value#\"}"; value="${value%\"}"
    [ -z "${!key+x}" ] && export "$key=$value"
  done < "$BASE_DIR/.env"
fi
CONTAINER="${CONTAINER_NAME:-mariadb}"
if [ -z "${DOCKER:-}" ]; then
  DOCKER="$(command -v docker 2>/dev/null || true)"
  [ -n "$DOCKER" ] || DOCKER=/usr/local/bin/docker
fi

die() { echo "ERRO: $*" >&2; exit 1; }

require_root() { [ "$(id -u)" -eq 0 ] || die "corra como root (sudo -i ou o Agendador de tarefas como root)."; }

# O container está a correr e a MariaDB responde (root pelo socket, dentro do container)?
require_container() {
  local state
  state="$("$DOCKER" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)"
  [ "$state" = "true" ] || die "o container '$CONTAINER' não está a correr (docker ps -a)."
  # mariadb-admin ping responde "vivo" mesmo com acesso negado: aqui é preciso entrar como root.
  echo "SELECT 1" | "$DOCKER" exec -i "$CONTAINER" mariadb -uroot --batch --skip-column-names >/dev/null 2>&1 \
    || die "a MariaDB no container '$CONTAINER' não aceita o root pelo socket (ver README: Problemas)."
}

# SQL lido da entrada (não aparece na lista de processos).
sql() { "$DOCKER" exec -i "$CONTAINER" mariadb -uroot --batch --skip-column-names "$@"; }

# Texto seguro dentro de '...' em SQL.
sql_quote() { local v="${1//\\/\\\\}"; printf '%s' "${v//\'/\'\'}"; }
