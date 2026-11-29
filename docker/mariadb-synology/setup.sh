#!/bin/bash
# =============================================================================
# MariaDB para Synology (Container Manager) — setup
#
# Prepara tudo numa pasta escolhida na 1.ª execução (fica guardada em ~/.config/mariadb-synology.conf e no .env):
#   docker-compose.yml   serviço MariaDB com reinício automático e acesso remoto
#   .env                 versão, porta, fuso horário e as passwords só em hash
#   conf/custom.cnf      configuração (montada em /etc/mysql/conf.d)
#   data/                dados (montada em /var/lib/mysql) — fica fora do container
#   init/00-root.sh      root com password (hash) e socket (só no 1.º arranque)
#   init/01-admin.sh     cria o utilizador administrador remoto (só no 1.º arranque)
#   backup/              cópias feitas pelo scripts/backup.sh
#   scripts/backup.sh    backup para o Agendador de tarefas do DSM
#   scripts/create-db.sh cria uma base de dados e o seu utilizador
#   scripts/restore.sh   repõe uma cópia
#
# Uso (como root: sudo -i):
#   bash setup.sh                 assistente (pergunta tudo) e arranca o container
#   bash setup.sh --dir /caminho/para/mariadb   (propõe esta pasta em vez da guardada)
#   bash setup.sh --no-start      prepara sem arrancar
#   bash setup.sh --export DIR    só escreve os ficheiros do projeto (sem .env), sem perguntas
#
# Licença: Apache 2.0 (ver LICENSE e NOTICE na raiz do repositório)
# =============================================================================
set -euo pipefail

SETUP_VERSION="1.0"
BASE_DIR=""
# Onde fica guardada a pasta escolhida (as outras configurações ficam no .env dessa pasta).
SETUP_CONF="${MARIADB_SYNOLOGY_CONF:-${HOME:-/root}/.config/mariadb-synology.conf}"
START=1
EXPORT_DIR=""

# --- Cores e mensagens --------------------------------------------------------
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B=""; G=""; Y=""; R=""; C=""; N=""; fi
info() { printf '%s\n' "${C}›${N} $*"; }
ok()   { printf '%s\n' "${G}✔${N} $*"; }
warn() { printf '%s\n' "${Y}⚠${N} $*" >&2; }
die()  { printf '%s\n' "${R}✖${N} $*" >&2; exit 1; }

usage() { sed -n '16,20p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; }

# --- Ficheiros do projeto -----------------------------------------------------
write_compose() {
cat <<'EOF'
# MariaDB — gerado pelo setup.sh. As variáveis vêm do .env (na mesma pasta).
# Pastas relativas à pasta do projeto (onde está este ficheiro).
services:
  mariadb:
    image: mariadb:${MARIADB_VERSION:-11.4}
    container_name: ${CONTAINER_NAME:-mariadb}
    restart: always                       # arranca sozinho (DSM, Docker ou falha)
    ports:
      - "${MARIADB_PORT:-3306}:3306"      # acesso remoto (rede local/VPN)
    environment:
      TZ: ${TZ:-Europe/Lisbon}
      # O root é criado pelo init/00-root.sh (password em hash + socket); sem password só durante a 1.ª inicialização.
      MARIADB_ALLOW_EMPTY_ROOT_PASSWORD: "1"
      ROOT_PASSWORD_HASH: ${MARIADB_ROOT_PASSWORD_HASH:?falta MARIADB_ROOT_PASSWORD_HASH no .env}
      MARIADB_ROOT_HOST: localhost        # root só dentro do container
      MARIADB_ADMIN_USER: ${MARIADB_ADMIN_USER:-}
      MARIADB_ADMIN_HOST: ${MARIADB_ADMIN_HOST:-}
      MARIADB_ADMIN_PASSWORD_HASH: ${MARIADB_ADMIN_PASSWORD_HASH:-}
      MARIADB_AUTO_UPGRADE: "1"           # atualiza as tabelas de sistema ao mudar de versão
      MARIADB_MYSQL_LOCALHOST_USER: "1"   # utilizador local para o healthcheck
    volumes:
      - ./data:/var/lib/mysql
      - ./conf:/etc/mysql/conf.d:ro
      - ./init:/docker-entrypoint-initdb.d:ro
    healthcheck:
      test: ["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"]
      interval: 30s
      timeout: 10s
      retries: 5
      start_period: 60s
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
EOF
}

write_cnf() {
cat <<'EOF'
# Configuração da MariaDB (montada em /etc/mysql/conf.d, só leitura).
# Depois de alterar: docker restart mariadb
[mysqld]
bind-address            = 0.0.0.0
port                    = 3306
character-set-server    = utf8mb4
collation-server        = utf8mb4_unicode_ci
# A partir da 11.2 o cliente utf8mb4 usa utf8mb4_uca1400_ai_ci (character_set_collations); sem isto há
# "Illegal mix of collations" entre a ligação e as vistas de sistema (ex.: mariadb-dump --system=users).
character_set_collations = utf8mb4=utf8mb4_unicode_ci
skip-name-resolve       = ON
max_connections         = 200
innodb_buffer_pool_size = 256M
innodb_log_file_size    = 128M
max_allowed_packet      = 64M
# Registo de consultas lentas (dentro de data/, ver com: docker exec mariadb tail /var/lib/mysql/slow.log)
slow_query_log          = ON
slow_query_log_file     = /var/lib/mysql/slow.log
long_query_time         = 2

[client]
default-character-set   = utf8mb4
EOF
}

write_init_root() {
cat <<'EOF'
#!/bin/bash
# root@localhost com password (hash do .env) E socket. A imagem oficial cria o root só com password
# (mariadb-install-db --auth-root-authentication-method=normal); os scripts, o healthcheck e o agente entram pelo socket.
# Corre só na 1.ª inicialização (data/ vazia). NÃO pode ser executável (chmod 644): o entrypoint carrega-o e
# docker_process_sql liga-se como root sem password (ainda não tem nenhuma nesta fase).
if [ -z "${ROOT_PASSWORD_HASH:-}" ]; then
  echo "init: falta ROOT_PASSWORD_HASH (MARIADB_ROOT_PASSWORD_HASH no .env)." >&2
  exit 1
fi
docker_process_sql --database=mysql <<-EOSQL
  SET @@SESSION.SQL_LOG_BIN=0;
  ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING '${ROOT_PASSWORD_HASH}' OR unix_socket;
  FLUSH PRIVILEGES;
EOSQL
echo "init: root@localhost com password (hash) e socket."
EOF
}

write_init() {
cat <<'EOF'
#!/bin/bash
# Cria o utilizador administrador remoto. Corre só quando data/ está vazio (primeiro arranque).
# NÃO pode ser executável (chmod 644): assim o entrypoint carrega-o e a função docker_process_sql
# fica disponível (liga-se como root dentro do container, sem password em claro).
if [ -z "${MARIADB_ADMIN_USER:-}" ] || [ -z "${MARIADB_ADMIN_HOST:-}" ] || [ -z "${MARIADB_ADMIN_PASSWORD_HASH:-}" ]; then
  echo "init: sem MARIADB_ADMIN_* no .env; utilizador administrador não criado."
else
  docker_process_sql --database=mysql <<-EOSQL
    CREATE USER IF NOT EXISTS '${MARIADB_ADMIN_USER}'@'${MARIADB_ADMIN_HOST}'
      IDENTIFIED BY PASSWORD '${MARIADB_ADMIN_PASSWORD_HASH}';
    GRANT ALL PRIVILEGES ON *.* TO '${MARIADB_ADMIN_USER}'@'${MARIADB_ADMIN_HOST}' WITH GRANT OPTION;
    FLUSH PRIVILEGES;
EOSQL
  echo "init: utilizador '${MARIADB_ADMIN_USER}'@'${MARIADB_ADMIN_HOST}' criado."
fi
EOF
}

write_common() {
cat <<'EOF'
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
  echo "SELECT 1" | "$DOCKER" exec -i "$CONTAINER" mariadb -uroot --batch --skip-column-names >/dev/null 2>&1 && return 0
  fix_root_socket "$CONTAINER" \
    && echo "SELECT 1" | "$DOCKER" exec -i "$CONTAINER" mariadb -uroot --batch --skip-column-names >/dev/null 2>&1 \
    || die "a MariaDB no container '$CONTAINER' não aceita o root pelo socket (ver README: Problemas)."
}

# SQL lido da entrada (não aparece na lista de processos).
sql() { "$DOCKER" exec -i "$CONTAINER" mariadb -uroot --batch --skip-column-names "$@"; }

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
EOF
}

write_backup() {
cat <<'EOF'
#!/bin/bash
# =============================================================================
# Backup da MariaDB — para o Agendador de tarefas do DSM (utilizador root).
#   bash <pasta>/scripts/backup.sh [--db NOME] [--keep DIAS] [--dry-run]
#
# Cria backup/AAAA-MM-DD_HHMM/ com:
#   <base>.sql.gz   cada base de dados (mariadb-dump --single-transaction, rotinas, eventos e triggers)
#   users.sql.gz    utilizadores e permissões (mariadb-dump --system=users)
#   SHA256SUMS      somas de verificação
# Apaga as pastas com mais de BACKUP_RETENTION_DAYS dias (14 por omissão) só depois de um backup sem erros.
# Sai com código 1 se algo falhar (o DSM pode enviar email: "Enviar detalhes da execução… só quando o
# script terminar de forma anormal").
# =============================================================================
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

KEEP="${BACKUP_RETENTION_DAYS:-14}"
DEST="${BACKUP_DIR:-$BASE_DIR/backup}"
ONLY=""
DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --db) ONLY="${2:-}"; shift 2 ;;
    --keep) KEEP="${2:-}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "opção desconhecida: $1" ;;
  esac
done
[[ "$KEEP" =~ ^[0-9]+$ ]] || die "--keep tem de ser um número de dias."
require_root

mkdir -p "$DEST" && chmod 700 "$DEST" || die "não foi possível criar $DEST."
LOG="$DEST/backup.log"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

# Uma execução de cada vez.
exec 9>"$DEST/.backup.lock"
flock -n 9 || die "já está a correr outro backup."

require_container

mapfile -t DBS < <(echo "SHOW DATABASES" | sql | grep -Ev '^(information_schema|performance_schema|sys|mysql)$')
if [ -n "$ONLY" ]; then
  printf '%s\n' "${DBS[@]}" | grep -qx -- "$ONLY" || die "a base de dados '$ONLY' não existe."
  DBS=("$ONLY")
fi

STAMP="$(date +%F_%H%M)"
DIR="$DEST/$STAMP"
log "Backup $STAMP: ${#DBS[@]} base(s) de dados (${DBS[*]:-nenhuma}) → $DIR"
if [ "$DRY" -eq 1 ]; then
  log "Simulação (--dry-run): nada foi escrito."
  exit 0
fi
mkdir -p "$DIR" && chmod 700 "$DIR" || die "não foi possível criar $DIR."

FAILED=0
dump() { # dump <ficheiro> <argumentos do mariadb-dump...>
  local file="$1"; shift
  "$DOCKER" exec "$CONTAINER" mariadb-dump -uroot --single-transaction --quick --hex-blob "$@" \
    | gzip -c > "$DIR/$file.part"
  local codes=("${PIPESTATUS[@]}")
  if [ "${codes[0]}" -ne 0 ] || [ "${codes[1]}" -ne 0 ] || ! gzip -t "$DIR/$file.part" 2>/dev/null; then
    rm -f "$DIR/$file.part"; log "FALHOU: $file"; FAILED=1; return 1
  fi
  mv "$DIR/$file.part" "$DIR/$file"
  log "ok: $file ($(du -h "$DIR/$file" | cut -f1))"
}

for db in "${DBS[@]}"; do
  dump "$db.sql.gz" --routines --events --triggers --databases "$db"
done
[ -z "$ONLY" ] && dump "users.sql.gz" --system=users

( cd "$DIR" && sha256sum -- *.sql.gz > SHA256SUMS 2>/dev/null ) || true
chmod 600 "$DIR"/* 2>/dev/null || true

if [ "$FAILED" -ne 0 ]; then
  log "Backup $STAMP com ERROS: as cópias antigas não foram apagadas."
  exit 1
fi

# Retenção: só pastas com o formato das cópias e só depois de um backup sem erros.
if [ "$KEEP" -gt 0 ]; then
  while IFS= read -r old; do
    rm -rf -- "$old" && log "apagada (mais de $KEEP dias): $(basename "$old")"
  done < <(find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9]' -mtime +"$KEEP" ! -path "$DIR")
fi
log "Backup $STAMP terminado ($(du -sh "$DIR" | cut -f1))."
EOF
}

write_create_db() {
cat <<'EOF'
#!/bin/bash
# =============================================================================
# Cria uma base de dados e o utilizador com acesso a ela (utf8mb4).
#   bash create-db.sh <base_de_dados> <utilizador> [host] [--readonly] [--random]
#   bash create-db.sh --list
#
#   host        de onde o utilizador liga: um IP, uma rede com % (ex.: 192.0.2.%) ou % (qualquer).
#               Por omissão DEFAULT_USER_HOST do .env.
#   --readonly  só SELECT e SHOW VIEW (por omissão: todas as permissões nessa base de dados)
#   --random    gera uma password forte e mostra-a uma vez (por omissão pede-a duas vezes)
# Se o utilizador já existir, pergunta se muda a password; as permissões são sempre acrescentadas.
# =============================================================================
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root

if [ "${1:-}" = "--list" ]; then
  require_container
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
    -h|--help) sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

require_container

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

echo "✔ Base de dados '$DB' e utilizador '$USER_NAME'@'$HOST_PATTERN' ($([ "$READONLY" -eq 1 ] && echo 'só leitura' || echo 'todas as permissões'))."
[ "$RANDOM_PW" -eq 1 ] && [ -n "$PASSWORD" ] && echo "  Password (guarde-a agora, não volta a ser mostrada): $PASSWORD"
echo "  Ligação: mariadb -h <IP do NAS> -P ${MARIADB_PORT:-3306} -u $USER_NAME -p $DB"
EOF
}

write_restore() {
cat <<'EOF'
#!/bin/bash
# =============================================================================
# Repõe uma cópia feita pelo backup.sh.
#   bash restore.sh backup/AAAA-MM-DD_HHMM/<base>.sql.gz   repõe essa base de dados (substitui as tabelas)
#   bash restore.sh backup/AAAA-MM-DD_HHMM/users.sql.gz     repõe utilizadores e permissões
# Pede confirmação: escreva o nome da base de dados (ou "users").
# =============================================================================
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root
FILE="${1:-}"
[ -n "$FILE" ] && [ -f "$FILE" ] || die "uso: restore.sh <ficheiro.sql.gz>"
gzip -t "$FILE" 2>/dev/null || die "o ficheiro não é um .gz válido."
SUMS="$(dirname "$FILE")/SHA256SUMS"
if [ -f "$SUMS" ]; then
  ( cd "$(dirname "$FILE")" && grep -- " $(basename "$FILE")\$" SHA256SUMS | sha256sum -c --quiet - ) || die "a soma SHA256 não confere."
fi
NAME="$(basename "$FILE" .sql.gz)"
require_container
read -r -p "Vai repor '$NAME' a partir de $FILE (substitui o que existe). Escreva '$NAME' para continuar: " answer < /dev/tty
[ "$answer" = "$NAME" ] || die "cancelado."
gunzip -c "$FILE" | sql
echo "✔ '$NAME' reposto."
EOF
}

write_env_example() {
cat <<'EOF'
# Copiar para .env (o setup.sh cria-o) — chmod 600. Passwords só em hash (mysql_native_password).
MARIADB_VERSION=11.4
MARIADB_PORT=3306
CONTAINER_NAME=mariadb
TZ=Europe/Lisbon
MARIADB_ROOT_PASSWORD_HASH=*<hash da password do root>
MARIADB_ADMIN_USER=<utilizador administrador>
MARIADB_ADMIN_HOST=<rede, ex.: 192.0.2.%>
MARIADB_ADMIN_PASSWORD_HASH=*<hash da password do administrador>
DEFAULT_USER_HOST=<rede, ex.: 192.0.2.%>
BACKUP_RETENTION_DAYS=14
EOF
}

# Escreve os ficheiros do projeto (sem .env) em $1.
write_project() {
  local dir="$1"
  mkdir -p "$dir/conf" "$dir/init" "$dir/scripts" "$dir/data" "$dir/backup"
  write_compose     > "$dir/docker-compose.yml"
  write_cnf         > "$dir/conf/custom.cnf"
  write_init_root   > "$dir/init/00-root.sh"
  write_init        > "$dir/init/01-admin.sh"
  write_common      > "$dir/scripts/common.sh"
  write_backup      > "$dir/scripts/backup.sh"
  write_create_db   > "$dir/scripts/create-db.sh"
  write_restore     > "$dir/scripts/restore.sh"
  write_env_example > "$dir/.env.example"
  chmod 755 "$dir/conf" "$dir/init" "$dir/scripts"
  chmod 644 "$dir/docker-compose.yml" "$dir/conf/custom.cnf" "$dir/init/00-root.sh" "$dir/init/01-admin.sh" "$dir/.env.example"  # .cnf não pode ser gravável por todos; init não executável
  chmod 750 "$dir/scripts/backup.sh" "$dir/scripts/create-db.sh" "$dir/scripts/restore.sh"
  chmod 640 "$dir/scripts/common.sh"
  chmod 700 "$dir/backup"
}

# --- Perguntas -----------------------------------------------------------------
ask() { # ask <pergunta> <omissão> → resposta
  local answer
  read -r -p "  $1${2:+ [$2]}: " answer < /dev/tty || true
  printf '%s' "${answer:-$2}"
}
ask_required() { local v="" i; for i in 1 2 3 4 5; do v="$(ask "$1" "")"; [ -n "$v" ] && { printf '%s' "$v"; return; }; done; die "sem resposta para: $1"; }
ask_password() { # ask_password <para quem> → password
  local p1 p2
  while :; do
    read -r -s -p "  Password do $1 (mín. 12): " p1 < /dev/tty; echo >&2
    read -r -s -p "  Repetir: " p2 < /dev/tty; echo >&2
    [ "$p1" = "$p2" ] || { warn "As passwords não coincidem."; continue; }
    [ "${#p1}" -ge 12 ] || { warn "Tem de ter pelo menos 12 caracteres."; continue; }
    printf '%s' "$p1"; return
  done
}
# Hash mysql_native_password: '*' + SHA1(SHA1(password)) em maiúsculas (a password vai pela entrada, não pelos argumentos).
password_hash() {
  if command -v openssl >/dev/null 2>&1; then
    printf '%s' "$1" | openssl sha1 -binary | openssl sha1 | awk '{print "*" toupper($NF)}'
  elif command -v python3 >/dev/null 2>&1; then
    printf '%s' "$1" | python3 -c 'import hashlib,sys;print("*"+hashlib.sha1(hashlib.sha1(sys.stdin.buffer.read()).digest()).hexdigest().upper())'
  else
    die "é preciso openssl ou python3 para gerar os hashes."
  fi
}

# Base de dados que já existia: o root tem de entrar pelo socket (scripts e healthcheck) e o administrador do .env
# tem de existir. Corrige com confirmação, usando a password atual do root uma única vez.
root_sql() { "$DOCKER" exec -i mariadb mariadb -uroot --batch --skip-column-names "$@"; }
env_value() { grep -E "^$1=" "$BASE_DIR/.env" 2>/dev/null | head -n1 | cut -d= -f2-; }
sql_text() { local v="${1//\\/\\\\}"; printf '%s' "${v//\'/\'\'}"; }
existing_checks() {
  if echo "SELECT 1" | root_sql >/dev/null 2>&1; then
    ok "O root entra pelo socket (scripts de backup e de criação de bases de dados funcionam)."
  else
    warn "O root desta base de dados não entra pelo socket: os scripts e o healthcheck precisam disso."
    local answer pw
    answer="$(ask "Indicar agora a password ATUAL do root para o corrigir?" "s")"
    if [[ ! "$answer" =~ ^[nN]$ ]]; then
      read -r -s -p "  Password atual do root: " pw < /dev/tty; echo
      if echo "SELECT 1" | MYSQL_PWD="$pw" "$DOCKER" exec -i -e MYSQL_PWD mariadb mariadb -uroot --batch >/dev/null 2>&1; then
        echo "ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('$(sql_text "$pw")') OR unix_socket; FLUSH PRIVILEGES;" \
          | MYSQL_PWD="$pw" "$DOCKER" exec -i -e MYSQL_PWD mariadb mariadb -uroot --batch \
          && ok "root@localhost passa a aceitar também o socket (a password mantém-se)." \
          || warn "Não foi possível alterar o root@localhost."
      else
        warn "Password errada; nada foi alterado. Ver README: Problemas."
      fi
      pw=""
    fi
  fi
  local user host hash
  user="$(env_value MARIADB_ADMIN_USER)"; host="$(env_value MARIADB_ADMIN_HOST)"; hash="$(env_value MARIADB_ADMIN_PASSWORD_HASH)"
  if [ -n "$user" ] && [ -n "$host" ] && [ -n "$hash" ] && echo "SELECT 1" | root_sql >/dev/null 2>&1; then
    local exists
    exists="$(echo "SELECT COUNT(*) FROM mysql.user WHERE User='$(sql_text "$user")' AND Host='$(sql_text "$host")'" | root_sql 2>/dev/null || echo "?")"
    if [ "$exists" = "0" ]; then
      local answer
      answer="$(ask "O administrador '$user'@'$host' do .env não existe nesta base de dados. Criar?" "s")"
      if [[ ! "$answer" =~ ^[nN]$ ]]; then
        echo "CREATE USER '$(sql_text "$user")'@'$(sql_text "$host")' IDENTIFIED BY PASSWORD '$(sql_text "$hash")'; GRANT ALL PRIVILEGES ON *.* TO '$(sql_text "$user")'@'$(sql_text "$host")' WITH GRANT OPTION; FLUSH PRIVILEGES;" \
          | root_sql && ok "Administrador '$user'@'$host' criado." || warn "Não foi possível criar o administrador."
      fi
    elif [ "$exists" != "?" ]; then
      ok "O administrador '$user'@'$host' já existe (a password é a que tinha)."
    fi
  fi
}

# --- Argumentos ----------------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) BASE_DIR="${2:?falta a pasta}"; shift 2 ;;
    --no-start) START=0; shift ;;
    --export) EXPORT_DIR="${2:?falta a pasta}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "opção desconhecida: $1 (ver --help)" ;;
  esac
done

if [ -n "$EXPORT_DIR" ]; then
  write_project "$EXPORT_DIR"
  rmdir "$EXPORT_DIR/data" "$EXPORT_DIR/backup" 2>/dev/null || true
  ok "Ficheiros do projeto escritos em $EXPORT_DIR (sem .env)."
  exit 0
fi

echo "${B}MariaDB para Synology — setup $SETUP_VERSION${N}"
[ "$(id -u)" -eq 0 ] || die "corra como root: sudo -i e depois bash setup.sh"

# Docker e Docker Compose (Container Manager do DSM 7: /usr/local/bin/docker).
DOCKER="$(command -v docker 2>/dev/null || true)"; [ -n "$DOCKER" ] || DOCKER=/usr/local/bin/docker
[ -x "$DOCKER" ] || die "Docker não encontrado. Instale o Container Manager no Centro de Pacotes."
if "$DOCKER" compose version >/dev/null 2>&1; then COMPOSE=("$DOCKER" compose)
elif command -v docker-compose >/dev/null 2>&1; then COMPOSE=(docker-compose)
else COMPOSE=(); warn "Docker Compose não encontrado: pode criar o projeto no Container Manager (Projeto → Criar)."; fi

# Linhas coladas a seguir ao comando (ex.: "cd ... && bash create-db.sh") ficariam como respostas: descartar.
while read -r -t 0.3 _ < /dev/tty 2>/dev/null; do :; done
# Pasta: --dir, senão a guardada na execução anterior; na 1.ª vez não há valor por omissão.
SAVED_DIR=""
if [ -f "$SETUP_CONF" ]; then
  SAVED_DIR="$(grep -E '^BASE_DIR=' "$SETUP_CONF" | head -n1 | cut -d= -f2-)"
fi
if [ -n "$BASE_DIR" ]; then
  BASE_DIR="$(ask "Pasta da MariaDB" "$BASE_DIR")"
elif [ -n "$SAVED_DIR" ]; then
  info "Instalação anterior: $SAVED_DIR (guardada em $SETUP_CONF)"
  BASE_DIR="$(ask "Pasta da MariaDB" "$SAVED_DIR")"
else
  echo "  Onde ficam os ficheiros do container (compose, .env, dados e backups)? Caminho absoluto; a pasta-mãe tem de existir."
  BASE_DIR="$(ask_required "Pasta da MariaDB")"
fi
BASE_DIR="${BASE_DIR%/}"
case "$BASE_DIR" in /?*) ;; *) die "use um caminho absoluto (ex.: /caminho/para/mariadb); recebido: '$BASE_DIR'. Se colou vários comandos de uma vez, corra o setup sozinho." ;; esac
[[ "$BASE_DIR" =~ ^[A-Za-z0-9/._@+-]+$ ]] || die "use só letras, números e / . _ - @ + no caminho (sem espaços): '$BASE_DIR'."
[ -d "$(dirname "$BASE_DIR")" ] || die "a pasta $(dirname "$BASE_DIR") não existe: crie-a primeiro (ou escolha outra)."

KEEP_ENV=0
if [ -f "$BASE_DIR/.env" ]; then
  answer="$(ask "Já existe $BASE_DIR/.env. Manter (s) ou criar de novo (n)?" "s")"
  [[ "$answer" =~ ^[nN]$ ]] || KEEP_ENV=1
fi
# data/ com uma base de dados (ex.: recuperada de um container que desapareceu): é usada tal como está.
EXISTING=0
DATA_VERSION=""
if [ -d "$BASE_DIR/data" ] && [ -n "$(ls -A "$BASE_DIR/data" 2>/dev/null)" ]; then
  EXISTING=1
  for f in mariadb_upgrade_info mysql_upgrade_info; do
    [ -f "$BASE_DIR/data/$f" ] && { DATA_VERSION="$(head -c 64 "$BASE_DIR/data/$f" | grep -oE '^[0-9]+\.[0-9]+(\.[0-9]+)?' || true)"; break; }
  done
  [ -f "$BASE_DIR/data/ibdata1" ] || warn "data/ não tem ibdata1: confirme que é a pasta de dados da MariaDB (a que estava em /var/lib/mysql)."
  warn "data/ já tem uma base de dados${DATA_VERSION:+ (MariaDB $DATA_VERSION)}: é usada tal como está."
  warn "O root, as passwords e o administrador do .env só são criados numa base de dados nova; aqui o setup verifica-os depois do arranque."
fi

if [ "$KEEP_ENV" -eq 0 ]; then
  echo "${B}Configuração${N}"
  VERSION="$(ask "Versão da MariaDB" "11.4")"
  PORT="$(ask "Porta no NAS" "3306")"
  [[ "$PORT" =~ ^[0-9]{2,5}$ ]] || die "porta inválida."
  ZONE="$(ask "Fuso horário" "Europe/Lisbon")"
  echo "${B}Root${N} (só dentro do container; usado pelos scripts)$([ "$EXISTING" -eq 1 ] && printf ' — com data/ já preenchida só vale se um dia a base de dados for criada de novo')"
  ROOT_PW="$(ask_password "root")"
  echo "${B}Administrador remoto${N} (todas as permissões, para ligar de outro computador)"
  ADMIN_USER="$(ask_required "Nome do utilizador administrador")"
  [[ "$ADMIN_USER" =~ ^[A-Za-z0-9_.-]{1,80}$ ]] || die "nome inválido."
  ADMIN_HOST="$(ask_required "De onde pode ligar (IP, rede com %, ex.: 192.0.2.%, ou %)")"
  [[ "$ADMIN_HOST" =~ ^[A-Za-z0-9.%_:-]{1,255}$ ]] || die "host inválido."
  ADMIN_PW="$(ask_password "administrador")"
  DEFAULT_HOST="$(ask "Rede por omissão dos utilizadores das aplicações (create-db.sh)" "$ADMIN_HOST")"
  RETENTION="$(ask "Dias a guardar os backups" "14")"
  [[ "$RETENTION" =~ ^[0-9]+$ ]] || die "número de dias inválido."
fi

# Versão: não descer (os ficheiros de uma versão nova não abrem numa mais antiga); subir atualiza (MARIADB_AUTO_UPGRADE).
version_num() { local IFS=.; read -r a b _ <<< "$1"; printf '%d%03d' "${a:-0}" "${b:-0}"; }
if [ "$EXISTING" -eq 1 ] && [ -n "$DATA_VERSION" ]; then
  CHOSEN="${VERSION:-$(grep -E '^MARIADB_VERSION=' "$BASE_DIR/.env" 2>/dev/null | cut -d= -f2)}"
  if [[ "$CHOSEN" =~ ^[0-9]+\.[0-9]+ ]]; then
    if [ "$(version_num "$CHOSEN")" -lt "$(version_num "$DATA_VERSION")" ]; then
      die "os dados são da MariaDB $DATA_VERSION e escolheu $CHOSEN: não se pode descer de versão. Use $DATA_VERSION ou superior."
    elif [ "$(version_num "$CHOSEN")" -gt "$(version_num "$DATA_VERSION")" ]; then
      warn "Os dados (MariaDB $DATA_VERSION) vão ser atualizados para $CHOSEN no arranque (MARIADB_AUTO_UPGRADE)."
    fi
  fi
  if [ "$START" -eq 1 ]; then
    answer="$(ask "Fazer uma cópia de data/ antes de arrancar (recomendado)?" "s")"
    if [[ ! "$answer" =~ ^[nN]$ ]]; then
      COPY="$BASE_DIR/data-copia-$(date +%Y%m%d-%H%M%S).tar.gz"
      info "A copiar data/ para $(basename "$COPY")…"
      tar -czf "$COPY" -C "$BASE_DIR" data && chmod 600 "$COPY" && ok "Cópia: $COPY" || die "a cópia falhou; nada foi arrancado."
    fi
  fi
fi

info "A preparar $BASE_DIR…"
write_project "$BASE_DIR"
if [ "$KEEP_ENV" -eq 0 ]; then
  umask 077
  cat > "$BASE_DIR/.env" <<EOF
# Gerado pelo setup.sh em $(date '+%F %T'). Passwords só em hash. Não pôr no Git.
MARIADB_VERSION=$VERSION
MARIADB_PORT=$PORT
CONTAINER_NAME=mariadb
TZ=$ZONE
MARIADB_ROOT_PASSWORD_HASH=$(password_hash "$ROOT_PW")
MARIADB_ADMIN_USER=$ADMIN_USER
MARIADB_ADMIN_HOST=$ADMIN_HOST
MARIADB_ADMIN_PASSWORD_HASH=$(password_hash "$ADMIN_PW")
DEFAULT_USER_HOST=$DEFAULT_HOST
BACKUP_RETENTION_DAYS=$RETENTION
EOF
  chmod 600 "$BASE_DIR/.env"
  unset ROOT_PW ADMIN_PW
fi
[ -f "${BASH_SOURCE[0]}" ] && cp -f "${BASH_SOURCE[0]}" "$BASE_DIR/scripts/setup.sh" 2>/dev/null && chmod 750 "$BASE_DIR/scripts/setup.sh" || true
# Guarda a pasta: no .env (INSTALL_DIR) e em $SETUP_CONF, para a próxima execução do setup a propor.
if grep -q '^INSTALL_DIR=' "$BASE_DIR/.env" 2>/dev/null; then
  sed -i "s#^INSTALL_DIR=.*#INSTALL_DIR=$BASE_DIR#" "$BASE_DIR/.env"
elif [ -f "$BASE_DIR/.env" ]; then
  printf 'INSTALL_DIR=%s\n' "$BASE_DIR" >> "$BASE_DIR/.env"
fi
if mkdir -p "$(dirname "$SETUP_CONF")" 2>/dev/null \
  && printf '# Setup %s — gerado em %s. As outras configurações estão em %s/.env\nBASE_DIR=%s\n' "$(basename "$SETUP_CONF" .conf)" "$(date '+%F %T')" "$BASE_DIR" "$BASE_DIR" > "$SETUP_CONF"; then
  chmod 600 "$SETUP_CONF"
else
  warn "Não foi possível guardar a pasta em $SETUP_CONF (na próxima execução, indique-a outra vez)."
fi
ok "Ficheiros prontos em $BASE_DIR"

if [ "$START" -eq 1 ] && [ "${#COMPOSE[@]}" -gt 0 ]; then
  info "A arrancar o container (a primeira vez descarrega a imagem)…"
  ( cd "$BASE_DIR" && "${COMPOSE[@]}" up -d ) || die "o docker compose falhou (ver mensagens acima)."
  if [ "$EXISTING" -eq 1 ]; then
    info "A aguardar que a MariaDB aceite ligações…"
    for _ in $(seq 1 60); do
      "$DOCKER" exec mariadb mariadb-admin --silent ping >/dev/null 2>&1 && break
      sleep 3
    done
    existing_checks
  fi
  info "A aguardar que a MariaDB fique pronta…"
  status=""
  for _ in $(seq 1 40); do
    status="$("$DOCKER" inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' mariadb 2>/dev/null || true)"
    [ "$status" = "healthy" ] && break
    sleep 3
  done
  if [ "$status" = "healthy" ]; then ok "MariaDB a correr (healthy)."
  else warn "Estado: ${status:-desconhecido}. Ver: docker logs mariadb"; fi
fi

PORT_SHOWN="$(grep -E '^MARIADB_PORT=' "$BASE_DIR/.env" | cut -d= -f2)"
cat <<EOF

${B}Próximos passos${N}
  1. Criar uma base de dados e o utilizador:
       bash $BASE_DIR/scripts/create-db.sh <base_de_dados> <utilizador> [host]
  2. Backup no DSM → Painel de controlo → Agendador de tarefas → Criar → Tarefa agendada → Script definido pelo utilizador:
       Utilizador: root · Agenda: diária (ex.: 03:30)
       Script:     bash $BASE_DIR/scripts/backup.sh
       Notificação: enviar os detalhes por email só quando o script terminar de forma anormal
  3. Ligar de outro computador: porta ${PORT_SHOWN:-3306} do NAS (abrir só para a rede local/VPN na Firewall do DSM).
  4. Testar o backup agora: bash $BASE_DIR/scripts/backup.sh
EOF
