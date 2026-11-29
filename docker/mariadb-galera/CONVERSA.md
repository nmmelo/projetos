# Conversa: cluster MariaDB Galera em containers

Chat de 29 de novembro de 2026 (continuação do [`mariadb-synology`](../mariadb-synology/CONVERSA.md)). As perguntas
estão como foram escritas (sem dados reais); as respostas estão resumidas. Os ficheiros finais estão nesta pasta.

---

## 1. MySQL cluster em container?

**Pergunta:**
> Posso ter um MySQL cluster em container ?

**Resposta (resumo):** sim, com três opções:

| Opção | Notas |
|---|---|
| MariaDB Galera | Multi-master síncrono, 3 nós + HAProxy/MaxScale; o mais simples para quem já usa MariaDB |
| MySQL InnoDB Cluster | Group Replication + MySQL Router + MySQL Shell; obriga a passar para MySQL |
| Replicação primário/réplica | Mais simples, mas a mudança de primário é manual ou precisa de outra ferramenta |

Regras do Galera: 3 nós para haver quórum, só InnoDB, todas as tabelas com chave primária, e `GET_LOCK()` não é
replicado (as escritas devem ir para um nó).

---

## 2. Cluster na mesma máquina física

**Pergunta:**
> Podes prever outro projeto um MySQL cluster em container na mesma máquina física.

Escolha do motor: **MariaDB Galera** (3 nós MariaDB 11.4 multi-master + HAProxy, escritas num só nó, leituras nos três,
compatível com o portal e com o `mariadb-synology`).

**Resposta:** projeto `docker/mariadb-galera`:

| Peça | Decisão |
|---|---|
| `setup.sh` | Descarregado com `curl`, pergunta tudo, passwords só em hash (root e administrador `mysql_native_password`, página do HAProxy SHA-512), arranca um nó de cada vez |
| Rede | Rede interna com IPs fixos (`.10` HAProxy, `.11–.13` nós); só o HAProxy tem portas no anfitrião |
| Arranque | `bin/galera-start.sh` decide criar o cluster ou juntar-se (`safe_to_bootstrap`, `gvwstate.dat`, dados vazios ou importados) e nunca cria um segundo cluster se outro nó estiver ativo |
| HAProxy | 3306 escrita (galera1, reservas galera2/galera3, fecha as sessões de reserva quando galera1 volta), 3307 leitura (leastconn), 8404 estado com login; agente em cada nó responde `up` só se Synced; `send-proxy-v2` para a MariaDB ver o IP real do cliente |
| SST | `mariabackup` com `mysql@localhost` pelo socket (sem password em ficheiros); doador preferido: um nó de leitura |
| Scripts | `status.sh`, `backup.sh` (num nó de leitura), `create-db.sh`, `restore.sh`, `recover.sh` (falha de energia), `rolling-restart.sh` |
| Migração | Importar a pasta `data/` do `mariadb-synology` para o nó 1 ou repor os backups |

Aviso: na mesma máquina não há alta disponibilidade de hardware — protege contra a falha de um container e permite
reiniciar/atualizar um nó de cada vez; os backups continuam obrigatórios.
