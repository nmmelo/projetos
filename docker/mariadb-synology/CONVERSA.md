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
