# MariaDB para Synology

MariaDB em Docker num Synology (Container Manager, DSM 7), preparada por um único script, `setup.sh`:

- dados e configuração numa pasta à escolha (perguntada na 1.ª vez e guardada) (fora do container: se o container desaparecer, os dados ficam);
- reinício automático (`restart: always`);
- acesso remoto (porta 3306) com um utilizador administrador restrito a uma rede;
- root só dentro do container; passwords guardadas no `.env` **só em hash**;
- `backup.sh` para o Agendador de tarefas do DSM, `create-db.sh` para criar bases de dados e utilizadores e
  `restore.sh` para repor uma cópia.

---

## Instalação rápida

No Synology, por SSH (Painel de controlo → Terminal e SNMP → Ativar SSH), como root:

```bash
sudo -i
curl -fsSL https://raw.githubusercontent.com/<utilizador>/projetos/main/docker/mariadb-synology/setup.sh -o /tmp/setup.sh
bash /tmp/setup.sh
```

> `<utilizador>` é o dono do repositório no GitHub. Leia o script antes de o correr como root.

**Pasta de instalação:** não há caminho fixo. Na 1.ª execução o setup pergunta onde ficam os ficheiros do container
(compose, `.env`, `data/`, `backup/`) e guarda a resposta em `~/.config/mariadb-synology.conf` (do root) e como
`INSTALL_DIR` no `.env`. Nas execuções seguintes propõe essa pasta (Enter para manter); `--dir` propõe outra. Neste README,
`<pasta>` é essa pasta.

O assistente pergunta:

| Pergunta | Omissão | Notas |
|---|---|---|
| Pasta da MariaDB | 1.ª vez: nenhuma (obrigatória); depois a guardada | Caminho absoluto; a pasta-mãe tem de existir |
| Versão da MariaDB | `11.4` | Imagem `mariadb:<versão>` |
| Porta no NAS | `3306` | |
| Fuso horário | `Europe/Lisbon` | |
| Password do root (2×) | — | Mínimo 12 caracteres; não aparece no ecrã; fica só o hash |
| Utilizador administrador | — | Sem valor por omissão |
| De onde pode ligar | — | IP, rede com `%` (ex.: `192.0.2.%`) ou `%` |
| Password do administrador (2×) | — | Só o hash vai para o `.env` |
| Rede dos utilizadores das aplicações | a do administrador | Usada pelo `create-db.sh` quando não se indica o host |
| Dias a guardar os backups | `14` | |

Depois escreve os ficheiros, arranca o container (`docker compose up -d`), espera pelo estado **healthy** e mostra os
próximos passos.

| Opção | Efeito |
|---|---|
| `--dir /caminho/para/mariadb` | Outra pasta |
| `--no-start` | Prepara sem arrancar (para criar o projeto no Container Manager à mão) |
| `--export DIR` | Só escreve os ficheiros do projeto (sem `.env` e sem perguntas) — foi assim que se geraram os desta pasta |

Correr o setup outra vez é seguro: pergunta se mantém o `.env` e não toca em `data/` nem em `backup/` (ver [Se `data/` já tiver dados](#se-data-já-tiver-dados)).

---

## Estrutura criada

```
<pasta>/
├── docker-compose.yml     # serviço MariaDB
├── .env                   # versão, porta, hashes das passwords (chmod 600, nunca no Git)
├── .env.example           # modelo do .env
├── conf/custom.cnf        # configuração → /etc/mysql/conf.d (só leitura)
├── data/                  # dados → /var/lib/mysql
├── init/00-root.sh        # root com password (hash) e socket (só no 1.º arranque)
├── init/01-admin.sh       # cria o administrador remoto (só no 1.º arranque, com data/ vazia)
├── backup/                # cópias do backup.sh (chmod 700) e backup.log
└── scripts/
    ├── backup.sh          # backup (Agendador de tarefas)
    ├── create-db.sh       # cria base de dados + utilizador
    ├── restore.sh         # repõe uma cópia
    ├── common.sh          # funções comuns (lê o .env)
    └── setup.sh           # cópia do setup usado
```

| Pasta no NAS | No container | Modo |
|---|---|---|
| `data/` | `/var/lib/mysql` | leitura/escrita |
| `conf/` | `/etc/mysql/conf.d` | só leitura |
| `init/` | `/docker-entrypoint-initdb.d` | só leitura |

### docker-compose.yml

| Item | Valor |
|---|---|
| Imagem | `mariadb:${MARIADB_VERSION}` (11.4 por omissão) |
| Reinício | `restart: always` |
| Porta | `${MARIADB_PORT}:3306` |
| Root | `MARIADB_ROOT_HOST=localhost` (só dentro do container), password em hash |
| Administrador | `MARIADB_ADMIN_*` → `init/01-admin.sh` (`ALL PRIVILEGES ON *.* WITH GRANT OPTION` a partir da rede indicada) |
| Atualizações | `MARIADB_AUTO_UPGRADE=1` (mudar a versão no `.env` e `docker compose up -d`) |
| Healthcheck | `healthcheck.sh --connect --innodb_initialized` (30 s) |
| Logs | `json-file`, 3 × 10 MB |

### conf/custom.cnf

`bind-address = 0.0.0.0`, `utf8mb4` / `utf8mb4_unicode_ci`, `skip-name-resolve`, `max_connections = 200`,
`innodb_buffer_pool_size = 256M` (aumentar se o NAS tiver memória), `max_allowed_packet = 64M` e registo de consultas
lentas (> 2 s) em `data/slow.log`. Depois de alterar: `docker restart mariadb`.

---

## Se `data/` já tiver dados

Por exemplo, a pasta de dados de um container que desapareceu (a que estava montada em `/var/lib/mysql`). Pare o
container antigo (se ainda existir), copie a pasta **inteira** para `<pasta>/data/` e corra o setup.

| O quê | Com `data/` vazia | Com `data/` já preenchida |
|---|---|---|
| Base de dados | Criada de novo | Usada tal como está (bases de dados, tabelas e utilizadores antigos) |
| Password do root do `.env` | Aplicada | **Ignorada**: fica a password antiga |
| Administrador do `.env` (`init/`) | Criado no 1.º arranque | O `init/` não corre; o setup verifica e **oferece criá-lo** |
| Versão | A escolhida | Lida em `data/mysql_upgrade_info` (ou `mariadb_upgrade_info`): **recusa descer de versão**; ao subir, `MARIADB_AUTO_UPGRADE` atualiza as tabelas de sistema |
| Cópia de segurança | — | Oferece `data-copia-AAAAMMDD-HHMMSS.tar.gz` antes de arrancar |
| Root pelo socket | Criado assim pelo `init/00-root.sh` | Se o root antigo só aceitar password, pede **uma vez** a password atual do root e acrescenta o socket (`IDENTIFIED VIA mysql_native_password … OR unix_socket`), sem a mudar |

O root pelo socket é preciso para o `backup.sh`, o `create-db.sh`, o `restore.sh` e o healthcheck. A password atual
vai para o container pela variável `MYSQL_PWD` (não aparece nos argumentos nem fica guardada).

Notas:

- Copie a pasta com o container antigo **parado** (ficheiros consistentes) e com tudo: `ibdata1`, `ib_logfile*`,
  `aria_log*`, `mysql/` e as pastas das bases de dados.
- Os donos dos ficheiros são acertados pelo arranque da imagem (utilizador `mysql`, UID 999).
- Sem a pasta antiga, use `data/` vazia e reponha um dump (do `backup.sh`, com `restore.sh`, ou de outra aplicação).

---

## Criar uma base de dados e o utilizador

```bash
bash <pasta>/scripts/create-db.sh <base_de_dados> <utilizador> [host] [--readonly] [--random]
bash <pasta>/scripts/create-db.sh --list
```

| Argumento | Descrição |
|---|---|
| `host` | De onde o utilizador liga: IP, rede com `%` ou `%`. Sem ele, `DEFAULT_USER_HOST` do `.env` |
| `--readonly` | Só `SELECT` e `SHOW VIEW` (por omissão, todas as permissões nessa base de dados) |
| `--random` | Gera uma password de 24 caracteres e mostra-a uma vez (por omissão pede-a duas vezes) |
| `--list` | Lista as bases de dados e os utilizadores |

- Cria a base de dados em `utf8mb4` (`CREATE DATABASE IF NOT EXISTS`) e o utilizador; se já existir, pergunta se
  muda a password e acrescenta as permissões.
- Valida os nomes (letras, números, `_`; o utilizador também `.` e `-`) e recusa bases de dados de sistema.
- O SQL vai pela entrada do `docker exec` (a password não aparece na lista de processos).

Exemplo, base de dados de uma aplicação acessível da rede local:

```bash
bash <pasta>/scripts/create-db.sh portal portal_app 192.0.2.%
```

---

## Backup (Agendador de tarefas do DSM)

Painel de controlo → **Agendador de tarefas** → Criar → Tarefa agendada → **Script definido pelo utilizador**:

| Campo | Valor |
|---|---|
| Utilizador | `root` |
| Agenda | Diária, ex.: 03:30 |
| Comando | `bash <pasta>/scripts/backup.sh` |
| Notificação | Enviar detalhes por email → só quando o script terminar de forma anormal |

O que faz:

| Passo | Como |
|---|---|
| Uma execução de cada vez | `flock` em `backup/.backup.lock` |
| Verifica o container | Tem de estar a correr e responder (`mariadb-admin ping`) |
| Uma cópia por base de dados | `mariadb-dump --single-transaction --quick --hex-blob --routines --events --triggers --databases <base>` → `backup/AAAA-MM-DD_HHMM/<base>.sql.gz` |
| Utilizadores e permissões | `mariadb-dump --system=users` → `users.sql.gz` |
| Verificação | Código de saída do dump e do gzip, `gzip -t`, ficheiro `.part` até estar completo, `SHA256SUMS` |
| Retenção | Apaga as pastas `AAAA-MM-DD_HHMM` com mais de `BACKUP_RETENTION_DAYS` dias, **só depois de um backup sem erros** |
| Registo | `backup/backup.log` |
| Erro | Sai com código 1 (o DSM envia o email) |

| Opção | Efeito |
|---|---|
| `--db <base>` | Só essa base de dados |
| `--keep <dias>` | Outra retenção (0 = não apagar) |
| `--dry-run` | Mostra o que faria |

Os scripts ligam-se como **root pelo socket dentro do container** (`docker exec mariadb mariadb -uroot`): não há
password em claro em nenhum ficheiro.

> Para ter uma cópia fora do NAS, junte a pasta `backup/` a uma tarefa do Hyper Backup (ou Cloud Sync).

---

## Repor uma cópia

```bash
bash <pasta>/scripts/restore.sh <pasta>/backup/2026-11-29_0330/portal.sql.gz
bash <pasta>/scripts/restore.sh <pasta>/backup/2026-11-29_0330/users.sql.gz
```

Valida o `.gz` e a soma do `SHA256SUMS` e pede para escrever o nome da base de dados antes de repor (substitui as
tabelas dessa base de dados).

---

## Container Manager (sem SSH para o compose)

Com `--no-start`, crie o projeto no DSM: Container Manager → **Projeto** → Criar → Caminho
`<pasta>` → "Usar o docker-compose.yml existente". O `.env` da pasta é lido automaticamente.

---

## Segurança

| Ponto | Como |
|---|---|
| Passwords | Só hashes `mysql_native_password` no `.env` (`chmod 600`); geradas com `openssl` pela entrada, nunca nos argumentos |
| Root | `MARIADB_ROOT_HOST=localhost`: não liga de fora |
| Administrador | Só a partir da rede indicada |
| Porta 3306 | Abrir só para a rede local/VPN na Firewall do DSM; **não** reencaminhar no router |
| Backups | `backup/` com `chmod 700` e ficheiros `600` |
| Git | Nunca pôr o `.env`, `data/` nem `backup/` num repositório |

---

## Mudar de versão

Alterar `MARIADB_VERSION` no `.env` e:

```bash
cd <pasta> && docker compose pull && docker compose up -d
```

`MARIADB_AUTO_UPGRADE=1` atualiza as tabelas de sistema. Faça um backup antes. Não desça de versão sobre os mesmos
dados.

---

## Problemas

| Sintoma | Causa / solução |
|---|---|
| `users.sql.gz` falha com `Illegal mix of collations (utf8mb4_unicode_ci…) and (utf8mb4_uca1400_ai_ci…)` | Na 11.4 a ligação utf8mb4 usa `uca1400` e as vistas de sistema `unicode_ci`. O `conf/custom.cnf` atual tem `character_set_collations = utf8mb4=utf8mb4_unicode_ci`; numa instalação anterior acrescentar a linha e reiniciar (ou `SET GLOBAL character_set_collations='utf8mb4=utf8mb4_unicode_ci'`) |
| `use um caminho absoluto` com um caminho certo | Colou vários comandos de uma vez: as linhas seguintes ficaram como respostas do assistente. Correr o `bash setup.sh` sozinho (a versão atual descarta o que foi colado antes da 1.ª pergunta) |
| `o container 'mariadb' não está a correr` | `docker ps -a` e `docker logs mariadb` |
| `não aceita o root pelo socket` | A imagem oficial cria o root **só com password** (`--auth-root-authentication-method=normal`); desde o `init/00-root.sh` o root fica com password e socket. Numa base de dados criada antes, os scripts pedem **uma vez** a password do root e acrescentam o socket (`ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('…') OR unix_socket`), sem a mudar. No Agendador de tarefas não há terminal: correr antes um script à mão |
| O administrador não foi criado | O `init/` só corre com `data/` vazia; com dados antigos, criar com `create-db.sh` ou SQL |
| `init` ignorado | `init/00-root.sh` e `init/01-admin.sh` têm de ter permissões `644` (não executáveis) |
| Configuração ignorada | `conf/custom.cnf` não pode ser gravável por todos (`chmod 644`) |
| Não liga de outro computador | Firewall do DSM, porta no `.env`, host do utilizador (`create-db.sh --list`) |

---

## Ficheiros desta pasta

| Ficheiro | Descrição |
|---|---|
| `setup.sh` | Assistente: o único ficheiro a descarregar (contém todos os outros) |
| `docker-compose.yml`, `.env.example`, `conf/`, `init/`, `scripts/` | Os ficheiros que o setup cria (gerados com `setup.sh --export .`) |
| `CONVERSA.md` | Resumo do chat que deu origem ao projeto |

Licença: Apache 2.0 — ver [`LICENSE`](../../LICENSE) e [`NOTICE`](../../NOTICE).
