# Conversa: compactação de segmentos LOB

Chat de 3 de dezembro de 2026. A pergunta está como foi escrita; a resposta está resumida.

---

**Contexto:** procedimento de compactação de uma tabela com LOB (diagnóstico do tamanho alocado vs. dados
reais, `MOVE LOB` para SecureFile ou `SHRINK SPACE` para BasicFile, reconstrução de índices `UNUSABLE`,
estatísticas, validação do espaço e resize do datafile).

**Pergunta:**
> criar um script para linux do mesmo genero do shrink_tablespace, onde colocamos o tablespace, e ele vai verificar o lob, pode ter analisar e executar, podemos tb dizer a PDB, pode ser automatico e vai verificar o tablespace lob a procura ou podemos indicar o nome da tabela e coluna, podemos também no analisar e automatico verificar se existe algum, por cada pedido faz gera um log, basicamente é fazer isto, podes colocar no repositorio projeto, oracledb, script.

**Resposta:** foi criado o `compact_lob.sh` (Bash + `sqlplus`), nesta pasta:

| Pedido | Como ficou |
|---|---|
| Indicar o tablespace | `-t TABLESPACE` (ou `TODOS`) |
| Indicar a PDB | `-p PDB` (`ALTER SESSION SET CONTAINER`) |
| Analisar e executar | `-m ANALISE` (omissão, não altera nada) e `-m EXECUTAR` (com confirmação, ou `-y`) |
| Automático | Procura todos os segmentos LOB do tablespace; diz se não existe nenhum |
| Tabela e coluna | `-T OWNER.TABELA[.COLUNA]` |
| Log por pedido | `logs/compact_lob_<PDB>_<ALVO>_<MODO>_<data>.log` + `.sql` com os comandos |
| Procedimento | Tamanho vs. dados reais, `SHRINK`/`MOVE` conforme SecureFile/BasicFile/versão, índices `UNUSABLE`, estatísticas, validação antes/depois e resize opcional (`-R`) |

Extras: modo interativo (lista PDBs e tablespaces com LOBs), `-L` para listar, verificação de espaço antes do
`MOVE`, passagem automática para `MOVE` se o `SHRINK` der `ORA-10631`/`ORA-10635`, desligar o `ONLINE` fora da
Enterprise Edition e lock para não correr duas vezes sobre o mesmo alvo. Detalhes no [`README.md`](README.md).

---

**Pergunta (versão 1.0.1):**
> -- ERRO na contagem de <OWNER>.<TABELA>.<COLUNA>: ORA-00932: inconsistent datatypes: expected - got BLOB

**Resposta:** O `COUNT(coluna)` não aceita colunas LOB (ORA-00932). A contagem das linhas não nulas passa a
`COUNT(CASE WHEN coluna IS NOT NULL THEN 1 END)`; o resto da análise (`DBMS_LOB.GETLENGTH`) mantém-se.

