# compact_lob.sh

Script Bash para **Linux** que analisa e compacta os **segmentos LOB** (`BLOB`/`CLOB`/`NCLOB`) de um tablespace Oracle. Compara o tamanho alocado de cada segmento com os dados reais da coluna e, em modo `EXECUTAR`, faz o `SHRINK SPACE` ou o `MOVE LOB`, reconstrói os índices `UNUSABLE`, atualiza as estatísticas e, se pedido, reduz os datafiles.

É o complemento do [`shrink_tablespace`](../../query/shrink_tablespace): segue a mesma lógica (`ANALISE` / `EXECUTAR`, PDB, ganho mínimo), mas corre a partir da shell e trata só dos LOB, um a um, com log por execução.

---

## Requisitos

| Item | Detalhe |
|---|---|
| Sistema | Linux com Bash 4+ e `sqlplus` (via `ORACLE_HOME`, `PATH` ou `-s ORACLE_SID` + `oraenv`) |
| Versão Oracle | 12.2 ou superior |
| Operações ONLINE | Enterprise Edition. Noutras edições o script desliga o `ONLINE` sozinho e avisa |
| Privilégios | DBA: views `DBA_*`, `ALTER ANY TABLE`, `ALTER ANY INDEX`, `ALTER DATABASE` (resize) |
| Ligação | `ORACLE_CONNECT` (omissão `/ as sysdba`). A ligação é enviada pelo stdin do `sqlplus`, não aparece no `ps` |

---

## Modos de procura

| Forma | O que faz |
|---|---|
| `-t TABLESPACE` | **Automático**: procura todos os segmentos LOB de utilizador do tablespace |
| `-t TODOS` | Procura em todos os tablespaces permanentes (exceto SYSTEM e SYSAUX) |
| `-T OWNER.TABELA` | Todas as colunas LOB da tabela |
| `-T OWNER.TABELA.COLUNA` | Só essa coluna (também com `-o OWNER -T TABELA -c COLUNA`) |
| `-t` + `-T` | A tabela/coluna, só nos segmentos desse tablespace |
| `-L` | Lista os tablespaces que têm LOBs (número e tamanho) e sai |
| sem `-t`/`-T` | **Interativo**: lista as PDBs e os tablespaces com LOBs e pergunta os parâmetros |

São ignorados os owners mantidos pelo Oracle (`ORACLE_MAINTAINED = 'Y'`), as tabelas na recyclebin e as temporárias. Se não houver nenhum LOB para o alvo indicado, o script diz isso e sai com código 0.

---

## Passos

| Passo | Ação |
|---|---|
| 1. Ambiente | Liga à BD, muda para a PDB (`ALTER SESSION SET CONTAINER`), valida a versão, a edição e se a PDB está `READ WRITE` |
| 2. Tablespace | Confirma que existe, é permanente e está ONLINE, e se é ASSM |
| 3. Procura | Lista os segmentos LOB (`LOBSEGMENT` e `LOB PARTITION`) com tipo, armazenamento (`SF` = SecureFile, `BF` = BasicFile) e tamanho |
| 4. Análise | Para cada LOB com segmento ≥ ganho mínimo, conta as linhas, as não nulas e os dados reais. Decide o método e verifica o espaço para o `MOVE` |
| 5. Compactação | (`EXECUTAR`) `SHRINK` ou `MOVE`, índices `UNUSABLE` reconstruídos, tamanho antes/depois |
| 6. Estatísticas | (`EXECUTAR`, `-E S`) `DBMS_STATS.GATHER_TABLE_STATS(..., cascade => TRUE)` das tabelas alteradas |
| 7. Resize | (`-R`) Calcula o HWM de cada datafile e faz `RESIZE` até HWM + 10 MB |
| Resumo | Antes, depois, libertado e resultado de cada LOB |

### Análise

```sql
SELECT COUNT(*), COUNT(<coluna>), NVL(SUM(DBMS_LOB.GETLENGTH(<coluna>)), 0)
FROM   <owner>.<tabela> [PARTITION (<particao>)];
```

| Coluna | Significado |
|---|---|
| `SEG_MB` | Tamanho alocado do segmento LOB |
| `LINHAS` / `NAO_NULL` | Total de linhas e linhas com a coluna preenchida |
| `DADOS_MB` | Dados reais. `CLOB` em charset multibyte (AL32UTF8) e `NCLOB` contam 2 bytes por carácter |
| `LIBERT_MB` | Estimativa: `SEG_MB - DADOS_MB` |
| `METODO` | `SHRINK` ou `MOVE` |
| `ESPACO` | Para `MOVE`: `OK` ou `INSUF` (espaço livre + autoextend insuficiente) |
| `ESTADO` | `a compactar`, `COLUNA VAZIA (tudo NULL)`, `ganho abaixo do minimo`, `segmento < ganho minimo` |

Os segmentos mais pequenos do que o ganho mínimo não são contados (não podem dar esse ganho), o que poupa full scans.

### Escolha do método (`-k AUTO`)

| Situação | Comando |
|---|---|
| BasicFile em tablespace ASSM, ou SecureFile em 21c+ | `ENABLE ROW MOVEMENT` (se estava desligado) + `ALTER TABLE ... MODIFY LOB (col) (SHRINK SPACE)` + repõe o `ROW MOVEMENT` |
| SecureFile antes do 21c, ou sem ASSM | `ALTER TABLE ... MOVE ONLINE LOB (col) STORE AS SECUREFILE (TABLESPACE ...)` |
| Sem ONLINE | `ALTER TABLE ... MOVE LOB (col) STORE AS ... (TABLESPACE ...) UPDATE INDEXES` |
| LOB particionado | `ALTER TABLE ... MOVE PARTITION p LOB (col) STORE AS ... (TABLESPACE ...) UPDATE INDEXES [ONLINE]` |
| `ORA-10631` / `ORA-10635` no SHRINK | Passa para `MOVE` automaticamente |

`-k SHRINK` só faz shrink (os LOB sem suporte ficam marcados) e `-k MOVE` faz sempre `MOVE`.

### Espaço para o MOVE

O `MOVE` cria um segmento novo antes de largar o antigo e **move também a tabela**. O script exige, no tablespace do LOB, `dados reais + 10 % + 10 MB` e, no tablespace da tabela, o tamanho do segmento da tabela (somados se forem o mesmo). O espaço conta com o autoextend até `MAXBYTES`. Se não chegar, o LOB fica `IGNORADO (espaco)`; `-f` força.

---

## Parâmetros

| Opção | Omissão | Descrição |
|---|---|---|
| `-p PDB` | (vazio) | PDB. Vazio = contentor atual (BD não-CDB ou ligação já na PDB) |
| `-t TABLESPACE` | | Tablespace ou `TODOS` |
| `-T OBJ` | | `OWNER.TABELA` ou `OWNER.TABELA.COLUNA` |
| `-o OWNER` / `-c COLUNA` | | Alternativa ao formato com pontos |
| `-m MODO` | `ANALISE` | `ANALISE` só mostra; `EXECUTAR` aplica |
| `-O S\|N` | `S` | `ONLINE` nos MOVE e REBUILD |
| `-g MB` | `100` | Ganho mínimo por LOB |
| `-k METODO` | `AUTO` | `AUTO`, `SHRINK` ou `MOVE` |
| `-E S\|N` | `S` | Estatísticas no fim |
| `-R` | | Resize dos datafiles no fim |
| `-P N` | `0` | Hint `PARALLEL` na contagem (tabelas grandes) |
| `-f` | | Faz o MOVE mesmo com espaço estimado insuficiente |
| `-y` | | Sem confirmação em `EXECUTAR` (obrigatório sem terminal, ex. cron) |
| `-s ORACLE_SID` | | Define o SID e corre o `oraenv` se faltar o `ORACLE_HOME` |
| `-l DIR` | `./logs` | Diretoria dos logs |
| `-e FICHEIRO` | | Ficheiro env extra (pôr como 1.ª opção) |
| `-i` / `-L` / `-h` / `-V` | | Interativo / lista / ajuda / versão |

### Ficheiro env (opcional)

Se existir `compact_lob.env` ao lado do script, é lido no arranque (está no `.gitignore`). Ver [`compact_lob.env.example`](compact_lob.env.example).

| Variável | Equivale a |
|---|---|
| `ORACLE_CONNECT` | Ligação (ex. `/@<ALIAS_WALLET> as sysdba`) |
| `CL_PDB`, `CL_TABLESPACE` | `-p`, `-t` |
| `CL_MODO`, `CL_ONLINE`, `CL_MIN_GANHO`, `CL_METODO` | `-m`, `-O`, `-g`, `-k` |
| `CL_STATS`, `CL_RESIZE`, `CL_PARALELO`, `CL_LOG_DIR` | `-E`, `-R` (`S`), `-P`, `-l` |

---

## Utilização

```bash
chmod +x compact_lob.sh

# interativo
./compact_lob.sh

# tablespaces com LOBs numa PDB
./compact_lob.sh -p <PDB> -L

# 1) analise automatica do tablespace (nao altera nada)
./compact_lob.sh -p <PDB> -t <TS_LOB>

# analise de uma coluna
./compact_lob.sh -p <PDB> -T <OWNER>.<TABELA>.<COLUNA>

# 2) execucao, com resize dos datafiles no fim
./compact_lob.sh -p <PDB> -t <TS_LOB> -m EXECUTAR -R

# cron / sem terminal
./compact_lob.sh -s <ORACLE_SID> -p <PDB> -t <TS_LOB> -m EXECUTAR -y
```

Códigos de saída: `0` OK ou nada a fazer, `1` houve comandos com erro, `2` parâmetros, ligação ou validação.

---

## Logs

Cada pedido gera dois ficheiros em `logs/`:

| Ficheiro | Conteúdo |
|---|---|
| `compact_lob_<PDB>_<ALVO>_<MODO>_<AAAAMMDD_HHMMSS>.log` | Todo o output, com data/hora em cada passo |
| `compact_lob_<PDB>_<ALVO>_<MODO>_<AAAAMMDD_HHMMSS>.sql` | Em `ANALISE`: os comandos a executar (podem ser corridos à mão). Em `EXECUTAR`: os comandos executados |

Um ficheiro de lock (`flock`) impede duas execuções em simultâneo para o mesmo alvo.

### Acompanhar o progresso

```sql
SELECT sid, action, event, last_call_et seg, sql_id
FROM   v$session
WHERE  module = 'COMPACT_LOB';
```

---

## Notas e cuidados

- **Corra sempre primeiro em `ANALISE`**. Em `EXECUTAR` o script pede confirmação (exceto com `-y`).
- A contagem faz um **full scan** de cada tabela e lê o tamanho de cada LOB. Em tabelas grandes use `-P` ou corra fora de horas.
- `DADOS_MB` é uma estimativa: LOBs pequenos *inline* não ocupam o segmento LOB, e SecureFile com compressão/deduplicação ocupa menos do que o `GETLENGTH`.
- Sem `ONLINE` (Standard Edition), o `MOVE` **bloqueia a tabela para DML**. Use uma janela de manutenção.
- O `MOVE` e o `SHRINK` geram redo. Com Data Guard, verifique o lag.
- O espaço libertado fica **dentro** do tablespace. Para o devolver ao disco use `-R`. Se o resize der `ORA-03297` (extents no fim do ficheiro), use o [`shrink_tablespace`](../../query/shrink_tablespace) para reorganizar.
- No modo `ANALISE` com `-R`, o resize é estimado com o HWM **atual**, antes da compactação.
- LOBs de tabelas com subpartições (`composite`) não são tratados.
- Faça um **backup** antes de correr em produção.
