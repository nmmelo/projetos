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
