# Conversa: MariaDB para Synology

Chat de 29 de novembro de 2026. As perguntas estão como foram escritas (sem dados reais); as respostas estão
resumidas. Os ficheiros finais estão nesta pasta.

---

## 1. O container da MariaDB desapareceu

**Pergunta:**
> Tenho um container que desapareceu, era onde estava a base de dados mariadb

**Resposta (resumo):** os dados só se perdem se estavam dentro do container. Passos: `docker ps -a` (pode estar só
parado), procurar o `ibdata1` nos volumes e pastas montadas, ver a versão em `mysql_upgrade_info`, recriar o
container com o mesmo volume e, sem dados, repor um backup. Nada de `docker volume prune` / `compose down -v` até
saber onde estão os dados.

---

## 2. SQLite em vez de MariaDB?

**Pergunta:**
> O portal está preparado para ter uma local database sqllite ?

**Resposta (resumo):** não; as migrações e as consultas usam SQL próprio da MariaDB. Recomendado: MariaDB com os dados
numa pasta montada, reinício automático e backup agendado.

---

## 3. MariaDB no Synology com setup, backup e criação de utilizadores

**Pergunta:**
> Cria um docker-compose para mariadb, em que o volumes de conf e data /volume1/docker/mariadb/ para acesso remote
> para a mariadb, com autorestart, que tenha um script que depois é colocado no agendamento do synology para fazer
> backup, que tenha um script ou algum onde crie o utilizador e um database, podemos colocar no repositório projeto.
>
> Que tenha um script para fazer o download de um setup, pode indicar o curl para fazer download desse script setup
> e depois ele preparar tudo para o container rodar

**Resposta:** projeto `docker/mariadb-synology`:

| Ficheiro | O quê |
|---|---|
| `setup.sh` | Descarregado com `curl`; pergunta pasta, versão, porta, passwords (guarda só hashes), administrador e rede; escreve tudo e arranca o container até ficar healthy |
| `docker-compose.yml` | `restart: always`, porta 3306, `data/`, `conf/` e `init/` montadas, healthcheck |
| `scripts/backup.sh` | Para o Agendador de tarefas: um `.sql.gz` por base de dados + utilizadores, `SHA256SUMS`, retenção, `flock`, código de saída para o email do DSM |
| `scripts/create-db.sh` | Base de dados `utf8mb4` + utilizador (todas as permissões ou só leitura), password pedida ou gerada |
| `scripts/restore.sh` | Repõe uma cópia com confirmação |

Validação: sintaxe dos scripts, setup completo com um `docker` simulado (ficheiros, permissões, `.env`, hashes
iguais aos da MariaDB), backup com sucesso, com falha (sem apagar cópias antigas) e retenção só das pastas de backup,
`create-db.sh` com password com `'` e `\`, nomes inválidos recusados e `restore.sh` com confirmação.

---

## 4. E se o data já tiver dados?

**Pergunta:**
> E se o data já tiver dados ?

**Resposta:** a base de dados é usada tal como está e o `init/` não corre, por isso as passwords e o administrador
do `.env` não se aplicam. O setup passou a tratar este caso: lê a versão dos dados e recusa descer de versão, oferece
uma cópia `tar.gz` de `data/` antes de arrancar, verifica se o root entra pelo socket (se não, pede uma vez a password
atual e acrescenta o socket sem a mudar) e oferece criar o administrador do `.env` se não existir. A verificação do
root nos scripts passou a entrar mesmo como root (o `mariadb-admin ping` responde "vivo" até com acesso negado).

---

## Aviso `io_uring` no arranque

**Pergunta:**
> Da este erro no arranque do mariadb standalone Warning] mariadbd: io_uring_queue_init() failed with ENOSYS … falling back to libaio

**Resposta (resumo):** é só um aviso. O kernel do DSM 7 (4.x) não tem `io_uring` (Linux 5.1+) e a MariaDB usa o
`libaio`, que funciona bem. Não desligar com `innodb_use_native_aio = 0` (desligaria também o `libaio`).

---

## `create-db.sh`: o root não entra pelo socket numa base de dados limpa

**Pergunta:**
> sudo bash create-db.sh portal portal
> ERRO: a MariaDB no container 'mariadb' não aceita o root pelo socket (ver README: Problemas).
>
> É limpa a base de dados

**Origem:** a imagem oficial cria o root com `mariadb-install-db --auth-root-authentication-method=normal`, ou seja,
**só com password**; os scripts assumiam root pelo socket.

**Solução:**

| Onde | Mudança |
|---|---|
| `init/00-root.sh` (novo) | Na 1.ª inicialização: `ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING '<hash do .env>' OR unix_socket` |
| `docker-compose.yml` | O hash passa ao init como `ROOT_PASSWORD_HASH`; `MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1` só para o root não ter password durante a 1.ª inicialização (até ao `00-root.sh`) |
| `scripts/common.sh` | Base de dados já criada: com terminal, pede **uma vez** a password do root e acrescenta o socket (a password mantém-se) |
| `mariadb-galera` | A mesma correção (o healthcheck e o agente do HAProxy também entram pelo socket) |

---

## "Use um caminho absoluto" com um caminho absoluto

**Pergunta:**
> Quando corro sudo -i / curl … / bash /tmp/setup.sh / cd /volume1/docker/mariadb/scripts && bash create-db.sh portal portal, diz que o caminho não é absoluto, mas é

**Origem:** os comandos foram colados de uma vez; a linha `cd … && bash create-db.sh …` ficou à espera no terminal e
foi lida como resposta à pergunta "Pasta da MariaDB".

**Solução:** correr os comandos um a um. O setup passa a descartar o que foi colado antes da 1.ª pergunta e a mostrar o
valor recebido no erro (também no `mariadb-galera`).

---

## Backup: `users.sql.gz` falha com "Illegal mix of collations"

**Pergunta:** o `backup.sh` fez o `portal.sql.gz` mas falhou no `users.sql.gz` com
`Illegal mix of collations (utf8mb4_unicode_ci,COERCIBLE) and (utf8mb4_uca1400_ai_ci,COERCIBLE)`.

**Origem:** o `custom.cnf` define `collation-server = utf8mb4_unicode_ci` (com que foram criadas as vistas de sistema,
como `mysql.user`), mas na 11.2+ uma ligação utf8mb4 usa `utf8mb4_uca1400_ai_ci` (`character_set_collations`); a
consulta do `mariadb-dump --system=users` compara textos das duas.

**Solução:** `character_set_collations = utf8mb4=utf8mb4_unicode_ci` no `custom.cnf` (também no `mariadb-galera`); numa
instalação já feita, `SET GLOBAL` imediato e a linha no ficheiro para ficar após reiniciar.

---

## Sem `/volume1/docker` fixo

**Pedido:**
> O mariadb synology e galera não devem ter /volume1/docker, deve ser perguntado na primeira vez onde será colocado o
> container, depois guarda essa informação no .env ou outro ficheiro com todas as configurações.

**Solução (também no `mariadb-galera`):**

| Onde | O quê |
|---|---|
| 1.ª execução | Pergunta a pasta, sem valor por omissão (caminho absoluto, sem espaços, pasta-mãe existente) |
| `~/.config/mariadb-synology.conf` (`mariadb-galera.conf`) | `BASE_DIR=<pasta>`, chmod 600; nas execuções seguintes é proposta (Enter para manter) |
| `<pasta>/.env` | `INSTALL_DIR=<pasta>` junto das outras configurações (versão, porta, hashes, retenção) |
| `--dir` | Propõe outra pasta |
| Documentação | Os caminhos passam a `<pasta>` |
