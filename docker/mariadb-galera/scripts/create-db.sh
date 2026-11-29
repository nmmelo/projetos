#!/bin/bash
# =============================================================================
# Cria uma base de dados e o utilizador com acesso a ela (utf8mb4). Corre no nó de escrita (o primeiro Synced
# de galera1, galera2, galera3) e o Galera replica para os outros.
#   bash create-db.sh <base_de_dados> <utilizador> [host] [--readonly] [--random]
#   bash create-db.sh --list
#
#   host        de onde o utilizador liga: um IP, uma rede com % (ex.: 192.0.2.%) ou % (qualquer).
#               O HAProxy passa o IP real do cliente (proxy protocol). Por omissão DEFAULT_USER_HOST do .env.
#   --readonly  só SELECT e SHOW VIEW (por omissão: todas as permissões nessa base de dados)
#   --random    gera uma password forte e mostra-a uma vez (por omissão pede-a duas vezes)
# Se o utilizador já existir, pergunta se muda a password; as permissões são sempre acrescentadas.
# =============================================================================
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root

if [ "${1:-}" = "--list" ]; then
  require_node 1 2 3
  echo "== Bases de dados"
  echo "SHOW DATABASES" | sql | grep -Ev '^(information_schema|performance_schema|sys|mysql)$' || true
  echo "== Utilizadores"
  echo "SELECT CONCAT(User, '@', Host) FROM mysql.user WHERE User NOT IN ('', 'mariadb.sys', 'healthcheck', 'mysql') ORDER BY User, Host" | sql
  exit 0
fi

DB=""; USER_NAME=""; HOST_PATTERN=""; READONLY=0; RANDOM_PW=0
for arg in "$@"; do
  case "$arg" in
    --readonly) READONLY=1 ;;
    --random) RANDOM_PW=1 ;;
    -h|--help) sed -n '3,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) die "opção desconhecida: $arg" ;;
    *) if [ -z "$DB" ]; then DB="$arg"; elif [ -z "$USER_NAME" ]; then USER_NAME="$arg"; elif [ -z "$HOST_PATTERN" ]; then HOST_PATTERN="$arg"; else die "argumento a mais: $arg"; fi ;;
  esac
done
[ -n "$DB" ] && [ -n "$USER_NAME" ] || die "uso: create-db.sh <base_de_dados> <utilizador> [host] [--readonly] [--random]"
HOST_PATTERN="${HOST_PATTERN:-${DEFAULT_USER_HOST:-}}"
[ -n "$HOST_PATTERN" ] || die "indique o host (ex.: 192.0.2.% ou %) ou DEFAULT_USER_HOST no .env."
[[ "$DB" =~ ^[A-Za-z0-9_]{1,64}$ ]] || die "nome da base de dados inválido (letras, números e _; até 64)."
[[ "$USER_NAME" =~ ^[A-Za-z0-9_.-]{1,80}$ ]] || die "nome de utilizador inválido (letras, números, _ . -; até 80)."
[[ "$HOST_PATTERN" =~ ^[A-Za-z0-9.%_:-]{1,255}$ ]] || die "host inválido."
case "$DB" in information_schema|performance_schema|sys|mysql) die "base de dados de sistema." ;; esac

require_node 1 2 3

EXISTS="$(printf "SELECT COUNT(*) FROM mysql.user WHERE User='%s' AND Host='%s'" "$(sql_quote "$USER_NAME")" "$(sql_quote "$HOST_PATTERN")" | sql)"
SET_PW=1
if [ "$EXISTS" != "0" ]; then
  read -r -p "O utilizador '$USER_NAME'@'$HOST_PATTERN' já existe. Mudar a password? [s/N] " answer < /dev/tty || answer=""
  [[ "$answer" =~ ^[sS]$ ]] || SET_PW=0
fi

PASSWORD=""
if [ "$SET_PW" -eq 1 ]; then
  if [ "$RANDOM_PW" -eq 1 ]; then
    PASSWORD="$(openssl rand -base64 33 2>/dev/null | tr -dc 'A-Za-z0-9' | head -c 24 || true)"
    [ "${#PASSWORD}" -ge 20 ] || PASSWORD="$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24)"
  else
    while :; do
      read -r -s -p "Password para '$USER_NAME' (mín. 12): " PASSWORD < /dev/tty; echo
      read -r -s -p "Repetir: " again < /dev/tty; echo
      [ "$PASSWORD" = "$again" ] || { echo "As passwords não coincidem."; continue; }
      [ "${#PASSWORD}" -ge 12 ] || { echo "Tem de ter pelo menos 12 caracteres."; continue; }
      break
    done
  fi
fi

QU="$(sql_quote "$USER_NAME")"; QH="$(sql_quote "$HOST_PATTERN")"
PRIVS="ALL PRIVILEGES"; [ "$READONLY" -eq 1 ] && PRIVS="SELECT, SHOW VIEW"
{
  echo "CREATE DATABASE IF NOT EXISTS \`$DB\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
  if [ "$EXISTS" = "0" ]; then
    echo "CREATE USER '$QU'@'$QH' IDENTIFIED BY '$(sql_quote "$PASSWORD")';"
  elif [ "$SET_PW" -eq 1 ]; then
    echo "ALTER USER '$QU'@'$QH' IDENTIFIED BY '$(sql_quote "$PASSWORD")';"
  fi
  echo "GRANT $PRIVS ON \`$DB\`.* TO '$QU'@'$QH';"
  echo "FLUSH PRIVILEGES;"
} | sql

echo "✔ Base de dados '$DB' e utilizador '$USER_NAME'@'$HOST_PATTERN' ($([ "$READONLY" -eq 1 ] && echo 'só leitura' || echo 'todas as permissões')), criados no nó galera$NODE."
[ "$RANDOM_PW" -eq 1 ] && [ -n "$PASSWORD" ] && echo "  Password (guarde-a agora, não volta a ser mostrada): $PASSWORD"
echo "  Ligação (escrita): mariadb -h <IP da máquina> -P ${WRITE_PORT:-3306} -u $USER_NAME -p $DB"
echo "  Só leitura:        porta ${READ_PORT:-3307}"
