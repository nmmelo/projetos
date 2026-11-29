# Cluster MariaDB Galera em containers (mesma máquina)

Três nós MariaDB 11.4 em **Galera** (multi-master, replicação síncrona) e um **HAProxy** à frente, todos na mesma
máquina física (ex.: um Synology com o Container Manager), preparados por um único script, `setup.sh`:

- dados de cada nó em `node1/data`, `node2/data` e `node3/data` (fora dos containers);
- reinício automático (`restart: always`) e **arranques sem mãos**: cada nó decide sozinho se cria o cluster ou se
  junta aos outros (`bin/galera-start.sh`);
- HAProxy com **porta de escrita** (um só nó de cada vez) e **porta de leitura** (os três), página de estado com login;
- o HAProxy passa o **IP real do cliente** (proxy protocol): os hosts dos utilizadores (`192.0.2.%`) funcionam como numa
  MariaDB sozinha;
- root só dentro dos containers; passwords guardadas no `.env` **só em hash**;
- scripts: `status.sh`, `backup.sh` (Agendador de tarefas do DSM), `create-db.sh`, `restore.sh`, `recover.sh` e
  `rolling-restart.sh`.

Mesmo estilo e mesmos scripts de [`mariadb-synology`](../mariadb-synology) (backup, criação de bases de dados e reposição
são compatíveis entre os dois).

> **Na mesma máquina não há alta disponibilidade de hardware.** Se a máquina, o disco ou a energia falharem, os três nós
> caem juntos. O cluster protege contra a falha de um container/processo, permite reiniciar ou atualizar um nó de cada
> vez sem parar as aplicações e serve para aprender/testar Galera. Os backups continuam obrigatórios.

---

## Arquitetura

```
                 aplicações (ex.: portal)
                        │
        ┌───────────────┼──────────────────┐
        │ :3306 escrita │ :3307 leitura    │ :8404 estado (login)
        ▼               ▼                  ▼
   ┌──────────────────────────────────────────┐
   │ HAProxy  <rede>.10  (send-proxy-v2)      │
   └──────┬─────────────┬─────────────┬───────┘
          │             │             │      escrita: galera1 → (reserva) galera2 → galera3
          ▼             ▼             ▼      leitura: os três (leastconn)
   ┌───────────┐ ┌───────────┐ ┌───────────┐
   │ galera1   │ │ galera2   │ │ galera3   │  agente :9200 → "up" só se Synced
   │ <rede>.11 │◄┤ <rede>.12 │◄┤ <rede>.13 │  replicação Galera 4567, IST 4568, SST 4444
   └───────────┘ └───────────┘ └───────────┘
     node1/data    node2/data    node3/data
```

| Porta | Onde | Para quê |
|---|---|---|
| `3306` (`WRITE_PORT`) | anfitrião → HAProxy | Escritas e leituras das aplicações — sempre **um** nó |
| `3307` (`READ_PORT`) | anfitrião → HAProxy | Só leituras, repartidas pelos três nós |
| `8404` (`HAPROXY_STATS_PORT`) | anfitrião → HAProxy | Página de estado (utilizador + hash SHA-512 no `.env`) |
| `3306`, `4567`, `4568`, `4444`, `9200` | só rede interna | SQL, replicação, IST, SST e agente de estado |

Os nós não têm portas no anfitrião: tudo passa pelo HAProxy.

---

## Instalação rápida

Por SSH, como root (no Synology: Painel de controlo → Terminal e SNMP → Ativar SSH):

```bash
sudo -i
curl -fsSL https://raw.githubusercontent.com/<utilizador>/projetos/main/docker/mariadb-galera/setup.sh -o /tmp/setup-galera.sh
bash /tmp/setup-galera.sh
```

> `<utilizador>` é o dono do repositório no GitHub. Leia o script antes de o correr como root.

**Pasta de instalação:** não há caminho fixo. Na 1.ª execução o setup pergunta onde fica o cluster e guarda a resposta em
`~/.config/mariadb-galera.conf` (do root) e como `INSTALL_DIR` no `.env`; depois propõe-na (Enter para manter). Neste
README, `<pasta>` é essa pasta e `<pasta-mariadb>` a do `mariadb-synology` (se o setup a encontrar, mostra-a ao importar).

O assistente pergunta:

| Pergunta | Omissão | Notas |
|---|---|---|
| Pasta do cluster | 1.ª vez: nenhuma (obrigatória); depois a guardada | Caminho absoluto; a pasta-mãe tem de existir |
| Versão da MariaDB | `11.4` | Imagem `mariadb:<versão>` (a mesma nos três nós) |
| Nome do cluster | `galera` | Também prefixo dos containers: `galera1..3`, `galera-haproxy` |
| Fuso horário | `Europe/Lisbon` | |
| Rede interna | `10.230.0` | Uma `/24` que **não** exista na sua rede: HAProxy `.10`, nós `.11 .12 .13` |
| Porta de escrita / leitura / estado | `3306` / `3307` / `8404` | Avisa se a porta já estiver em uso (ex.: o `mariadb-synology`) |
| Endereço da página de estado | `0.0.0.0` | `127.0.0.1` = só na própria máquina |
| Memória do InnoDB por nó | `256M` | São três nós: o total é o triplo |
| Password do root (2×) | — | Mínimo 12; fica só o hash |
| Utilizador administrador e de onde liga | — | Sem valor por omissão; ex.: `192.0.2.%` |
| Password do administrador (2×) | — | Só o hash vai para o `.env` |
| Rede dos utilizadores das aplicações | a do administrador | Usada pelo `create-db.sh` |
| Utilizador e password da página de estado | — | Password guardada em hash SHA-512 (`openssl passwd -6`) |
| Dias a guardar os backups | `14` | |
| Importar uma pasta `data/` existente | vazio | Ex.: `<pasta-mariadb>/data` (ver [Migrar do mariadb-synology](#migrar-do-mariadb-synology)) |

Depois arranca **um nó de cada vez**: `galera1` (cria o cluster), espera por **Synced**, `galera2` e `galera3`
(recebem uma cópia completa), o HAProxy e mostra o `status.sh`.

| Opção | Efeito |
|---|---|
| `--dir /caminho/para/mariadb-galera` | Propõe esta pasta em vez da guardada |
| `--no-start` | Prepara sem arrancar |
| `--export DIR` | Só escreve os ficheiros do projeto (sem `.env` e sem perguntas) — foi assim que se geraram os desta pasta |

Correr o setup outra vez é seguro: pergunta se mantém o `.env` e não apaga `node*/data` nem `backup/`. Com dados já
existentes arranca tudo com `docker compose up -d` e os nós entendem-se sozinhos.

---

## Estrutura criada

```
<pasta>/
├── docker-compose.yml       # galera1..3 + haproxy, rede interna com IPs fixos
├── .env                     # versão, rede, portas, hashes (chmod 600, nunca no Git)
├── .env.example
├── conf/
│   ├── custom.cnf           # configuração comum da MariaDB
│   ├── galera.cnf           # wsrep: provider, SST mariabackup, pc.recovery, gcache
│   └── haproxy.cfg          # escrita / leitura / estado
├── bin/
│   ├── galera-start.sh      # entrypoint dos nós (criar ou juntar-se ao cluster)
│   └── galera-agent.sh      # agente do HAProxy (up/down)
├── init/00-root.sh          # root com password (hash) e socket (1.ª inicialização)
├── init/01-admin.sh         # administrador remoto (1.ª inicialização)
├── node1/data  node2/data  node3/data
├── backup/                  # cópias do backup.sh
└── scripts/
    ├── common.sh  status.sh  backup.sh  create-db.sh  restore.sh  recover.sh  rolling-restart.sh
    └── setup.sh             # cópia do setup usado
```

---

## Como os nós arrancam (`bin/galera-start.sh`)

O Galera precisa que **um** nó crie o cluster (`--wsrep-new-cluster`) e que os outros se juntem. Fazer isto à mão em
cada arranque é o erro mais comum; aqui o entrypoint decide:

| Situação no `data/` do nó | Decisão |
|---|---|
| Ficheiro `galera-bootstrap` (pedido do `recover.sh`) | Cria o cluster a partir deste nó |
| Vazio — nó 1 | Cria um cluster novo (se nenhum outro nó estiver ativo) |
| Vazio — nós 2 e 3 | Junta-se e recebe uma cópia completa (SST) |
| Dados sem `grastate.dat` (importados) — nó 1 | Cria o cluster com esses dados (se nenhum outro estiver ativo) |
| `safe_to_bootstrap: 1` e sem `gvwstate.dat` | Foi o último a parar com fecho limpo: cria o cluster (se nenhum outro estiver ativo) |
| `gvwstate.dat` (paragem sem fecho limpo) | Espera pelos outros: o `pc.recovery` refaz o cluster quando os três voltam |
| Restantes | Junta-se ao cluster |

"Outro nó ativo" = responde na porta SQL, o que só acontece quando já pertence a um cluster a funcionar — assim nunca
se criam dois clusters. Um nó que não encontra o cluster termina e o Docker volta a arrancá-lo até conseguir.

| Acontecimento | O que acontece |
|---|---|
| Reiniciar a máquina (paragem limpa) | O último nó a parar fica `safe_to_bootstrap: 1`, cria o cluster ao arrancar e os outros juntam-se. `stop_grace_period: 2m` dá tempo ao fecho limpo |
| Falha de energia | Os três ficam com `gvwstate.dat`; ao voltarem, o `pc.recovery` refaz o cluster sozinho. Se não refizer: `recover.sh` |
| Um nó cai | Os outros dois continuam (quórum 2/3); o HAProxy deixa de lhe enviar ligações. Ao voltar recebe só o que falta (IST, até 512 MB no gcache) |
| Dois nós caem | O que resta fica **non-Primary** e recusa consultas (proteção contra split-brain) até os outros voltarem |

---

## Scripts

| Script | Uso |
|---|---|
| `status.sh [--schema]` | Container, saúde, `wsrep_cluster_status`, tamanho, estado e `grastate.dat` de cada nó, portas do HAProxy. `--schema` lista tabelas que não são InnoDB ou sem chave primária. Código 1 se não houver 3 nós Synced |
| `backup.sh [--db NOME] [--keep DIAS] [--node N] [--dry-run]` | Igual ao do `mariadb-synology`, mas num nó de leitura (galera3 → galera2 → galera1, o primeiro Synced) |
| `create-db.sh <bd> <utilizador> [host] [--readonly] [--random]` / `--list` | Cria no nó de escrita; o Galera replica |
| `restore.sh <ficheiro.sql.gz>` | Repõe no nó de escrita (aceita cópias do `mariadb-synology`) |
| `recover.sh [--yes]` | Sem nenhum nó Primary: para os três, lê a última transação de cada um (`grastate.dat` ou `--wsrep-recover`), cria o cluster a partir do mais avançado e junta os outros |
| `rolling-restart.sh [--pull]` | Reinicia galera3, galera2 e galera1, um de cada vez, esperando por Synced (alterações em `conf/` ou nova 11.4.x) |

Backup no DSM → Painel de controlo → Agendador de tarefas → Criar → Tarefa agendada → Script definido pelo utilizador:

| Campo | Valor |
|---|---|
| Utilizador | `root` |
| Agenda | Diária (ex.: 03:30) |
| Script | `bash <pasta>/scripts/backup.sh` |
| Notificação | Enviar detalhes por email só quando o script terminar de forma anormal |

---

## Usar no portal (e noutras aplicações)

| Ponto | O que fazer |
|---|---|
| Ligação | Host = IP da máquina, porta **3306** (escrita). A `3307` só para relatórios/leituras |
| `GET_LOCK()` / `LOCK TABLES` | **Não são replicados** pelo Galera: por isso a porta de escrita envia tudo para **um** nó. Não usar a 3307 para código que use locks |
| Tabelas | Todas **InnoDB** e com **chave primária** (`status.sh --schema`). MyISAM não replica |
| Conflitos | Escrever em dois nós ao mesmo tempo pode dar `Deadlock found` no commit; com um só nó de escrita não acontece |
| Transações grandes | Cada transação é enviada inteira aos outros nós: importações enormes em lotes |
| Ler logo a seguir a escrever na 3307 | A replicação é síncrona na confirmação, mas a aplicação pode ler um instante antes; usar a 3306 ou `SET SESSION wsrep_sync_wait = 1` |

---

## Migrar do mariadb-synology

| Passo | Comando |
|---|---|
| 1. Backup da origem | `bash <pasta-mariadb>/scripts/backup.sh` |
| 2. Ver se as tabelas servem para Galera | depois de importar: `status.sh --schema` (converter: `ALTER TABLE t ENGINE=InnoDB`, acrescentar chave primária) |
| 3a. Importar os ficheiros (rápido) | Parar a origem (`docker stop mariadb`), escolher outra porta de escrita **ou** a mesma 3306 com a origem parada, e no setup indicar `<pasta-mariadb>/data` — é copiada para `node1/data` (a origem fica intacta). A versão tem de ser a mesma |
| 3b. Ou repor os backups | Setup com cluster vazio e depois `restore.sh .../users.sql.gz` e `restore.sh .../<bd>.sql.gz` |
| 4. Apontar as aplicações | Mesmo IP, porta de escrita |

Com dados importados, o setup verifica se o root entra pelo socket (pede a password atual uma vez para o corrigir), prepara
o `mysql@localhost` para as cópias entre nós (SST) e cria o administrador do `.env` se não existir.

---

## Atualizar a versão

| Tipo | Como |
|---|---|
| Dentro da 11.4 (ex.: 11.4.x → 11.4.y) | `MARIADB_VERSION=11.4` já apanha a mais recente: `bash scripts/rolling-restart.sh --pull` |
| Mudar de série (ex.: 11.4 → 11.8) | Backup, ler as notas da MariaDB, mudar `MARIADB_VERSION` e `rolling-restart.sh --pull`; num nó de cada vez correr `docker exec galeraN mariadb-upgrade -uroot` se o log pedir |

---

## Problemas

| Sintoma | Causa provável e solução |
|---|---|
| `users.sql.gz` falha com `Illegal mix of collations (utf8mb4_unicode_ci…) and (utf8mb4_uca1400_ai_ci…)` | Na 11.4 a ligação utf8mb4 usa `uca1400` e as vistas de sistema `unicode_ci`. O `conf/custom.cnf` atual tem `character_set_collations = utf8mb4=utf8mb4_unicode_ci`; numa instalação anterior acrescentar a linha e reiniciar (ou `SET GLOBAL character_set_collations='utf8mb4=utf8mb4_unicode_ci'`) |
| `use um caminho absoluto` com um caminho certo | Colou vários comandos de uma vez: as linhas seguintes ficaram como respostas do assistente. Correr o `bash setup.sh` sozinho (a versão atual descarta o que foi colado antes da 1.ª pergunta) |
| `status.sh` mostra `non-Primary` em todos | O cluster perdeu o quórum (ex.: falha de energia): `bash scripts/recover.sh` |
| Nó 2/3 em ciclo de reinícios a juntar-se | `docker logs galera2`: SST a falhar? Ver se `mysql@localhost` existe com `RELOAD, PROCESS, LOCK TABLES, BINLOG MONITOR` e espaço em disco |
| `WSREP has not yet prepared node for application use` | Ligação direta a um nó que não está Synced; usar o HAProxy |
| HAProxy mostra todos DOWN | Os agentes respondem `down` (nós não Synced) ou o root não entra pelo socket: `status.sh` |
| `não aceita o root pelo socket` / nenhum nó Synced com os nós a correr | Cluster criado antes do `init/00-root.sh` (a imagem cria o root só com password): os scripts pedem **uma vez** a password do root e acrescentam o socket num nó (replica para os outros) |
| `It may not be safe to bootstrap the cluster` | Um nó tentou criar o cluster sem ser o mais avançado; não forçar à mão: `recover.sh` escolhe o certo |
| Erro de rede ao arrancar (`Pool overlaps`) | A rede interna coincide com outra: mudar `GALERA_NET_PREFIX` no `.env` |
| Utilizador com host `192.0.2.%` não entra | Ligação feita a partir da própria máquina chega como `<rede>.1`; de outro computador vê-se o IP real |

---

## Licença

Apache 2.0 (ver `LICENSE` e `NOTICE` na raiz do repositório).
