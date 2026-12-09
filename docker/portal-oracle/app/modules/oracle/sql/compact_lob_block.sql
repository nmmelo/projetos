-- Bloco PL/SQL do compact_lob (oracledb/scripts/compact_lob), executado pelo portal como o shrink (mesmo
-- acompanhamento: V$SESSION.ACTION / V$SESSION_LONGOPS com OPNAME 'SHRINK_TS' e linhas em direto por DBMS_PIPE).
-- Analisa e compacta segmentos LOB (BLOB/CLOB/NCLOB):
--   1) procura os LOBs do tablespace (ou de TODOS), ou de uma tabela/coluna
--   2) compara o tamanho do segmento com os dados reais (linhas, nao nulas, DBMS_LOB.GETLENGTH) e estima o libertavel
--   3) em EXECUTAR compacta os LOBs com ganho >= minimo:
--        SHRINK SPACE (BasicFile em ASSM, ou SecureFile em 21c+) | MOVE LOB (SecureFile antes do 21c, sem ASSM,
--        ou se o SHRINK falhar), reconstroi indices UNUSABLE, estatisticas e, opcionalmente, resize dos datafiles
-- Marcadores substituidos pelo portal com valores ja validados:
--   &p_ts (tablespace, TODOS ou vazio) &p_owner &p_tabela &p_coluna (vazios = todos) &p_modo ANALISE|EXECUTAR
--   &p_online S|N &p_min_ganho (MB) &p_metodo AUTO|SHRINK|MOVE &p_stats S|N &p_resize S|N &p_forcar S|N
--   &p_paralelo (contagem; 0 = sem hint) &p_pipe
DECLARE
  c_sel     CONSTANT VARCHAR2(128) := UPPER(TRIM('&p_ts'));
  c_owner   CONSTANT VARCHAR2(128) := UPPER(TRIM('&p_owner'));
  c_tab     CONSTANT VARCHAR2(128) := UPPER(TRIM('&p_tabela'));
  c_col     CONSTANT VARCHAR2(128) := UPPER(TRIM('&p_coluna'));
  c_exec    CONSTANT BOOLEAN       := UPPER(TRIM('&p_modo')) = 'EXECUTAR';
  c_online  CONSTANT VARCHAR2(1)   := UPPER(TRIM('&p_online'));
  c_min     CONSTANT NUMBER        := &p_min_ganho * 1048576;
  c_metodo  CONSTANT VARCHAR2(10)  := UPPER(TRIM('&p_metodo'));
  c_stats   CONSTANT BOOLEAN       := UPPER(TRIM('&p_stats')) = 'S';
  c_resize  CONSTANT BOOLEAN       := UPPER(TRIM('&p_resize')) = 'S';
  c_forcar  CONSTANT BOOLEAN       := UPPER(TRIM('&p_forcar')) = 'S';
  c_par     CONSTANT PLS_INTEGER   := &p_paralelo;
  c_exec_s  CONSTANT VARCHAR2(1)   := CASE WHEN UPPER(TRIM('&p_modo')) = 'EXECUTAR' THEN 'S' ELSE 'N' END;
  c_stats_s CONSTANT VARCHAR2(1)   := UPPER(TRIM('&p_stats'));
  c_resize_s CONSTANT VARCHAR2(1)  := UPPER(TRIM('&p_resize'));
  c_margem  CONSTANT NUMBER        := 10;           -- MB acima do HWM no resize
  c_major   CONSTANT PLS_INTEGER   := DBMS_DB_VERSION.VERSION;

  g_pipe     VARCHAR2(128) := '&p_pipe';
  g_pipe_ok  BOOLEAN       := g_pipe IS NOT NULL;
  g_rindex   BINARY_INTEGER := DBMS_APPLICATION_INFO.SET_SESSION_LONGOPS_NOHINT;
  g_slno     BINARY_INTEGER;
  g_base     NUMBER := 0;
  g_fatia    NUMBER := 1000;

  v_ed       VARCHAR2(2);
  v_cs       VARCHAR2(64);
  v_online   BOOLEAN;
  v_fclob    PLS_INTEGER := 1;
  v_ok       PLS_INTEGER := 0;
  v_err      PLS_INTEGER := 0;
  g_last     VARCHAR2(4000);
  v_est_tot  NUMBER := 0;
  v_resize_ok NUMBER := 0;
  v_falhou   BOOLEAN;
  v_sem_priv VARCHAR2(400);

  TYPE r_lob IS RECORD (owner VARCHAR2(128), tab VARCHAR2(128), col VARCHAR2(4000), seg VARCHAR2(128),
                        part VARCHAR2(128), lpart VARCHAR2(128), dtype VARCHAR2(30), sf VARCHAR2(3),
                        bytes NUMBER, ts VARCHAR2(128), ssm VARCHAR2(10), rm VARCHAR2(10),
                        linhas NUMBER, nn NUMBER, dados NUMBER, lib NUMBER, met VARCHAR2(10),
                        cmd VARCHAR2(4000), esp VARCHAR2(10), est VARCHAR2(200), res VARCHAR2(60),
                        depois NUMBER, erros PLS_INTEGER, cand BOOLEAN);
  TYPE t_lob IS TABLE OF r_lob INDEX BY PLS_INTEGER;
  L t_lob;
  n PLS_INTEGER := 0;

  TYPE t_set IS TABLE OF PLS_INTEGER INDEX BY VARCHAR2(300);
  g_ts_res  t_set;     -- tablespaces a fazer resize
  g_stats   t_set;     -- tabelas para estatisticas (OWNER|TABELA)

  PROCEDURE p(m VARCHAR2) IS
  BEGIN
    DBMS_OUTPUT.PUT_LINE(m);
    IF g_pipe_ok THEN
      BEGIN
        EXECUTE IMMEDIATE 'DECLARE r INTEGER; BEGIN DBMS_PIPE.RESET_BUFFER; ' ||
                          'DBMS_PIPE.PACK_MESSAGE(:1); r := DBMS_PIPE.SEND_MESSAGE(:2, 0, 4194304); END;'
          USING NVL(SUBSTR(m, 1, 4000), ' '), g_pipe;
      EXCEPTION WHEN OTHERS THEN
        g_pipe_ok := FALSE;
      END;
    END IF;
  END;

  PROCEDURE passo(a VARCHAR2, pct NUMBER DEFAULT NULL) IS
  BEGIN
    DBMS_APPLICATION_INFO.SET_MODULE('SHRINK_TS', SUBSTR(a, 1, 64));
    IF pct IS NOT NULL THEN
      DBMS_APPLICATION_INFO.SET_SESSION_LONGOPS(
        rindex => g_rindex, slno => g_slno, op_name => 'SHRINK_TS',
        sofar => LEAST(ROUND(g_base + g_fatia * pct / 100), 1000), totalwork => 1000,
        target_desc => SUBSTR(a, 1, 32), units => 'permil');
    END IF;
  END;

  FUNCTION q(x VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN '"' || REPLACE(x, '"', '') || '"'; END;
  FUNCTION qc(x VARCHAR2) RETURN VARCHAR2 IS   -- colunas LOB podem ja vir com aspas (atributos de tipos)
  BEGIN RETURN CASE WHEN INSTR(x, '"') > 0 THEN x ELSE q(x) END; END;
  FUNCTION mb(b NUMBER) RETURN VARCHAR2 IS BEGIN RETURN TO_CHAR(NVL(b, 0) / 1048576, 'FM999999990.00'); END;
  FUNCTION nome(i PLS_INTEGER) RETURN VARCHAR2 IS
  BEGIN RETURN L(i).owner || '.' || L(i).tab || '.' || REPLACE(L(i).col, '"', '') ||
               CASE WHEN L(i).part IS NOT NULL THEN ':' || L(i).part END; END;
  FUNCTION tab_ref(i PLS_INTEGER) RETURN VARCHAR2 IS BEGIN RETURN q(L(i).owner) || '.' || q(L(i).tab); END;

  -- Executa (em EXECUTAR) e devolve TRUE se correu bem; p_conta = FALSE: erro esperado (aviso, nao conta)
  FUNCTION run(s VARCHAR2, p_conta BOOLEAN DEFAULT TRUE) RETURN BOOLEAN IS
  BEGIN
    p('  ' || s || ';');
    g_last := NULL;
    IF NOT c_exec THEN RETURN TRUE; END IF;
    BEGIN
      EXECUTE IMMEDIATE s;
      v_ok := v_ok + 1;
      p('     -- OK');
      RETURN TRUE;
    EXCEPTION WHEN OTHERS THEN
      g_last := SQLERRM;
      IF p_conta THEN
        v_err := v_err + 1;
        p('     -- ERRO: ' || SQLERRM);
      ELSE
        p('     -- aviso: ' || REPLACE(SQLERRM, 'ORA-', 'ORA '));
      END IF;
      RETURN FALSE;
    END;
  END;

  PROCEDURE run_p(s VARCHAR2) IS b BOOLEAN; BEGIN b := run(s); END;

  FUNCTION shrink_ok(i PLS_INTEGER) RETURN BOOLEAN IS
  BEGIN
    IF L(i).sf = 'YES' THEN RETURN c_major >= 21; END IF;
    RETURN L(i).ssm = 'AUTO';
  END;

  FUNCTION cmd_shrink(i PLS_INTEGER) RETURN VARCHAR2 IS
  BEGIN
    IF L(i).part IS NOT NULL THEN
      RETURN 'ALTER TABLE ' || tab_ref(i) || ' MODIFY PARTITION ' || q(L(i).part) || ' LOB (' || qc(L(i).col) || ') (SHRINK SPACE)';
    END IF;
    RETURN 'ALTER TABLE ' || tab_ref(i) || ' MODIFY LOB (' || qc(L(i).col) || ') (SHRINK SPACE)';
  END;

  FUNCTION cmd_move(i PLS_INTEGER) RETURN VARCHAR2 IS
    arm VARCHAR2(10) := CASE WHEN L(i).sf = 'YES' THEN 'SECUREFILE' ELSE 'BASICFILE' END;
  BEGIN
    IF L(i).part IS NOT NULL THEN
      RETURN 'ALTER TABLE ' || tab_ref(i) || ' MOVE PARTITION ' || q(L(i).part) || ' LOB (' || qc(L(i).col) ||
             ') STORE AS ' || arm || ' (TABLESPACE ' || q(L(i).ts) || ') UPDATE INDEXES' || CASE WHEN v_online THEN ' ONLINE' END;
    ELSIF v_online THEN
      RETURN 'ALTER TABLE ' || tab_ref(i) || ' MOVE ONLINE LOB (' || qc(L(i).col) || ') STORE AS ' || arm ||
             ' (TABLESPACE ' || q(L(i).ts) || ')';
    END IF;
    RETURN 'ALTER TABLE ' || tab_ref(i) || ' MOVE LOB (' || qc(L(i).col) || ') STORE AS ' || arm ||
           ' (TABLESPACE ' || q(L(i).ts) || ') UPDATE INDEXES';
  END;

  FUNCTION livre_ts(t VARCHAR2) RETURN NUMBER IS   -- livre + autoextend ate MAXBYTES (bytes)
    a NUMBER; b NUMBER;
  BEGIN
    SELECT NVL(SUM(bytes), 0) INTO a FROM dba_free_space WHERE tablespace_name = t;
    SELECT NVL(SUM(GREATEST(maxbytes - bytes, 0)), 0) INTO b FROM dba_data_files
     WHERE tablespace_name = t AND autoextensible = 'YES';
    RETURN a + b;
  END;

  -- espaco para o MOVE: copia do LOB (dados + 10% + 10 MB) e, com a tabela, o segmento da tabela
  FUNCTION espaco_move(i PLS_INTEGER) RETURN VARCHAR2 IS
    v_lob NUMBER := L(i).dados + L(i).dados / 10 + 10485760;
    v_tb NUMBER; v_tts VARCHAR2(128); v_l NUMBER; v_t NUMBER;
    v_o VARCHAR2(128) := L(i).owner; v_s VARCHAR2(128) := L(i).tab; v_p VARCHAR2(128) := L(i).part;
  BEGIN
    SELECT NVL(SUM(bytes), 0), MAX(tablespace_name) INTO v_tb, v_tts FROM dba_segments
     WHERE owner = v_o AND segment_name = v_s
       AND segment_type IN ('TABLE', 'TABLE PARTITION', 'TABLE SUBPARTITION')
       AND (v_p IS NULL OR partition_name = v_p);
    v_l := livre_ts(L(i).ts);
    IF v_tts IS NULL OR v_tts = L(i).ts THEN
      IF v_l >= v_lob + v_tb THEN RETURN 'OK'; END IF;
      p('     -- AVISO: espaco livre insuficiente para o MOVE (necessario ' || mb(v_lob + v_tb) || ' MB, livre ' || mb(v_l) || ' MB)');
      RETURN 'INSUF';
    END IF;
    v_t := livre_ts(v_tts);
    IF v_l >= v_lob AND v_t >= v_tb THEN RETURN 'OK'; END IF;
    p('     -- AVISO: espaco livre insuficiente para o MOVE (LOB ' || mb(v_lob) || ' MB em ' || L(i).ts || ', livre ' ||
      mb(v_l) || ' MB; tabela ' || mb(v_tb) || ' MB em ' || v_tts || ', livre ' || mb(v_t) || ' MB)');
    RETURN 'INSUF';
  END;

  FUNCTION seg_bytes(i PLS_INTEGER) RETURN NUMBER IS
    v NUMBER;
    v_o VARCHAR2(128) := L(i).owner; v_s VARCHAR2(128) := L(i).seg; v_p VARCHAR2(128) := L(i).lpart;
  BEGIN
    SELECT NVL(SUM(bytes), 0) INTO v FROM dba_segments
     WHERE owner = v_o AND segment_name = v_s AND (v_p IS NULL OR partition_name = v_p);
    RETURN v;
  END;

  PROCEDURE resize_ts(t VARCHAR2) IS
    v_alvo NUMBER; v_ganho NUMBER;
  BEGIN
    p('');
    p('===== Resize dos datafiles de ' || t || CASE WHEN NOT c_exec THEN ' (estimativa com o HWM ATUAL, antes da compactacao)' END || ' =====');
    p('  ' || RPAD('FILE', 6) || RPAD('FICHEIRO', 60) || LPAD('ATUAL_MB', 12) || LPAD('MIN_MB', 12) || LPAD('GANHO_MB', 12));
    FOR rf IN (SELECT f.file_id, f.file_name, f.bytes, NVL(h.hwm, 0) hwm, ts.block_size
                FROM dba_data_files f
                JOIN dba_tablespaces ts ON ts.tablespace_name = f.tablespace_name
                LEFT JOIN (SELECT file_id, MAX(block_id + blocks - 1) hwm FROM dba_extents
                            WHERE tablespace_name = t GROUP BY file_id) h ON h.file_id = f.file_id
               WHERE f.tablespace_name = t ORDER BY f.file_id) LOOP
      v_alvo := CEIL((rf.hwm + 1) * rf.block_size / 1048576) + c_margem;
      v_ganho := FLOOR(rf.bytes / 1048576) - v_alvo;
      p('  ' || RPAD(rf.file_id, 6) || RPAD(SUBSTR(rf.file_name, 1, 59), 60) || LPAD(mb(rf.bytes), 12) ||
        LPAD(v_alvo, 12) || LPAD(GREATEST(v_ganho, 0), 12));
      IF v_ganho >= c_margem THEN
        IF run('ALTER DATABASE DATAFILE ' || rf.file_id || ' RESIZE ' || v_alvo || 'M') THEN
          IF c_exec THEN v_resize_ok := v_resize_ok + v_ganho; END IF;
        ELSIF INSTR(g_last, 'ORA-03297') > 0 THEN
          p('     -- ha extents acima do valor pedido: use o Shrink do tablespace para reorganizar o fim do datafile');
        END IF;
      END IF;
    END LOOP;
  END;

BEGIN
  DBMS_OUTPUT.ENABLE(NULL);
  passo('0 ambiente', 0);
  SELECT CASE WHEN MAX(banner) LIKE '%Enterprise%' THEN 'EE' ELSE 'SE' END INTO v_ed FROM v$version WHERE banner LIKE 'Oracle%';
  SELECT value INTO v_cs FROM nls_database_parameters WHERE parameter = 'NLS_CHARACTERSET';
  IF v_cs IN ('AL32UTF8', 'UTF8', 'UTFE', 'AL16UTF16') THEN v_fclob := 2; END IF;   -- CLOB multibyte: 2 bytes/caracter
  v_online := c_online = 'S' AND v_ed = 'EE';

  p('Compactacao de segmentos LOB - modo ' || CASE WHEN c_exec THEN 'EXECUTAR' ELSE 'ANALISE (nada sera alterado)' END);
  p(RPAD('Contentor', 24) || ': ' || SYS_CONTEXT('USERENV', 'CON_NAME') || ' (Oracle ' || c_major || ', ' || v_ed || ', ' || v_cs || ')');
  p(RPAD('Tablespace', 24) || ': ' || NVL(c_sel, '(qualquer)'));
  p(RPAD('Tabela/coluna', 24) || ': ' || CASE WHEN c_tab IS NOT NULL THEN c_owner || '.' || c_tab || CASE WHEN c_col IS NOT NULL THEN '.' || c_col END
                                              WHEN c_owner IS NOT NULL THEN c_owner || '.*' ELSE '(automatico)' END);
  p(RPAD('Metodo / ONLINE', 24) || ': ' || c_metodo || ' / ' || CASE WHEN v_online THEN 'S' ELSE 'N' END ||
    CASE WHEN c_online = 'S' AND NOT v_online THEN ' (sem Enterprise Edition: SEM ONLINE, a tabela fica bloqueada durante o MOVE)' END);
  p(RPAD('Ganho minimo', 24) || ': ' || (c_min / 1048576) || ' MB por LOB');
  p(RPAD('Estatisticas / resize', 24) || ': ' || CASE WHEN c_stats THEN 'S' ELSE 'N' END || ' / ' || CASE WHEN c_resize THEN 'S' ELSE 'N' END);
  IF c_major < 12 THEN
    p('-- ERRO: requer Oracle 12.2 ou superior');
    RETURN;
  END IF;
  -- privilegios do utilizador da ligacao (SYS/SYSDBA tem tudo)
  FOR pr IN (SELECT 'SELECT ANY TABLE' priv, 'contar os dados reais (sem ele so as tabelas com GRANT SELECT)' uso FROM dual
             UNION ALL SELECT 'ALTER ANY TABLE', 'SHRINK SPACE / MOVE LOB' FROM dual WHERE c_exec_s = 'S'
             UNION ALL SELECT 'ALTER ANY INDEX', 'REBUILD dos indices' FROM dual WHERE c_exec_s = 'S'
             UNION ALL SELECT 'ANALYZE ANY', 'estatisticas (DBMS_STATS)' FROM dual WHERE c_exec_s = 'S' AND c_stats_s = 'S'
             UNION ALL SELECT 'ALTER DATABASE', 'resize dos datafiles' FROM dual WHERE c_exec_s = 'S' AND c_resize_s = 'S') LOOP
    DECLARE v_t PLS_INTEGER;
    BEGIN
      SELECT COUNT(*) INTO v_t FROM session_privs WHERE privilege = TRIM(pr.priv);
      IF v_t = 0 THEN
        v_sem_priv := SUBSTR(v_sem_priv || TRIM(pr.priv) || ', ', 1, 400);
        p('-- AVISO: ' || USER || ' nao tem ' || TRIM(pr.priv) || ' (' || TRIM(pr.uso) || '): GRANT ' || TRIM(pr.priv) || ' TO ' || USER || ';');
      END IF;
    END;
  END LOOP;

  -- ===================================================================== 1. procura
  passo('1 procura dos LOBs', 2);
  p('');
  p('===== 1. Segmentos LOB =====');
  FOR r IN (
    WITH lb AS (
      SELECT owner, table_name, column_name, segment_name,
             CAST(NULL AS VARCHAR2(128)) partition_name, CAST(NULL AS VARCHAR2(128)) lob_partition_name,
             securefile, 'LOBSEGMENT' seg_type
        FROM dba_lobs
       WHERE partitioned = 'NO'
      UNION ALL
      SELECT table_owner, table_name, column_name, lob_name, partition_name, lob_partition_name,
             securefile, 'LOB PARTITION'
        FROM dba_lob_partitions
       WHERE composite = 'NO')
    SELECT lb.owner, lb.table_name, lb.column_name, lb.segment_name, lb.partition_name, lb.lob_partition_name,
           c.data_type, lb.securefile, s.bytes, s.tablespace_name, ts.segment_space_management, tb.row_movement
      FROM lb
      JOIN dba_users u        ON u.username = lb.owner AND u.oracle_maintained = 'N'
      JOIN dba_tab_columns c  ON c.owner = lb.owner AND c.table_name = lb.table_name AND c.column_name = lb.column_name
      JOIN dba_tables tb      ON tb.owner = lb.owner AND tb.table_name = lb.table_name AND tb.dropped = 'NO' AND tb.temporary = 'N'
      JOIN dba_segments s     ON s.owner = lb.owner AND s.segment_name = lb.segment_name AND s.segment_type = lb.seg_type
                             AND (lb.lob_partition_name IS NULL OR s.partition_name = lb.lob_partition_name)
      JOIN dba_tablespaces ts ON ts.tablespace_name = s.tablespace_name
     WHERE c.data_type IN ('BLOB', 'CLOB', 'NCLOB')
       AND (c_sel IS NULL
            OR (c_sel = 'TODOS' AND ts.contents = 'PERMANENT' AND ts.tablespace_name NOT IN ('SYSTEM', 'SYSAUX'))
            OR s.tablespace_name = c_sel)
       AND (c_owner IS NULL OR lb.owner = c_owner)
       AND (c_tab IS NULL OR lb.table_name = c_tab)
       AND (c_col IS NULL OR lb.column_name = c_col)
     ORDER BY s.bytes DESC) LOOP
    n := n + 1;
    L(n).owner := r.owner; L(n).tab := r.table_name; L(n).col := r.column_name; L(n).seg := r.segment_name;
    L(n).part := r.partition_name; L(n).lpart := r.lob_partition_name; L(n).dtype := r.data_type;
    L(n).sf := r.securefile; L(n).bytes := r.bytes; L(n).ts := r.tablespace_name;
    L(n).ssm := r.segment_space_management; L(n).rm := r.row_movement;
    L(n).met := '-'; L(n).esp := '-'; L(n).res := '-'; L(n).erros := 0; L(n).cand := FALSE; L(n).dados := 0; L(n).lib := 0;
  END LOOP;

  IF n = 0 THEN
    p('-- nenhum segmento LOB (BLOB/CLOB/NCLOB) de utilizador para o alvo indicado: nada a fazer');
  ELSE
    DECLARE v_tot NUMBER := 0; v_acima PLS_INTEGER := 0;
    BEGIN
      FOR i IN 1 .. n LOOP
        v_tot := v_tot + L(i).bytes;
        IF L(i).bytes >= c_min THEN v_acima := v_acima + 1; END IF;
      END LOOP;
      p(n || ' segmento(s) LOB, ' || mb(v_tot) || ' MB no total; ' || v_acima || ' com tamanho >= ganho minimo ' ||
        '(os restantes nao podem dar o ganho minimo e nao sao contados)');
    END;
    p('  ' || RPAD('N', 5) || RPAD('OWNER.TABELA.COLUNA[:PARTICAO]', 52) || RPAD('TIPO', 7) || RPAD('ARM', 5) ||
      RPAD('TABLESPACE', 24) || LPAD('SEG_MB', 12));
    FOR i IN 1 .. n LOOP
      p('  ' || RPAD(i, 5) || RPAD(SUBSTR(nome(i), 1, 51), 52) || RPAD(L(i).dtype, 7) ||
        RPAD(CASE WHEN L(i).sf = 'YES' THEN 'SF' ELSE 'BF' END, 5) || RPAD(L(i).ts, 24) || LPAD(mb(L(i).bytes), 12));
    END LOOP;
  END IF;

  -- ===================================================================== 2. analise (dados reais)
  IF n > 0 THEN
    p('');
    p('===== 2. Analise: tamanho do segmento vs dados reais (full scan de cada tabela) =====');
  END IF;
  FOR i IN 1 .. n LOOP
    g_base := 50; g_fatia := CASE WHEN c_exec THEN 400 ELSE 900 END;
    passo('2 contar ' || L(i).tab, (i - 1) * 100 / n);
    IF L(i).bytes < c_min THEN
      L(i).est := 'segmento < ganho minimo';
      CONTINUE;
    END IF;
    v_falhou := FALSE;
    DECLARE
      v_len NUMBER; v_f PLS_INTEGER := 1;
      v_sql VARCHAR2(4000);
    BEGIN
      v_sql := 'SELECT ' || CASE WHEN c_par > 0 THEN '/*+ PARALLEL(t ' || c_par || ') */ ' END ||
               'COUNT(*), COUNT(CASE WHEN t.' || qc(L(i).col) || ' IS NOT NULL THEN 1 END), NVL(SUM(DBMS_LOB.GETLENGTH(t.' || qc(L(i).col) || ')), 0) FROM ' ||
               tab_ref(i) || CASE WHEN L(i).part IS NOT NULL THEN ' PARTITION (' || q(L(i).part) || ')' END || ' t';
      EXECUTE IMMEDIATE v_sql INTO L(i).linhas, L(i).nn, v_len;
      IF L(i).dtype = 'NCLOB' THEN v_f := 2; ELSIF L(i).dtype = 'CLOB' THEN v_f := v_fclob; END IF;
      L(i).dados := v_len * v_f;
      L(i).lib := GREATEST(L(i).bytes - L(i).dados, 0);
      p('[' || i || '/' || n || '] ' || nome(i) || ': linhas=' || L(i).linhas || ' nao_nulas=' || L(i).nn ||
        ' dados=' || mb(L(i).dados) || ' MB segmento=' || mb(L(i).bytes) || ' MB libertavel=' || mb(L(i).lib) || ' MB');
    EXCEPTION WHEN OTHERS THEN
      L(i).est := 'erro na contagem';
      p('     -- ERRO na contagem de ' || nome(i) || ': ' || SQLERRM ||
        CASE WHEN SQLCODE = -1031 THEN ' (falta GRANT SELECT ANY TABLE TO ' || USER || ', ou GRANT SELECT ON ' ||
                                       tab_ref(i) || ' TO ' || USER || ')' END);
      v_err := v_err + 1;
      L(i).erros := 1;
      v_falhou := TRUE;
    END;
    IF v_falhou THEN
      CONTINUE;
    END IF;
    IF L(i).lib < c_min THEN
      L(i).est := 'ganho abaixo do minimo';
      CONTINUE;
    END IF;
    L(i).met := CASE c_metodo WHEN 'MOVE' THEN 'MOVE'
                              WHEN 'SHRINK' THEN CASE WHEN shrink_ok(i) THEN 'SHRINK' ELSE 'N/S' END
                              ELSE CASE WHEN shrink_ok(i) THEN 'SHRINK' ELSE 'MOVE' END END;
    IF L(i).met = 'N/S' THEN
      L(i).est := 'SHRINK nao suportado (SecureFile<21c ou sem ASSM): use AUTO ou MOVE';
      p('     -- AVISO: ' || L(i).est);
      CONTINUE;
    END IF;
    IF L(i).met = 'SHRINK' THEN
      L(i).cmd := cmd_shrink(i);
    ELSE
      L(i).cmd := cmd_move(i);
      L(i).esp := espaco_move(i);
    END IF;
    L(i).est := CASE WHEN L(i).nn = 0 THEN 'COLUNA VAZIA (tudo NULL)' ELSE 'a compactar' END;
    L(i).cand := TRUE;
    g_ts_res(L(i).ts) := 1;
    v_est_tot := v_est_tot + L(i).lib;
  END LOOP;

  IF n > 0 THEN
    p('');
    p('  ' || RPAD('N', 5) || RPAD('OWNER.TABELA.COLUNA[:PARTICAO]', 46) || RPAD('TIPO', 6) || RPAD('ARM', 4) ||
      LPAD('SEG_MB', 11) || LPAD('LINHAS', 12) || LPAD('NAO_NULL', 12) || LPAD('DADOS_MB', 11) || LPAD('LIBERT_MB', 11) ||
      '  ' || RPAD('METODO', 8) || RPAD('ESPACO', 7) || 'ESTADO');
    FOR i IN 1 .. n LOOP
      p('  ' || RPAD(i, 5) || RPAD(SUBSTR(nome(i), 1, 45), 46) || RPAD(L(i).dtype, 6) ||
        RPAD(CASE WHEN L(i).sf = 'YES' THEN 'SF' ELSE 'BF' END, 4) || LPAD(mb(L(i).bytes), 11) ||
        LPAD(NVL(TO_CHAR(L(i).linhas), '-'), 12) || LPAD(NVL(TO_CHAR(L(i).nn), '-'), 12) ||
        LPAD(CASE WHEN L(i).linhas IS NOT NULL THEN mb(L(i).dados) ELSE '-' END, 11) ||
        LPAD(CASE WHEN L(i).linhas IS NOT NULL THEN mb(L(i).lib) ELSE '-' END, 11) || '  ' ||
        RPAD(L(i).met, 8) || RPAD(L(i).esp, 7) || L(i).est);
    END LOOP;
    DECLARE v_c PLS_INTEGER := 0;
    BEGIN
      FOR i IN 1 .. n LOOP IF L(i).cand THEN v_c := v_c + 1; END IF; END LOOP;
      p('');
      p('LOBs a compactar: ' || v_c || ' | espaco libertavel estimado: ' || mb(v_est_tot) || ' MB');
    END;
  END IF;

  -- ===================================================================== 3. comandos / compactacao
  IF NOT c_exec THEN
    p('');
    p('===== 3. Comandos (modo ANALISE: nada foi alterado) =====');
    FOR i IN 1 .. n LOOP
      IF L(i).cand THEN
        IF L(i).met = 'SHRINK' AND L(i).rm <> 'ENABLED' THEN
          p('  ALTER TABLE ' || tab_ref(i) || ' ENABLE ROW MOVEMENT;');
          p('  ' || L(i).cmd || ';');
          p('  ALTER TABLE ' || tab_ref(i) || ' DISABLE ROW MOVEMENT;');
        ELSE
          p('  ' || L(i).cmd || ';');
        END IF;
      END IF;
    END LOOP;
  ELSE
    p('');
    p('===== 3. Compactacao =====');
    DECLARE v_k PLS_INTEGER := 0; v_tot PLS_INTEGER := 0;
    BEGIN
      FOR i IN 1 .. n LOOP IF L(i).cand THEN v_tot := v_tot + 1; END IF; END LOOP;
      FOR i IN 1 .. n LOOP
        IF NOT L(i).cand THEN CONTINUE; END IF;
        v_k := v_k + 1;
        g_base := 450; g_fatia := 450;
        passo('3 ' || L(i).met || ' ' || L(i).tab, (v_k - 1) * 100 / GREATEST(v_tot, 1));
        p('');
        p('>>> ' || nome(i) || ' (' || L(i).met || ', segmento ' || mb(L(i).bytes) || ' MB, libertavel ~' || mb(L(i).lib) || ' MB)');
        DECLARE
          v_ok_l BOOLEAN := FALSE; v_rm BOOLEAN := FALSE; v_e0 PLS_INTEGER := v_err;
          v_xo VARCHAR2(128); v_xt VARCHAR2(128);
        BEGIN
          IF L(i).met = 'SHRINK' THEN
            IF L(i).rm <> 'ENABLED' THEN
              v_rm := run('ALTER TABLE ' || tab_ref(i) || ' ENABLE ROW MOVEMENT');
            END IF;
            v_ok_l := run(L(i).cmd, c_metodo <> 'AUTO');
            IF NOT v_ok_l AND c_metodo = 'AUTO' THEN
              IF INSTR(g_last, 'ORA-10631') > 0 OR INSTR(g_last, 'ORA-10635') > 0 THEN
                p('     SHRINK nao suportado neste objeto: alternativa MOVE LOB');
                L(i).met := 'MOVE'; L(i).cmd := cmd_move(i); L(i).esp := espaco_move(i);
              ELSE
                v_err := v_err + 1;
                p('     -- ERRO: ' || g_last);
              END IF;
            END IF;
            IF v_rm THEN run_p('ALTER TABLE ' || tab_ref(i) || ' DISABLE ROW MOVEMENT'); END IF;
          END IF;
          IF NOT v_ok_l AND L(i).met = 'MOVE' THEN
            IF L(i).esp = 'INSUF' AND NOT c_forcar THEN
              p('     IGNORADO: espaco livre insuficiente para o MOVE (marque "forcar" ou aumente o tablespace)');
              L(i).res := 'IGNORADO (espaco)';
              CONTINUE;
            END IF;
            v_ok_l := run(L(i).cmd);
          END IF;
          -- indices UNUSABLE da tabela
          v_xo := L(i).owner; v_xt := L(i).tab;
          FOR x IN (SELECT ix.owner, ix.index_name, CAST(NULL AS VARCHAR2(128)) part
                      FROM dba_indexes ix
                     WHERE ix.table_owner = v_xo AND ix.table_name = v_xt
                       AND ix.status = 'UNUSABLE' AND ix.index_type <> 'LOB'
                    UNION ALL
                    SELECT pp.index_owner, pp.index_name, pp.partition_name
                      FROM dba_ind_partitions pp
                      JOIN dba_indexes ix ON ix.owner = pp.index_owner AND ix.index_name = pp.index_name
                     WHERE ix.table_owner = v_xo AND ix.table_name = v_xt
                       AND pp.status = 'UNUSABLE') LOOP
            run_p('ALTER INDEX ' || q(x.owner) || '.' || q(x.index_name) || ' REBUILD' ||
                  CASE WHEN x.part IS NOT NULL THEN ' PARTITION ' || q(x.part) END || CASE WHEN v_online THEN ' ONLINE' END);
          END LOOP;
          L(i).erros := v_err - v_e0;
          IF v_ok_l THEN
            L(i).depois := seg_bytes(i);
            L(i).res := L(i).met || ' OK';
            p('     OK: ' || mb(L(i).bytes) || ' MB -> ' || mb(L(i).depois) || ' MB (libertado ' || mb(L(i).bytes - L(i).depois) || ' MB)');
            g_stats(L(i).owner || '|' || L(i).tab) := 1;
          ELSE
            L(i).res := 'ERRO';
          END IF;
        END;
      END LOOP;
    END;

    -- estatisticas
    IF c_stats AND g_stats.COUNT > 0 THEN
      g_base := 900; g_fatia := 50;
      passo('4 estatisticas', 0);
      p('');
      p('===== 4. Estatisticas do otimizador =====');
      DECLARE k VARCHAR2(300) := g_stats.FIRST;
      BEGIN
        WHILE k IS NOT NULL LOOP
          p('  EXEC DBMS_STATS.GATHER_TABLE_STATS(''' || SUBSTR(k, 1, INSTR(k, '|') - 1) || ''', ''' || SUBSTR(k, INSTR(k, '|') + 1) || ''', cascade => TRUE);');
          BEGIN
            DBMS_STATS.GATHER_TABLE_STATS(ownname => SUBSTR(k, 1, INSTR(k, '|') - 1), tabname => SUBSTR(k, INSTR(k, '|') + 1), cascade => TRUE);
            p('     -- OK');
          EXCEPTION WHEN OTHERS THEN
            v_err := v_err + 1;
            p('     -- ERRO: ' || SQLERRM);
          END;
          k := g_stats.NEXT(k);
        END LOOP;
      END;
    END IF;
  END IF;

  -- resize dos datafiles
  IF c_resize AND g_ts_res.COUNT > 0 THEN
    g_base := 950; g_fatia := 50;
    passo('5 resize', 0);
    DECLARE k VARCHAR2(300) := g_ts_res.FIRST;
    BEGIN
      WHILE k IS NOT NULL LOOP
        resize_ts(k);
        k := g_ts_res.NEXT(k);
      END LOOP;
    END;
  END IF;

  -- ===================================================================== resumo (formato lido pelo portal)
  g_base := 0; g_fatia := 1000;
  passo('fim', 100);
  p('');
  p('=============================================================================');
  p('===== RESUMO GLOBAL (' || CASE WHEN c_exec THEN 'EXECUTAR' ELSE 'ANALISE - ganho estimado' END ||
    ') - LOBs - contentor ' || SYS_CONTEXT('USERENV', 'CON_NAME') || ' =====');
  p(RPAD('LOB (OWNER.TABELA.COLUNA[:PARTICAO])', 46) || LPAD('ANTES_MB', 10) || LPAD('DEPOIS_MB', 11) ||
    LPAD('GANHO_MB', 10) || LPAD('REORG', 7) || LPAD('ERROS', 7) || '  ESTADO');
  p(RPAD('-', 120, '-'));
  DECLARE v_g NUMBER := 0; v_d NUMBER; v_gn NUMBER; v_nm VARCHAR2(4000);
  BEGIN
    FOR i IN 1 .. n LOOP
      IF L(i).linhas IS NULL AND NOT L(i).cand THEN CONTINUE; END IF;     -- nao contados (abaixo do minimo)
      IF c_exec THEN
        v_d := CASE WHEN L(i).depois IS NOT NULL THEN ROUND(L(i).depois / 1048576) END;
        v_gn := CASE WHEN L(i).depois IS NOT NULL THEN ROUND((L(i).bytes - L(i).depois) / 1048576) ELSE 0 END;
      ELSE
        v_d := ROUND((L(i).bytes - CASE WHEN L(i).cand THEN L(i).lib ELSE 0 END) / 1048576);
        v_gn := CASE WHEN L(i).cand THEN ROUND(L(i).lib / 1048576) ELSE 0 END;
      END IF;
      v_nm := REPLACE(nome(i), ' ', '_');
      p(v_nm || RPAD(' ', GREATEST(1, 46 - LENGTH(v_nm))) || LPAD(ROUND(L(i).bytes / 1048576), 10) ||
        LPAD(NVL(TO_CHAR(v_d), '-'), 11) || LPAD(v_gn, 10) || LPAD('-', 7) || LPAD(L(i).erros, 7) || '  ' ||
        CASE WHEN c_exec AND L(i).cand THEN L(i).res WHEN L(i).cand THEN L(i).met ELSE L(i).est END);
      v_g := v_g + NVL(v_gn, 0);
    END LOOP;
    p(RPAD('-', 120, '-'));
    p(RPAD('TOTAL', 30) || LPAD(' ', 21) || LPAD(v_g, 10));
    IF c_resize AND c_exec THEN
      p('Devolvido ao disco (resize): ' || v_resize_ok || ' MB');
    ELSIF NOT c_resize THEN
      p('O espaco fica livre DENTRO do tablespace; para o devolver ao disco use o resize ou o Shrink do tablespace.');
    END IF;
    IF c_exec THEN
      p('Comandos OK / ERRO: ' || v_ok || ' / ' || v_err);
    END IF;
  END;
END;
