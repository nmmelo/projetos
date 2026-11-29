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
