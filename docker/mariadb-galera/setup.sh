#!/bin/bash
# =============================================================================
# Cluster MariaDB Galera em containers na mesma máquina — setup
#
# Prepara tudo numa pasta escolhida na 1.ª execução (fica guardada em ~/.config/mariadb-galera.conf e no .env):
#   docker-compose.yml     3 nós MariaDB (galera1..3, multi-master) + HAProxy, numa rede interna com IPs fixos
#   .env                   versão, portas, rede, memória e as passwords só em hash
#   conf/custom.cnf        configuração comum da MariaDB (montada em /etc/mysql/conf.d)
#   conf/galera.cnf        configuração do Galera (wsrep), igual nos três nós
#   conf/haproxy.cfg       porta de escrita (um nó de cada vez), porta de leitura (os três) e página de estado
#   node1/data ... node3/data   dados de cada nó (montados em /var/lib/mysql)
#   bin/galera-start.sh    entrypoint dos nós: decide se o nó cria o cluster ou se junta (arranques sem mãos)
#   bin/galera-agent.sh    agente para o HAProxy: só envia ligações a nós Synced
#   init/00-root.sh        root com password (hash) e socket (só no 1.º arranque)
#   init/01-admin.sh       cria o administrador remoto (só no 1.º arranque do cluster)
#   scripts/status.sh      estado do cluster (e tabelas sem chave primária ou que não são InnoDB: --schema)
#   scripts/backup.sh      backup para o Agendador de tarefas do DSM (a partir de um nó de leitura)
#   scripts/create-db.sh   cria uma base de dados e o seu utilizador
#   scripts/restore.sh     repõe uma cópia
#   scripts/recover.sh     volta a arrancar o cluster depois de uma falha de energia (escolhe o nó mais avançado)
#   scripts/rolling-restart.sh  reinicia um nó de cada vez (mudança de configuração ou de versão 11.4.x)
#
# Uso (como root: sudo -i):
#   bash setup.sh                 assistente (pergunta tudo) e arranca o cluster
#   bash setup.sh --dir /caminho/para/mariadb-galera   (propõe esta pasta em vez da guardada)
#   bash setup.sh --no-start      prepara sem arrancar
#   bash setup.sh --export DIR    só escreve os ficheiros do projeto (sem .env), sem perguntas
#
# Licença: Apache 2.0 (ver LICENSE e NOTICE na raiz do repositório)
# =============================================================================
set -euo pipefail

SETUP_VERSION="1.0"
BASE_DIR=""
# Onde fica guardada a pasta escolhida (as outras configurações ficam no .env dessa pasta).
SETUP_CONF="${MARIADB_GALERA_CONF:-${HOME:-/root}/.config/mariadb-galera.conf}"
START=1
EXPORT_DIR=""

# --- Cores e mensagens --------------------------------------------------------
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B=""; G=""; Y=""; R=""; C=""; N=""; fi
info() { printf '%s\n' "${C}›${N} $*"; }
ok()   { printf '%s\n' "${G}✔${N} $*"; }
warn() { printf '%s\n' "${Y}⚠${N} $*" >&2; }
die()  { printf '%s\n' "${R}✖${N} $*" >&2; exit 1; }

usage() { sed -n '24,28p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; }

# --- Ficheiros do projeto -----------------------------------------------------
write_compose() {
cat <<'EOF'
# Cluster MariaDB Galera — gerado pelo setup.sh. As variáveis vêm do .env (na mesma pasta).
# Três nós na mesma máquina + HAProxy. Só o HAProxy tem portas no anfitrião.
x-galera-node: &galera-node
  image: mariadb:${MARIADB_VERSION:-11.4}
  restart: always                         # arranca sozinho (DSM, Docker ou falha)
  entrypoint: ["/galera/galera-start.sh"] # decide criar o cluster ou juntar-se; depois chama o entrypoint da imagem
  stop_grace_period: 2m                   # paragem limpa: o último nó a parar fica com safe_to_bootstrap: 1
  healthcheck:
    # healthy = nó Synced (wsrep_local_state = 4), não só "a correr"
    test: ["CMD-SHELL", "mariadb -uroot --batch --skip-column-names -e \"SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='WSREP_LOCAL_STATE'\" | grep -qx 4"]
    interval: 15s
    timeout: 10s
    retries: 8
    start_period: 10m                     # a primeira cópia completa (SST) pode demorar
  logging:
    driver: json-file
    options:
      max-size: "10m"
      max-file: "3"

x-galera-env: &galera-env
  TZ: ${TZ:-Europe/Lisbon}
  # O root é criado pelo init/00-root.sh (password em hash + socket); sem password só durante a 1.ª inicialização.
  MARIADB_ALLOW_EMPTY_ROOT_PASSWORD: "1"
  ROOT_PASSWORD_HASH: ${MARIADB_ROOT_PASSWORD_HASH:?falta MARIADB_ROOT_PASSWORD_HASH no .env}
  MARIADB_ROOT_HOST: localhost            # root só dentro dos containers (entra pelo socket)
  MARIADB_ADMIN_USER: ${MARIADB_ADMIN_USER:-}
  MARIADB_ADMIN_HOST: ${MARIADB_ADMIN_HOST:-}
  MARIADB_ADMIN_PASSWORD_HASH: ${MARIADB_ADMIN_PASSWORD_HASH:-}
  # mysql@localhost (pelo socket, sem password) faz as cópias entre nós (SST com mariabackup)
  MARIADB_MYSQL_LOCALHOST_USER: "1"
  MARIADB_MYSQL_LOCALHOST_GRANTS: "RELOAD, PROCESS, LOCK TABLES, BINLOG MONITOR"
  GALERA_PEER_PORT: "3306"

services:
  galera1:
    <<: *galera-node
    container_name: ${CLUSTER_NAME:-galera}1
    hostname: galera1
    command:
      - --wsrep_cluster_name=${CLUSTER_NAME:-galera}
      - --wsrep_cluster_address=gcomm://${GALERA_NET_PREFIX:-10.230.0}.11,${GALERA_NET_PREFIX:-10.230.0}.12,${GALERA_NET_PREFIX:-10.230.0}.13
      - --wsrep_node_address=${GALERA_NET_PREFIX:-10.230.0}.11
      - --wsrep_node_name=galera1
      - --innodb_buffer_pool_size=${NODE_BUFFER_POOL:-256M}
      - --proxy_protocol_networks=${GALERA_NET_PREFIX:-10.230.0}.10/32   # o HAProxy passa o IP real do cliente
    environment:
      <<: *galera-env
      GALERA_NODE_ID: "1"
      GALERA_PEERS: "${GALERA_NET_PREFIX:-10.230.0}.12 ${GALERA_NET_PREFIX:-10.230.0}.13"
    volumes:
      - ./node1/data:/var/lib/mysql
      - ./conf:/etc/mysql/conf.d:ro
      - ./init:/docker-entrypoint-initdb.d:ro
      - ./bin:/galera:ro
    networks:
      galera:
        ipv4_address: ${GALERA_NET_PREFIX:-10.230.0}.11

  galera2:
    <<: *galera-node
    container_name: ${CLUSTER_NAME:-galera}2
    hostname: galera2
    command:
      - --wsrep_cluster_name=${CLUSTER_NAME:-galera}
      - --wsrep_cluster_address=gcomm://${GALERA_NET_PREFIX:-10.230.0}.11,${GALERA_NET_PREFIX:-10.230.0}.12,${GALERA_NET_PREFIX:-10.230.0}.13
      - --wsrep_node_address=${GALERA_NET_PREFIX:-10.230.0}.12
      - --wsrep_node_name=galera2
      - --innodb_buffer_pool_size=${NODE_BUFFER_POOL:-256M}
      - --proxy_protocol_networks=${GALERA_NET_PREFIX:-10.230.0}.10/32   # o HAProxy passa o IP real do cliente
    environment:
      <<: *galera-env
      GALERA_NODE_ID: "2"
      GALERA_PEERS: "${GALERA_NET_PREFIX:-10.230.0}.11 ${GALERA_NET_PREFIX:-10.230.0}.13"
    volumes:
      - ./node2/data:/var/lib/mysql
      - ./conf:/etc/mysql/conf.d:ro
      - ./init:/docker-entrypoint-initdb.d:ro
      - ./bin:/galera:ro
    networks:
      galera:
        ipv4_address: ${GALERA_NET_PREFIX:-10.230.0}.12

  galera3:
    <<: *galera-node
    container_name: ${CLUSTER_NAME:-galera}3
    hostname: galera3
    command:
      - --wsrep_cluster_name=${CLUSTER_NAME:-galera}
      - --wsrep_cluster_address=gcomm://${GALERA_NET_PREFIX:-10.230.0}.11,${GALERA_NET_PREFIX:-10.230.0}.12,${GALERA_NET_PREFIX:-10.230.0}.13
      - --wsrep_node_address=${GALERA_NET_PREFIX:-10.230.0}.13
      - --wsrep_node_name=galera3
      - --innodb_buffer_pool_size=${NODE_BUFFER_POOL:-256M}
      - --proxy_protocol_networks=${GALERA_NET_PREFIX:-10.230.0}.10/32   # o HAProxy passa o IP real do cliente
    environment:
      <<: *galera-env
      GALERA_NODE_ID: "3"
      GALERA_PEERS: "${GALERA_NET_PREFIX:-10.230.0}.11 ${GALERA_NET_PREFIX:-10.230.0}.12"
    volumes:
      - ./node3/data:/var/lib/mysql
      - ./conf:/etc/mysql/conf.d:ro
      - ./init:/docker-entrypoint-initdb.d:ro
      - ./bin:/galera:ro
    networks:
      galera:
        ipv4_address: ${GALERA_NET_PREFIX:-10.230.0}.13

  haproxy:
    image: haproxy:${HAPROXY_VERSION:-3.0}
    container_name: ${CLUSTER_NAME:-galera}-haproxy
    restart: always
    ports:
      - "${WRITE_PORT:-3306}:3306"        # escritas (e leituras) — a usar pelas aplicações
      - "${READ_PORT:-3307}:3307"         # só leituras, repartidas pelos três nós
      - "${HAPROXY_STATS_BIND:-127.0.0.1}:${HAPROXY_STATS_PORT:-8404}:8404"   # página de estado (com login)
    environment:
      GALERA_NET_PREFIX: ${GALERA_NET_PREFIX:-10.230.0}
      HAPROXY_STATS_USER: ${HAPROXY_STATS_USER:?falta HAPROXY_STATS_USER no .env}
      HAPROXY_STATS_PASSWORD_HASH: ${HAPROXY_STATS_PASSWORD_HASH:?falta HAPROXY_STATS_PASSWORD_HASH no .env}
    volumes:
      - ./conf/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro
    networks:
      galera:
        ipv4_address: ${GALERA_NET_PREFIX:-10.230.0}.10
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

networks:
  galera:
    name: ${CLUSTER_NAME:-galera}-net
    driver: bridge
    ipam:
      config:
        - subnet: ${GALERA_NET_PREFIX:-10.230.0}.0/24
EOF
}

write_cnf() {
cat <<'EOF'
# Configuração comum da MariaDB (montada em /etc/mysql/conf.d, só leitura, igual nos três nós).
# Depois de alterar: bash scripts/rolling-restart.sh (um nó de cada vez, o cluster continua a responder)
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
# innodb_buffer_pool_size vem do .env (NODE_BUFFER_POOL): são três nós na mesma máquina
innodb_log_file_size    = 128M
max_allowed_packet      = 64M
slow_query_log          = ON
slow_query_log_file     = /var/lib/mysql/slow.log
long_query_time         = 2

[client]
default-character-set   = utf8mb4
EOF
}

write_galera_cnf() {
cat <<'EOF'
# Galera (wsrep) — igual nos três nós. O nome do cluster, os endereços e o nome de cada nó vêm do
# docker-compose.yml (command:), a partir do .env.
[galera]
wsrep_on                 = ON
wsrep_provider           = /usr/lib/galera/libgalera_smm.so
# pc.recovery: depois de uma paragem sem fecho limpo (falha de energia), os nós voltam a formar o cluster
# sozinhos quando os três regressam. gcache: escritas guardadas para um nó que volta só receber o que falta (IST).
wsrep_provider_options   = "gcache.size=512M;pc.recovery=TRUE"
# Cópia completa para um nó novo ou atrasado: mariabackup (o nó que envia continua a aceitar escritas).
wsrep_sst_method         = mariabackup
wsrep_sst_auth           = mysql:
# Quem envia a cópia: de preferência um nó de leitura (galera3, depois galera2), não o de escrita.
wsrep_sst_donor          = "galera3,galera2,"
wsrep_slave_threads      = 4
# Obrigatório no Galera
binlog_format            = ROW
default_storage_engine   = InnoDB
innodb_autoinc_lock_mode = 2
innodb_doublewrite       = 1
EOF
}

write_haproxy_cfg() {
cat <<'EOF'
# HAProxy à frente do cluster — gerado pelo setup.sh. Depois de alterar: docker restart <nome>-haproxy
#   :3306  escritas — sempre UM nó (galera1; se falhar, galera2; depois galera3). Evita conflitos de escrita
#          entre nós e funções que o Galera não replica (GET_LOCK, LOCK TABLES).
#   :3307  só leituras — os três nós (leastconn)
#   :8404  página de estado (utilizador e hash da password no .env)
# Cada nó tem um agente na porta 9200 que responde "up" só quando o nó está Synced.
# Ligações a partir desta mesma máquina chegam com o IP da gateway da rede interna (<rede>.1).
global
    log stdout format raw local0
    maxconn 2000

defaults
    mode    tcp
    log     global
    option  tcplog
    option  dontlognull
    timeout connect 5s
    timeout client  8h
    timeout server  8h
    timeout check   3s
    # send-proxy-v2: a MariaDB vê o IP real do cliente (proxy_protocol_networks = IP do HAProxy), por isso
    # os hosts dos utilizadores (ex.: 192.0.2.%) funcionam como numa MariaDB sozinha.
    default-server inter 3s fall 3 rise 2 send-proxy-v2 agent-check agent-port 9200 agent-inter 3s on-marked-down shutdown-sessions

frontend galera_write
    bind :3306
    default_backend galera_write

frontend galera_read
    bind :3307
    default_backend galera_read

backend galera_write
    # Quando galera1 volta, as ligações que passaram para um nó de reserva são fechadas (um só nó de escrita).
    server galera1 "${GALERA_NET_PREFIX}.11:3306" check on-marked-up shutdown-backup-sessions
    server galera2 "${GALERA_NET_PREFIX}.12:3306" check backup
    server galera3 "${GALERA_NET_PREFIX}.13:3306" check backup

backend galera_read
    balance leastconn
    server galera1 "${GALERA_NET_PREFIX}.11:3306" check
    server galera2 "${GALERA_NET_PREFIX}.12:3306" check
    server galera3 "${GALERA_NET_PREFIX}.13:3306" check

userlist stats_users
    user "${HAPROXY_STATS_USER}" password "${HAPROXY_STATS_PASSWORD_HASH}"

listen stats
    mode http
    bind :8404
    timeout client 30s
    timeout server 30s
    http-request auth realm galera unless { http_auth(stats_users) }
    stats enable
    stats uri /
    stats refresh 10s
    stats show-legends
EOF
}

write_start() {
cat <<'EOF'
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
EOF
}

write_agent() {
cat <<'EOF'
#!/bin/bash
# Agente do HAProxy (agent-check): uma linha "up" se o nó estiver Synced (wsrep_local_state = 4), senão "down".
state="$(timeout 3 mariadb -uroot --batch --skip-column-names \
  -e "SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='WSREP_LOCAL_STATE'" 2>/dev/null)"
if [ "$state" = "4" ]; then echo "up"; else echo "down"; fi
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
# Cria o utilizador administrador remoto. Corre só na 1.ª inicialização de um nó com data/ vazia; no nó 1 fica no
# cluster (os outros nós recebem uma cópia do nó 1 e o que criaram aqui é substituído).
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
EOF
}

write_status() {
cat <<'EOF'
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
EOF
}

write_backup() {
cat <<'EOF'
#!/bin/bash
# =============================================================================
# Backup do cluster — para o Agendador de tarefas do DSM (utilizador root).
#   bash <pasta>/scripts/backup.sh [--db NOME] [--keep DIAS] [--node N] [--dry-run]
#
# Corre num nó de leitura (galera3, depois galera2, por fim galera1 — o primeiro que estiver Synced) e cria
# backup/AAAA-MM-DD_HHMM/ com:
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
ORDER=(3 2 1)
while [ $# -gt 0 ]; do
  case "$1" in
    --db) ONLY="${2:-}"; shift 2 ;;
    --keep) KEEP="${2:-}"; shift 2 ;;
    --node) [[ "${2:-}" =~ ^[123]$ ]] || die "--node tem de ser 1, 2 ou 3."; ORDER=("$2"); shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '3,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

require_node "${ORDER[@]}"

mapfile -t DBS < <(echo "SHOW DATABASES" | sql | grep -Ev '^(information_schema|performance_schema|sys|mysql)$')
if [ -n "$ONLY" ]; then
  printf '%s\n' "${DBS[@]}" | grep -qx -- "$ONLY" || die "a base de dados '$ONLY' não existe."
  DBS=("$ONLY")
fi

STAMP="$(date +%F_%H%M)"
DIR="$DEST/$STAMP"
log "Backup $STAMP no nó galera$NODE: ${#DBS[@]} base(s) de dados (${DBS[*]:-nenhuma}) → $DIR"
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
EOF
}

write_restore() {
cat <<'EOF'
#!/bin/bash
# =============================================================================
# Repõe uma cópia feita pelo backup.sh (deste cluster ou do mariadb-synology) no nó de escrita; o Galera replica.
#   bash restore.sh backup/AAAA-MM-DD_HHMM/<base>.sql.gz   repõe essa base de dados (substitui as tabelas)
#   bash restore.sh backup/AAAA-MM-DD_HHMM/users.sql.gz     repõe utilizadores e permissões
# Pede confirmação: escreva o nome da base de dados (ou "users").
# Antes de repor de uma MariaDB sozinha: tabelas MyISAM ou sem chave primária não replicam bem (status.sh --schema).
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
require_node 1 2 3
read -r -p "Vai repor '$NAME' a partir de $FILE no nó galera$NODE (substitui o que existe). Escreva '$NAME' para continuar: " answer < /dev/tty
[ "$answer" = "$NAME" ] || die "cancelado."
gunzip -c "$FILE" | sql
echo "✔ '$NAME' reposto (replicado para os outros nós)."
EOF
}

write_recover() {
cat <<'EOF'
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
EOF
}

write_rolling() {
cat <<'EOF'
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
EOF
}

write_env_example() {
cat <<'EOF'
# Copiar para .env (o setup.sh cria-o) — chmod 600. Passwords só em hash.
MARIADB_VERSION=11.4
HAPROXY_VERSION=3.0
CLUSTER_NAME=galera
TZ=Europe/Lisbon
# Rede interna dos containers (/24): HAProxy .10, nós .11 .12 .13. Não pode coincidir com a rede local.
GALERA_NET_PREFIX=10.230.0
WRITE_PORT=3306
READ_PORT=3307
HAPROXY_STATS_BIND=0.0.0.0
HAPROXY_STATS_PORT=8404
HAPROXY_STATS_USER=<utilizador da página de estado>
# Hash SHA-512 crypt (openssl passwd -6); entre plicas por causa dos $
HAPROXY_STATS_PASSWORD_HASH='$6$<sal>$<hash>'
# Memória do InnoDB por nó (são três na mesma máquina)
NODE_BUFFER_POOL=256M
# mysql_native_password: '*' + SHA1(SHA1(password)) em maiúsculas
MARIADB_ROOT_PASSWORD_HASH=*<hash da password do root>
MARIADB_ADMIN_USER=<utilizador administrador>
# O HAProxy passa o IP real do cliente (proxy protocol): restringir à rede local/VPN
MARIADB_ADMIN_HOST=<rede, ex.: 192.0.2.%>
MARIADB_ADMIN_PASSWORD_HASH=*<hash da password do administrador>
DEFAULT_USER_HOST=<rede, ex.: 192.0.2.%>
BACKUP_RETENTION_DAYS=14
EOF
}

# Escreve os ficheiros do projeto (sem .env) em $1.
write_project() {
  local dir="$1" n
  mkdir -p "$dir/conf" "$dir/init" "$dir/bin" "$dir/scripts" "$dir/backup"
  for n in 1 2 3; do mkdir -p "$dir/node$n/data"; done
  write_compose     > "$dir/docker-compose.yml"
  write_cnf         > "$dir/conf/custom.cnf"
  write_galera_cnf  > "$dir/conf/galera.cnf"
  write_haproxy_cfg > "$dir/conf/haproxy.cfg"
  write_start       > "$dir/bin/galera-start.sh"
  write_agent       > "$dir/bin/galera-agent.sh"
  write_init_root   > "$dir/init/00-root.sh"
  write_init        > "$dir/init/01-admin.sh"
  write_common      > "$dir/scripts/common.sh"
  write_status      > "$dir/scripts/status.sh"
  write_backup      > "$dir/scripts/backup.sh"
  write_create_db   > "$dir/scripts/create-db.sh"
  write_restore     > "$dir/scripts/restore.sh"
  write_recover     > "$dir/scripts/recover.sh"
  write_rolling     > "$dir/scripts/rolling-restart.sh"
  write_env_example > "$dir/.env.example"
  chmod 755 "$dir/conf" "$dir/init" "$dir/bin" "$dir/scripts"
  # .cnf não pode ser gravável por todos; init não executável; haproxy.cfg legível pelo utilizador haproxy
  chmod 644 "$dir/docker-compose.yml" "$dir/conf/custom.cnf" "$dir/conf/galera.cnf" "$dir/conf/haproxy.cfg" \
            "$dir/init/00-root.sh" "$dir/init/01-admin.sh" "$dir/.env.example"
  chmod 755 "$dir/bin/galera-start.sh" "$dir/bin/galera-agent.sh"
  chmod 750 "$dir/scripts/status.sh" "$dir/scripts/backup.sh" "$dir/scripts/create-db.sh" "$dir/scripts/restore.sh" \
            "$dir/scripts/recover.sh" "$dir/scripts/rolling-restart.sh"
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
# Hash SHA-512 crypt para a página de estado do HAProxy (a password vai pela entrada).
stats_hash() {
  local h=""
  if command -v openssl >/dev/null 2>&1; then h="$(printf '%s\n' "$1" | openssl passwd -6 -stdin 2>/dev/null || true)"; fi
  if [ -z "$h" ] && command -v python3 >/dev/null 2>&1; then
    h="$(printf '%s' "$1" | python3 -c 'import crypt,sys;print(crypt.crypt(sys.stdin.read(),crypt.mksalt(crypt.METHOD_SHA512)))' 2>/dev/null || true)"
  fi
  case "$h" in '$6$'*) printf '%s' "$h" ;; *) die "não foi possível gerar o hash SHA-512 (openssl passwd -6)." ;; esac
}
port_in_use() { timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" 2>/dev/null; }
env_value() { grep -E "^$1=" "$BASE_DIR/.env" 2>/dev/null | head -n1 | cut -d= -f2- | sed "s/^'\(.*\)'$/\1/"; }
sql_text() { local v="${1//\\/\\\\}"; printf '%s' "${v//\'/\'\'}"; }

# --- Arranque --------------------------------------------------------------------
container_of() { echo "$(env_value CLUSTER_NAME)$1"; }
root_sql() { "$DOCKER" exec -i "$(container_of 1)" mariadb -uroot --batch --skip-column-names "$@"; }
node_synced() {
  [ "$(echo "SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='WSREP_LOCAL_STATE'" \
      | "$DOCKER" exec -i "$(container_of "$1")" mariadb -uroot --batch --skip-column-names 2>/dev/null)" = "4" ]
}
wait_node() { # wait_node <nó> <segundos>
  local n="$1" limit="$2" waited=0
  while [ "$waited" -lt "$limit" ]; do
    node_synced "$n" && return 0
    sleep 5; waited=$((waited + 5))
  done
  return 1
}

# Nó 1 com dados importados: o root tem de entrar pelo socket (scripts, healthcheck e agente) e o mysql@localhost
# tem de poder fazer as cópias entre nós (SST). Corrige com confirmação, usando a password atual do root uma vez.
prepare_node1() {
  info "A aguardar que o nó 1 aceite ligações…"
  for _ in $(seq 1 60); do
    "$DOCKER" exec "$(container_of 1)" mariadb-admin --silent ping >/dev/null 2>&1 && break
    sleep 3
  done
  if ! echo "SELECT 1" | root_sql >/dev/null 2>&1; then
    warn "O root do nó 1 não entra pelo socket: os scripts, o healthcheck e o agente do HAProxy precisam disso."
    local answer pw
    answer="$(ask "Indicar agora a password ATUAL do root para o corrigir?" "s")"
    if [[ ! "$answer" =~ ^[nN]$ ]]; then
      read -r -s -p "  Password atual do root: " pw < /dev/tty; echo
      if echo "SELECT 1" | MYSQL_PWD="$pw" "$DOCKER" exec -i -e MYSQL_PWD "$(container_of 1)" mariadb -uroot --batch >/dev/null 2>&1; then
        echo "ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('$(sql_text "$pw")') OR unix_socket; FLUSH PRIVILEGES;" \
          | MYSQL_PWD="$pw" "$DOCKER" exec -i -e MYSQL_PWD "$(container_of 1)" mariadb -uroot --batch \
          && ok "root@localhost passa a aceitar também o socket (a password mantém-se)." \
          || warn "Não foi possível alterar o root@localhost."
      else
        warn "Password errada; nada foi alterado. Ver README: Problemas."
      fi
      pw=""
    fi
  fi
  echo "SELECT 1" | root_sql >/dev/null 2>&1 || return 0
  # Utilizador das cópias entre nós (wsrep_sst_auth = mysql:), pelo socket e sem password.
  echo "CREATE USER IF NOT EXISTS 'mysql'@'localhost' IDENTIFIED VIA unix_socket; GRANT RELOAD, PROCESS, LOCK TABLES, BINLOG MONITOR ON *.* TO 'mysql'@'localhost'; FLUSH PRIVILEGES;" \
    | root_sql >/dev/null 2>&1 && ok "mysql@localhost pronto para as cópias entre nós (SST)." \
    || warn "Não foi possível preparar mysql@localhost: os nós 2 e 3 podem não conseguir receber a cópia."
  local user host hash exists
  user="$(env_value MARIADB_ADMIN_USER)"; host="$(env_value MARIADB_ADMIN_HOST)"; hash="$(env_value MARIADB_ADMIN_PASSWORD_HASH)"
  if [ -n "$user" ] && [ -n "$host" ] && [ -n "$hash" ]; then
    exists="$(echo "SELECT COUNT(*) FROM mysql.user WHERE User='$(sql_text "$user")' AND Host='$(sql_text "$host")'" | root_sql 2>/dev/null || echo "?")"
    if [ "$exists" = "0" ]; then
      local answer
      answer="$(ask "O administrador '$user'@'$host' do .env não existe nestes dados. Criar?" "s")"
      if [[ ! "$answer" =~ ^[nN]$ ]]; then
        echo "CREATE USER '$(sql_text "$user")'@'$(sql_text "$host")' IDENTIFIED BY PASSWORD '$(sql_text "$hash")'; GRANT ALL PRIVILEGES ON *.* TO '$(sql_text "$user")'@'$(sql_text "$host")' WITH GRANT OPTION; FLUSH PRIVILEGES;" \
          | root_sql && ok "Administrador '$user'@'$host' criado." || warn "Não foi possível criar o administrador."
      fi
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
  rmdir "$EXPORT_DIR"/node*/data "$EXPORT_DIR"/node* "$EXPORT_DIR/backup" 2>/dev/null || true
  ok "Ficheiros do projeto escritos em $EXPORT_DIR (sem .env)."
  exit 0
fi

echo "${B}Cluster MariaDB Galera (3 nós + HAProxy) — setup $SETUP_VERSION${N}"
[ "$(id -u)" -eq 0 ] || die "corra como root: sudo -i e depois bash setup.sh"

# Docker e Docker Compose (Container Manager do DSM 7: /usr/local/bin/docker).
DOCKER="$(command -v docker 2>/dev/null || true)"; [ -n "$DOCKER" ] || DOCKER=/usr/local/bin/docker
[ -x "$DOCKER" ] || die "Docker não encontrado. No Synology: instale o Container Manager no Centro de Pacotes."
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
  BASE_DIR="$(ask "Pasta do cluster" "$BASE_DIR")"
elif [ -n "$SAVED_DIR" ]; then
  info "Instalação anterior: $SAVED_DIR (guardada em $SETUP_CONF)"
  BASE_DIR="$(ask "Pasta do cluster" "$SAVED_DIR")"
else
  echo "  Onde ficam os ficheiros do container (compose, .env, dados e backups)? Caminho absoluto; a pasta-mãe tem de existir."
  BASE_DIR="$(ask_required "Pasta do cluster")"
fi
BASE_DIR="${BASE_DIR%/}"
case "$BASE_DIR" in /?*) ;; *) die "use um caminho absoluto (ex.: /caminho/para/mariadb-galera); recebido: '$BASE_DIR'. Se colou vários comandos de uma vez, corra o setup sozinho." ;; esac
[[ "$BASE_DIR" =~ ^[A-Za-z0-9/._@+-]+$ ]] || die "use só letras, números e / . _ - @ + no caminho (sem espaços): '$BASE_DIR'."
[ -d "$(dirname "$BASE_DIR")" ] || die "a pasta $(dirname "$BASE_DIR") não existe: crie-a primeiro (ou escolha outra)."

KEEP_ENV=0
if [ -f "$BASE_DIR/.env" ]; then
  answer="$(ask "Já existe $BASE_DIR/.env. Manter (s) ou criar de novo (n)?" "s")"
  [[ "$answer" =~ ^[nN]$ ]] || KEEP_ENV=1
fi

# Dados que já existem: nós de um cluster já criado são usados tal como estão.
HAS_DATA=0
for n in 1 2 3; do
  if [ -d "$BASE_DIR/node$n/data" ] && [ -n "$(ls -A "$BASE_DIR/node$n/data" 2>/dev/null)" ]; then HAS_DATA=1; fi
done
[ "$HAS_DATA" -eq 1 ] && warn "Já há dados em node*/data: o cluster é usado tal como está (o setup não apaga nada)."

if [ "$KEEP_ENV" -eq 0 ]; then
  echo "${B}Configuração${N}"
  VERSION="$(ask "Versão da MariaDB" "11.4")"
  [[ "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || die "versão inválida."
  CNAME="$(ask "Nome do cluster (também prefixo dos containers: <nome>1, <nome>2, <nome>3, <nome>-haproxy)" "galera")"
  [[ "$CNAME" =~ ^[a-z][a-z0-9_-]{0,30}$ ]] || die "nome inválido (minúsculas, números, _ e -)."
  ZONE="$(ask "Fuso horário" "Europe/Lisbon")"
  NET="$(ask "Rede interna dos containers (3 primeiros números de uma /24 que não exista na sua rede)" "10.230.0")"
  [[ "$NET" =~ ^(10|172|192)\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || die "rede inválida (ex.: 10.230.0)."
  WPORT="$(ask "Porta de escrita no anfitrião (aplicações)" "3306")"
  RPORT="$(ask "Porta só de leitura no anfitrião" "3307")"
  SPORT="$(ask "Porta da página de estado do HAProxy" "8404")"
  for p in "$WPORT" "$RPORT" "$SPORT"; do
    [[ "$p" =~ ^[0-9]{2,5}$ ]] || die "porta inválida: $p"
    port_in_use "$p" && warn "A porta $p já está em uso nesta máquina (ex.: outra MariaDB): escolha outra ou pare o outro serviço."
  done
  SBIND="$(ask "Endereço da página de estado (0.0.0.0 = toda a rede, 127.0.0.1 = só nesta máquina)" "0.0.0.0")"
  [[ "$SBIND" =~ ^[0-9.]+$ ]] || die "endereço inválido."
  POOL="$(ask "Memória do InnoDB por nó (são 3 nós: o total é o triplo)" "256M")"
  [[ "$POOL" =~ ^[0-9]+[MG]$ ]] || die "valor inválido (ex.: 256M ou 1G)."
  echo "${B}Root${N} (só dentro dos containers; usado pelos scripts)"
  ROOT_PW="$(ask_password "root")"
  echo "${B}Administrador remoto${N} (todas as permissões, liga pelo HAProxy, que passa o IP real do cliente)"
  ADMIN_USER="$(ask_required "Nome do utilizador administrador")"
  [[ "$ADMIN_USER" =~ ^[A-Za-z0-9_.-]{1,80}$ ]] || die "nome inválido."
  ADMIN_HOST="$(ask_required "De onde pode ligar (IP, rede com %, ex.: 192.0.2.%, ou %)")"
  [[ "$ADMIN_HOST" =~ ^[A-Za-z0-9.%_:-]{1,255}$ ]] || die "host inválido."
  ADMIN_PW="$(ask_password "administrador")"
  DEFAULT_HOST="$(ask "Rede por omissão dos utilizadores das aplicações (create-db.sh)" "$ADMIN_HOST")"
  echo "${B}Página de estado do HAProxy${N}"
  STATS_USER="$(ask_required "Utilizador da página de estado")"
  [[ "$STATS_USER" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || die "nome inválido."
  STATS_PW="$(ask_password "utilizador da página de estado")"
  RETENTION="$(ask "Dias a guardar os backups" "14")"
  [[ "$RETENTION" =~ ^[0-9]+$ ]] || die "número de dias inválido."
fi

# Importar uma MariaDB sozinha (ex.: mariadb-synology) para o nó 1, só se o cluster ainda não tiver dados.
IMPORTED=0
if [ "$HAS_DATA" -eq 0 ]; then
  SYNO_CONF="${HOME:-/root}/.config/mariadb-synology.conf"
  if [ -f "$SYNO_CONF" ]; then
    SYNO_DIR="$(grep -E '^BASE_DIR=' "$SYNO_CONF" | head -n1 | cut -d= -f2-)"
    [ -n "$SYNO_DIR" ] && info "MariaDB sozinha (mariadb-synology) instalada em $SYNO_DIR: os dados estão em $SYNO_DIR/data"
  fi
  SRC="$(ask "Importar uma pasta data/ de uma MariaDB existente para o nó 1? (caminho, vazio = cluster vazio)" "")"
  if [ -n "$SRC" ]; then
    [ -f "$SRC/ibdata1" ] && [ -d "$SRC/mysql" ] || die "$SRC não parece a pasta de dados de uma MariaDB (falta ibdata1 ou mysql/)."
    SRC_VERSION=""
    for f in mariadb_upgrade_info mysql_upgrade_info; do
      [ -f "$SRC/$f" ] && { SRC_VERSION="$(head -c 64 "$SRC/$f" | grep -oE '^[0-9]+\.[0-9]+' || true)"; break; }
    done
    CHOSEN="${VERSION:-$(env_value MARIADB_VERSION)}"
    if [ -n "$SRC_VERSION" ] && [[ "$CHOSEN" =~ ^[0-9]+\.[0-9]+ ]]; then
      v() { local IFS=.; read -r a b _ <<< "$1"; printf '%d%03d' "${a:-0}" "${b:-0}"; }
      [ "$(v "$CHOSEN")" -eq "$(v "$SRC_VERSION")" ] || die "os dados são da MariaDB $SRC_VERSION e o cluster usa $CHOSEN: use a mesma versão (atualize primeiro a MariaDB de origem)."
    fi
    warn "A MariaDB de origem TEM de estar parada (ex.: docker stop mariadb); a origem não é alterada (é copiada)."
    answer="$(ask "A origem está parada? Copiar $SRC para node1/data?" "n")"
    [[ "$answer" =~ ^[sS]$ ]] || die "cancelado: pare a origem e corra o setup outra vez."
    mkdir -p "$BASE_DIR/node1/data"
    info "A copiar os dados para node1/data…"
    cp -a "$SRC/." "$BASE_DIR/node1/data/" || die "a cópia falhou."
    rm -f "$BASE_DIR/node1/data/grastate.dat" "$BASE_DIR/node1/data/gvwstate.dat" "$BASE_DIR/node1/data/galera.cache"
    IMPORTED=1
    ok "Dados copiados (o nó 1 cria o cluster com eles; os nós 2 e 3 recebem uma cópia)."
  fi
fi

info "A preparar $BASE_DIR…"
write_project "$BASE_DIR"
if [ "$KEEP_ENV" -eq 0 ]; then
  umask 077
  cat > "$BASE_DIR/.env" <<EOF
# Gerado pelo setup.sh em $(date '+%F %T'). Passwords só em hash. Não pôr no Git.
MARIADB_VERSION=$VERSION
HAPROXY_VERSION=3.0
CLUSTER_NAME=$CNAME
TZ=$ZONE
GALERA_NET_PREFIX=$NET
WRITE_PORT=$WPORT
READ_PORT=$RPORT
HAPROXY_STATS_BIND=$SBIND
HAPROXY_STATS_PORT=$SPORT
HAPROXY_STATS_USER=$STATS_USER
HAPROXY_STATS_PASSWORD_HASH='$(stats_hash "$STATS_PW")'
NODE_BUFFER_POOL=$POOL
MARIADB_ROOT_PASSWORD_HASH=$(password_hash "$ROOT_PW")
MARIADB_ADMIN_USER=$ADMIN_USER
MARIADB_ADMIN_HOST=$ADMIN_HOST
MARIADB_ADMIN_PASSWORD_HASH=$(password_hash "$ADMIN_PW")
DEFAULT_USER_HOST=$DEFAULT_HOST
BACKUP_RETENTION_DAYS=$RETENTION
EOF
  chmod 600 "$BASE_DIR/.env"
  unset ROOT_PW ADMIN_PW STATS_PW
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
  cd "$BASE_DIR"
  if [ "$HAS_DATA" -eq 1 ]; then
    info "A arrancar o cluster existente (os nós decidem sozinhos quem o cria)…"
    "${COMPOSE[@]}" up -d || die "o docker compose falhou (ver mensagens acima)."
  else
    info "A arrancar o nó 1 (cria o cluster; a primeira vez descarrega a imagem)…"
    "${COMPOSE[@]}" up -d galera1 || die "o docker compose falhou (ver mensagens acima)."
    prepare_node1
    wait_node 1 600 || die "o nó 1 não ficou Synced: docker logs $(container_of 1)"
    ok "Nó 1 Synced (cluster criado$([ "$IMPORTED" -eq 1 ] && printf ' com os dados importados'))."
    for n in 2 3; do
      info "A arrancar o nó $n (recebe uma cópia completa do cluster)…"
      "${COMPOSE[@]}" up -d "galera$n" || die "o docker compose falhou."
      wait_node "$n" 1800 || die "o nó $n não ficou Synced: docker logs $(container_of "$n")"
      ok "Nó $n Synced."
    done
    "${COMPOSE[@]}" up -d haproxy || die "o HAProxy não arrancou."
  fi
  sleep 5
  bash "$BASE_DIR/scripts/status.sh" $([ "$IMPORTED" -eq 1 ] && echo --schema) || warn "O cluster ainda não está completo (ver acima)."
fi

cat <<EOF

${B}Próximos passos${N}
  1. Aplicações (ex.: o portal): host = IP desta máquina, porta $(env_value WRITE_PORT) (escritas). Porta $(env_value READ_PORT) só para leituras.
  2. Criar uma base de dados e o utilizador:
       bash $BASE_DIR/scripts/create-db.sh <base_de_dados> <utilizador>
  3. Backup no DSM → Painel de controlo → Agendador de tarefas → Criar → Tarefa agendada → Script definido pelo utilizador:
       Utilizador: root · Agenda: diária (ex.: 03:30)
       Script:     bash $BASE_DIR/scripts/backup.sh
       Notificação: enviar os detalhes por email só quando o script terminar de forma anormal
  4. Estado: bash $BASE_DIR/scripts/status.sh   (página do HAProxy: http://<IP>:$(env_value HAPROXY_STATS_PORT)/)
  5. Firewall: abrir as portas $(env_value WRITE_PORT)/$(env_value READ_PORT)/$(env_value HAPROXY_STATS_PORT) só para a rede local/VPN.
EOF
