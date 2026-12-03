#!/usr/bin/env bash
# =============================================================================
# compact_lob.sh
#
# Analisa e compacta segmentos LOB (BLOB/CLOB/NCLOB) de um tablespace Oracle.
#
# 1) Procura os segmentos LOB de um tablespace (ou de TODOS), ou de uma
#    tabela/coluna indicada
# 2) Compara o tamanho do segmento com os dados reais da coluna
#    (linhas, linhas nao nulas, DBMS_LOB.GETLENGTH) e estima o espaco libertavel
# 3) Em EXECUTAR compacta os LOBs com ganho >= minimo:
#      - SHRINK SPACE  (BasicFile em ASSM, ou SecureFile em 21c+)
#      - MOVE LOB      (SecureFile antes do 21c, sem ASSM, ou se o SHRINK falhar)
#    reconstroi indices UNUSABLE, atualiza estatisticas e, opcionalmente,
#    faz o resize dos datafiles
# 4) Cada execucao gera um log proprio (e um .sql com os comandos)
#
# Requisitos : Oracle 12.2+ (ONLINE requer Enterprise Edition), sqlplus,
#              utilizador com privilegios de DBA (por omissao "/ as sysdba")
# Uso        : ./compact_lob.sh -h
#              Correr SEMPRE primeiro em modo ANALISE (nao altera nada).
# =============================================================================
set -uo pipefail
umask 027

VERSION="1.0.1"
SCRIPT_NAME="$(basename -- "$0")"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# ---------- valores por omissao (podem vir do ficheiro env) ----------
[[ -r "${SCRIPT_DIR}/compact_lob.env" ]] && { set -a; . "${SCRIPT_DIR}/compact_lob.env"; set +a; }

PDB="${CL_PDB:-}"
TS="${CL_TABLESPACE:-}"
OWNER=""; TABELA=""; COLUNA=""
MODO="${CL_MODO:-ANALISE}"
ONLINE="${CL_ONLINE:-S}"
MIN_GANHO="${CL_MIN_GANHO:-100}"       # MB
METODO="${CL_METODO:-AUTO}"            # AUTO | SHRINK | MOVE
STATS="${CL_STATS:-S}"
RESIZE="${CL_RESIZE:-N}"
PARALELO="${CL_PARALELO:-0}"
FORCAR="N"; ASSUME_YES="N"; INTERATIVO="N"; LISTAR="N"
LOG_DIR="${CL_LOG_DIR:-${SCRIPT_DIR}/logs}"
ORACLE_CONNECT="${ORACLE_CONNECT:-/ as sysdba}"
RESIZE_MARGEM_MB=10                    # margem acima do HWM no resize
LOG=""; ACTION=""

# ---------- utilitarios ----------
ts_now() { date '+%Y-%m-%d %H:%M:%S'; }
log()    { printf '%s %s\n' "$(ts_now)" "$*"; }
linha()  { printf '%s\n' "-------------------------------------------------------------------------------------------------------------------"; }
titulo() { echo; linha; log "$*"; linha; }
die()    { log "ERRO: $*" >&2; exit 2; }
mb()     { awk -v b="${1:-0}" 'BEGIN { printf "%.2f", b / 1048576 }'; }
upper()  { printf '%s' "$1" | tr '[:lower:]' '[:upper:]'; }
lit()    { printf "'%s'" "${1//\'/\'\'}"; }            # literal SQL
qid()    { printf '"%s"' "${1//\"/\"\"}"; }            # identificador SQL
valid_ident() { [[ "$1" =~ ^[A-Za-z][A-Za-z0-9_\$#]{0,127}$ ]]; }

usage() {
    cat <<EOF
${SCRIPT_NAME} ${VERSION} - analisa e compacta segmentos LOB (BLOB/CLOB/NCLOB) em Oracle

Uso:
  ${SCRIPT_NAME} [opcoes]                    sem -t/-T num terminal: modo interativo
  ${SCRIPT_NAME} -t TABLESPACE [opcoes]      automatico: procura os LOBs do tablespace
  ${SCRIPT_NAME} -T OWNER.TABELA[.COLUNA]    LOBs de uma tabela (ou so de uma coluna)
  ${SCRIPT_NAME} -L [-p PDB]                 lista os tablespaces que tem LOBs e sai

Opcoes:
  -p PDB          PDB onde esta o tablespace (vazio = contentor atual / nao-CDB)
  -t TABLESPACE   Nome do tablespace, ou TODOS (exceto SYSTEM, SYSAUX, UNDO, TEMP)
  -T OBJ          OWNER.TABELA ou OWNER.TABELA.COLUNA (pode juntar com -t)
  -o OWNER        Owner (alternativa a OWNER. no -T)
  -c COLUNA       Coluna LOB (alternativa a .COLUNA no -T)
  -m MODO         ANALISE (omissao, so mostra) | EXECUTAR (aplica)
  -O S|N          Operacoes ONLINE (omissao S; requer Enterprise Edition)
  -g MB           Ganho minimo por LOB para compactar (omissao ${MIN_GANHO})
  -k METODO       AUTO (omissao) | SHRINK | MOVE
  -E S|N          Atualizar estatisticas das tabelas no fim (omissao S)
  -R              Resize dos datafiles dos tablespaces no fim (ate ao HWM + ${RESIZE_MARGEM_MB} MB)
  -P N            Paralelismo da contagem dos dados reais (omissao 0 = sem hint)
  -f              Avanca com o MOVE mesmo que o espaco livre estimado nao chegue
  -y              Nao pede confirmacao em EXECUTAR (obrigatorio sem terminal, ex. cron)
  -s ORACLE_SID   Define o ORACLE_SID (e corre o oraenv se ORACLE_HOME nao estiver definido)
  -l DIR          Diretoria dos logs (omissao ${SCRIPT_DIR}/logs)
  -e FICHEIRO     Ficheiro env adicional (deve ser a 1.a opcao)
  -i              Forca o modo interativo
  -h | -V         Ajuda | versao

Ligacao: variavel ORACLE_CONNECT (omissao "/ as sysdba"), ex. ORACLE_CONNECT="/@WALLET_ALIAS as sysdba"

Exemplos:
  ${SCRIPT_NAME} -p PDB1 -t TS_LOB                         # analise automatica do tablespace
  ${SCRIPT_NAME} -p PDB1 -T OWNER.TABELA.COLUNA            # analise de uma coluna
  ${SCRIPT_NAME} -p PDB1 -t TS_LOB -m EXECUTAR -R          # compacta e faz resize
  ${SCRIPT_NAME} -p PDB1 -t TODOS -g 500                   # procura em todos os tablespaces

Codigos de saida: 0 = OK / nada a fazer | 1 = houve comandos com erro | 2 = parametros, ligacao ou validacao
EOF
}

# ---------- parametros ----------
while getopts ":p:t:T:o:c:m:O:g:k:E:RP:fys:l:e:iLhV" opt; do
    case "$opt" in
        p) PDB="$OPTARG" ;;
        t) TS="$OPTARG" ;;
        T) IFS='.' read -r _a _b _c <<< "$OPTARG"
           if [[ -n "${_b:-}" ]]; then OWNER="$_a"; TABELA="$_b"; COLUNA="${_c:-$COLUNA}"; else TABELA="$_a"; fi ;;
        o) OWNER="$OPTARG" ;;
        c) COLUNA="$OPTARG" ;;
        m) MODO="$OPTARG" ;;
        O) ONLINE="$OPTARG" ;;
        g) MIN_GANHO="$OPTARG" ;;
        k) METODO="$OPTARG" ;;
        E) STATS="$OPTARG" ;;
        R) RESIZE="S" ;;
        P) PARALELO="$OPTARG" ;;
        f) FORCAR="S" ;;
        y) ASSUME_YES="S" ;;
        s) export ORACLE_SID="$OPTARG" ;;
        l) LOG_DIR="$OPTARG" ;;
        e) [[ -r "$OPTARG" ]] || die "ficheiro env nao encontrado: $OPTARG"
           set -a; . "$OPTARG"; set +a ;;
        i) INTERATIVO="S" ;;
        L) LISTAR="S" ;;
        h) usage; exit 0 ;;
        V) echo "${SCRIPT_NAME} ${VERSION}"; exit 0 ;;
        :) die "a opcao -$OPTARG precisa de um valor (ver -h)" ;;
        *) die "opcao invalida: -$OPTARG (ver -h)" ;;
    esac
done
shift $((OPTIND - 1))
[[ $# -eq 0 ]] || die "argumentos a mais: $* (ver -h)"

# ---------- ambiente Oracle ----------
if [[ -n "${ORACLE_SID:-}" && -z "${ORACLE_HOME:-}" ]] && command -v oraenv >/dev/null 2>&1; then
    ORAENV_ASK=NO; export ORAENV_ASK
    # shellcheck disable=SC1091
    . oraenv >/dev/null 2>&1 || true
fi
SQLPLUS="${SQLPLUS:-${ORACLE_HOME:+${ORACLE_HOME}/bin/}sqlplus}"
command -v "$SQLPLUS" >/dev/null 2>&1 || die "sqlplus nao encontrado (defina ORACLE_HOME / PATH ou use -s ORACLE_SID)"

# ---------- SQL*Plus ----------
# run_sql <EXIT|CONTINUE> <1 = muda para a PDB | 0 = contentor atual>  ; SQL no stdin
run_sql() {
    local onerr="$1" usepdb="$2" body
    body="$(cat)"
    {
        echo "WHENEVER OSERROR EXIT FAILURE"
        echo "WHENEVER SQLERROR EXIT SQL.SQLCODE"
        printf 'CONNECT %s\n' "$ORACLE_CONNECT"
        echo "SET PAGESIZE 0 HEADING OFF FEEDBACK OFF VERIFY OFF ECHO OFF TRIMOUT ON TRIMSPOOL ON LINESIZE 32767 TAB OFF DEFINE OFF"
        if [[ "$usepdb" == 1 && -n "$PDB" ]]; then printf 'ALTER SESSION SET CONTAINER = %s;\n' "$(qid "$PDB")"; fi
        echo "SET SERVEROUTPUT ON SIZE UNLIMITED"
        printf "EXEC DBMS_APPLICATION_INFO.SET_MODULE('COMPACT_LOB', %s)\n" "$(lit "${ACTION:0:60}")"
        [[ "$onerr" == CONTINUE ]] && echo "WHENEVER SQLERROR CONTINUE"
        printf '%s\n' "$body"
        echo "EXIT"
    } | "$SQLPLUS" -s -L /nolog
}

# query [usepdb] ; SQL no stdin ; devolve as linhas ; em erro mostra-o e devolve 1
query() {
    local out rc
    out="$(run_sql EXIT "${1:-1}" 2>&1)"; rc=$?
    if (( rc != 0 )) || grep -qE '^(ORA|SP2)-[0-9]+' <<< "$out"; then
        grep -E '^(ORA|SP2|ERROR)|^[[:space:]]*\*' <<< "$out" | sed 's/^/    /' >&2
        return 1
    fi
    printf '%s\n' "$out"
}

# exec_sql "comando" ; mostra o comando e o resultado ; devolve 0 ou 1 ; output em LAST_OUT
LAST_OUT=""
exec_sql() {
    local stmt="$1" rc
    log "  SQL> ${stmt}"
    printf '%s\n' "$stmt" >> "$SQL_FILE"
    LAST_OUT="$(printf 'SET FEEDBACK ON TIMING ON\n%s\n' "$stmt" | run_sql CONTINUE 1 2>&1)"; rc=$?
    sed -e '/^[[:space:]]*$/d' -e 's/^/          /' <<< "$LAST_OUT"
    if (( rc != 0 )) || grep -qE '^(ORA|SP2)-[0-9]+' <<< "$LAST_OUT"; then return 1; fi
    return 0
}

ask() {   # ask VAR "pergunta" "omissao"
    local __ans
    read -r -p "$2 [${3}]: " __ans
    printf -v "$1" '%s' "${__ans:-$3}"
}

listar_pdbs() {
    local out
    out="$(query 0 <<'SQL'
SELECT 'PDB|' || name || '|' || open_mode FROM v$pdbs WHERE name <> 'PDB$SEED' ORDER BY name;
SQL
)" || return 1
    if grep -q '^PDB|' <<< "$out"; then
        printf '  %-30s %s\n' "PDB" "OPEN_MODE"
        grep '^PDB|' <<< "$out" | while IFS='|' read -r _ n m; do printf '  %-30s %s\n' "$n" "$m"; done
    else
        echo "  (base de dados nao-CDB ou sessao ja numa PDB)"
    fi
}

listar_ts_lob() {
    local out
    out="$(query 1 <<'SQL'
SELECT 'TSL|' || s.tablespace_name || '|' || COUNT(*) || '|' || SUM(s.bytes)
FROM   dba_segments s
JOIN   dba_users u ON u.username = s.owner AND u.oracle_maintained = 'N'
WHERE  s.segment_type IN ('LOBSEGMENT', 'LOB PARTITION')
GROUP  BY s.tablespace_name
ORDER  BY SUM(s.bytes) DESC;
SQL
)" || return 1
    if grep -q '^TSL|' <<< "$out"; then
        printf '  %-30s %10s %14s\n' "TABLESPACE" "LOBS" "TAMANHO_MB"
        grep '^TSL|' <<< "$out" | while IFS='|' read -r _ t n b; do printf '  %-30s %10s %14s\n' "$t" "$n" "$(mb "$b")"; done
    else
        echo "  Nenhum segmento LOB de utilizador encontrado."
    fi
}

# ---------- modo lista ----------
PDB="$(upper "$PDB")"
if [[ -n "$PDB" ]] && ! valid_ident "$PDB"; then die "nome de PDB invalido: $PDB"; fi
if [[ "$LISTAR" == S ]]; then
    ACTION="lista"
    echo "Tablespaces com segmentos LOB (contentor: ${PDB:-atual}):"
    listar_ts_lob || die "falha na consulta"
    exit 0
fi

# ---------- modo interativo ----------
if [[ "$INTERATIVO" == S || ( -z "$TS" && -z "$TABELA" ) ]]; then
    [[ -t 0 ]] || die "indique o tablespace (-t) ou a tabela (-T); sem terminal nao ha modo interativo"
    ACTION="interativo"
    echo
    echo "=== ${SCRIPT_NAME} ${VERSION} - compactacao de segmentos LOB ==="
    echo
    echo "PDBs disponiveis:"
    listar_pdbs || die "nao foi possivel ligar a base de dados (ORACLE_SID=${ORACLE_SID:-?})"
    ask PDB "PDB (Enter = contentor atual)" "${PDB}"
    PDB="$(upper "$PDB")"
    if [[ -n "$PDB" ]] && ! valid_ident "$PDB"; then die "nome de PDB invalido: $PDB"; fi
    echo
    echo "Tablespaces com segmentos LOB:"
    listar_ts_lob || die "falha na consulta (PDB ${PDB:-atual})"
    ask TS "Tablespace (nome ou TODOS)" "${TS:-TODOS}"
    _obj=""
    ask _obj "Tabela especifica OWNER.TABELA[.COLUNA] (Enter = automatico)" ""
    if [[ -n "$_obj" ]]; then
        IFS='.' read -r _a _b _c <<< "$_obj"
        OWNER="$_a"; TABELA="${_b:-}"; COLUNA="${_c:-}"
    fi
    ask MODO      "Modo ANALISE|EXECUTAR" "$MODO"
    ask ONLINE    "Operacoes ONLINE S|N (EE)" "$ONLINE"
    ask MIN_GANHO "Ganho minimo por LOB (MB)" "$MIN_GANHO"
    ask METODO    "Metodo AUTO|SHRINK|MOVE" "$METODO"
    ask RESIZE    "Resize dos datafiles no fim S|N" "$RESIZE"
fi

# ---------- validacao ----------
TS="$(upper "$TS")"; OWNER="$(upper "$OWNER")"; TABELA="$(upper "$TABELA")"; COLUNA="$(upper "$COLUNA")"
MODO="$(upper "$MODO")"; ONLINE="$(upper "$ONLINE")"; METODO="$(upper "$METODO")"
STATS="$(upper "$STATS")"; RESIZE="$(upper "$RESIZE")"
[[ "$TS" == "ALL" || "$TS" == "*" ]] && TS="TODOS"

[[ "$MODO" =~ ^(ANALISE|EXECUTAR)$ ]]    || die "modo invalido: $MODO (ANALISE|EXECUTAR)"
[[ "$ONLINE" =~ ^(S|N)$ ]]               || die "-O deve ser S ou N"
[[ "$STATS" =~ ^(S|N)$ ]]                || die "-E deve ser S ou N"
[[ "$RESIZE" =~ ^(S|N)$ ]]               || die "resize deve ser S ou N"
[[ "$METODO" =~ ^(AUTO|SHRINK|MOVE)$ ]]  || die "metodo invalido: $METODO (AUTO|SHRINK|MOVE)"
[[ "$MIN_GANHO" =~ ^[0-9]+$ ]]           || die "ganho minimo invalido: $MIN_GANHO"
[[ "$PARALELO" =~ ^[0-9]+$ ]]            || die "paralelismo invalido: $PARALELO"
[[ -z "$TS" && -z "$TABELA" ]]           && die "indique o tablespace (-t) ou a tabela (-T)"
[[ -n "$TABELA" && -z "$OWNER" ]]        && die "indique o owner da tabela (-T OWNER.TABELA ou -o OWNER)"
[[ -n "$COLUNA" && -z "$TABELA" ]]       && die "a coluna (-c) precisa da tabela (-T)"
[[ -n "$OWNER" && -z "$TABELA" && -z "$TS" ]] && die "com -o indique tambem a tabela (-T) ou o tablespace (-t)"
for _v in TS OWNER TABELA COLUNA; do
    _x="${!_v}"
    [[ -z "$_x" || "$_x" == TODOS ]] && continue
    valid_ident "$_x" || die "nome invalido em ${_v}: ${_x}"
done
[[ "$TS" =~ ^(SYSTEM|SYSAUX)$ ]] && die "o tablespace $TS nao e suportado"
MIN_GANHO_B=$(( MIN_GANHO * 1048576 ))
if [[ "$MODO" == EXECUTAR && "$ASSUME_YES" != S && ! -t 0 ]]; then die "EXECUTAR sem terminal requer -y"; fi

# ---------- log (um por execucao) ----------
mkdir -p -- "$LOG_DIR" 2>/dev/null || die "nao foi possivel criar a diretoria de logs: $LOG_DIR"
_alvo="${TS:-}"; [[ -n "$TABELA" ]] && _alvo="${_alvo:+${_alvo}_}${OWNER}.${TABELA}${COLUNA:+.${COLUNA}}"
_nome="compact_lob_${PDB:-CDB}_${_alvo}_${MODO}_$(date '+%Y%m%d_%H%M%S')"
_nome="${_nome//[^A-Za-z0-9_.-]/_}"
LOG="${LOG_DIR}/${_nome}.log"
SQL_FILE="${LOG_DIR}/${_nome}.sql"
exec > >(tee -a "$LOG") 2>&1
{ echo "-- ${SCRIPT_NAME} ${VERSION} - $(ts_now) - modo ${MODO}"; echo "-- PDB: ${PDB:-atual} | alvo: ${_alvo}"; } > "$SQL_FILE"

# bloqueio: um so pedido de cada vez para o mesmo alvo
if command -v flock >/dev/null 2>&1; then
    _lock="${LOG_DIR}/.compact_lob_${PDB:-CDB}_${TS:-${OWNER}.${TABELA}}.lock"
    exec 9>"${_lock//[^A-Za-z0-9_.\/-]/_}"
    flock -n 9 || die "ja existe uma execucao a correr para este alvo"
fi

trap 'echo; log "INTERROMPIDO pelo utilizador (o comando em curso na BD pode continuar ate terminar)"; exit 130' INT TERM

titulo "${SCRIPT_NAME} ${VERSION} - compactacao de segmentos LOB"
printf '  %-22s %s\n' "Log" "$LOG" "Comandos SQL" "$SQL_FILE" "Modo" "$MODO" \
    "PDB" "${PDB:-(contentor atual)}" "Tablespace" "${TS:-(qualquer)}" \
    "Tabela/coluna" "$([[ -n $TABELA ]] && echo "${OWNER}.${TABELA}${COLUNA:+.${COLUNA}}" || echo '(automatico)')" \
    "Metodo" "$METODO" "ONLINE" "$ONLINE" "Ganho minimo" "${MIN_GANHO} MB" \
    "Estatisticas" "$STATS" "Resize datafiles" "$RESIZE" "Paralelismo contagem" "$PARALELO"

# ---------- 1. ambiente ----------
titulo "1. Ambiente"
ACTION="1 ambiente"
if [[ -n "$PDB" ]]; then
    _pdbs="$(query 0 <<'SQL'
SELECT 'PDB|' || name || '|' || open_mode FROM v$pdbs WHERE name <> 'PDB$SEED';
SQL
)" || die "nao foi possivel ligar a base de dados"
    _pl="$(grep "^PDB|${PDB}|" <<< "$_pdbs" || true)"
    [[ -n "$_pl" ]] || die "a PDB ${PDB} nao existe ou nao e visivel nesta ligacao"
    _om="${_pl##*|}"
    [[ "$_om" == "READ WRITE" || "$MODO" == ANALISE ]] || die "a PDB ${PDB} esta ${_om}; EXECUTAR requer READ WRITE"
    [[ "$_om" == MOUNTED ]] && die "a PDB ${PDB} nao esta aberta (MOUNTED)"
fi

_env="$(query 1 <<'SQL'
SELECT 'ENV|' || i.version || '|' ||
       (SELECT CASE WHEN MAX(banner) LIKE '%Enterprise%' THEN 'EE' ELSE 'SE' END FROM v$version WHERE banner LIKE 'Oracle%') || '|' ||
       SYS_CONTEXT('USERENV', 'CON_NAME') || '|' ||
       (SELECT value FROM nls_database_parameters WHERE parameter = 'NLS_CHARACTERSET') || '|' ||
       i.instance_name || '|' || i.host_name || '|' || USER
FROM   v$instance i;
SQL
)" || die "nao foi possivel ligar a base de dados / mudar para a PDB ${PDB:-atual}"
IFS='|' read -r _ DB_VER DB_ED DB_CON DB_CS DB_INST DB_HOST DB_USER <<< "$(grep '^ENV|' <<< "$_env")"
DB_MAJOR="${DB_VER%%.*}"; _r="${DB_VER#*.}"; DB_MINOR="${_r%%.*}"
printf '  %-22s %s\n' "Instancia" "${DB_INST} @ ${DB_HOST}" "Contentor" "$DB_CON" "Utilizador" "$DB_USER" \
    "Versao" "$DB_VER ($DB_ED)" "Charset" "$DB_CS"
if (( DB_MAJOR < 12 || (DB_MAJOR == 12 && DB_MINOR < 2) )); then die "requer Oracle 12.2 ou superior (atual: ${DB_VER})"; fi
ONLINE_EF="$ONLINE"
if [[ "$ONLINE" == S && "$DB_ED" != EE ]]; then
    ONLINE_EF="N"
    log "AVISO: edicao sem Enterprise Edition - as operacoes serao feitas SEM ONLINE (a tabela fica bloqueada para DML durante o MOVE)"
fi
# CLOB em charset multibyte e NCLOB guardam 2 bytes por caracter
case "$DB_CS" in AL32UTF8|UTF8|UTFE|AL16UTF16) CLOB_FATOR=2 ;; *) CLOB_FATOR=1 ;; esac

# ---------- 2. tablespace ----------
if [[ -n "$TS" && "$TS" != TODOS ]]; then
    titulo "2. Tablespace ${TS}"
    ACTION="2 tablespace"
    _t="$(query 1 <<SQL
SELECT 'TS|' || tablespace_name || '|' || contents || '|' || status || '|' || segment_space_management || '|' || bigfile || '|' || block_size
FROM   dba_tablespaces WHERE tablespace_name = $(lit "$TS");
SQL
)" || die "falha na consulta do tablespace"
    IFS='|' read -r _ _n TS_CONT TS_STAT TS_SSM TS_BIG TS_BS <<< "$(grep '^TS|' <<< "$_t")"
    [[ -n "${_n:-}" ]] || die "o tablespace ${TS} nao existe no contentor ${DB_CON}"
    printf '  %-22s %s\n' "Conteudo" "$TS_CONT" "Estado" "$TS_STAT" "ASSM" "$TS_SSM" "Bigfile" "$TS_BIG" "Block size" "$TS_BS"
    [[ "$TS_CONT" == PERMANENT ]] || die "o tablespace ${TS} nao e permanente"
    [[ "$TS_STAT" == ONLINE || "$MODO" == ANALISE ]] || die "o tablespace ${TS} esta ${TS_STAT}"
fi

# ---------- 3. descoberta dos LOBs ----------
titulo "3. Procura de segmentos LOB"
ACTION="3 descoberta"
FILTRO=""
if [[ "$TS" == TODOS ]]; then
    FILTRO+=" AND ts.contents = 'PERMANENT' AND ts.tablespace_name NOT IN ('SYSTEM', 'SYSAUX')"
elif [[ -n "$TS" ]]; then
    FILTRO+=" AND s.tablespace_name = $(lit "$TS")"
fi
[[ -n "$OWNER"  ]] && FILTRO+=" AND l.owner = $(lit "$OWNER")"
[[ -n "$TABELA" ]] && FILTRO+=" AND l.table_name = $(lit "$TABELA")"
[[ -n "$COLUNA" ]] && FILTRO+=" AND l.column_name = $(lit "$COLUNA")"

_lobs="$(query 1 <<SQL
WITH l AS (
  SELECT owner, table_name, column_name, segment_name,
         CAST(NULL AS VARCHAR2(128)) partition_name, CAST(NULL AS VARCHAR2(128)) lob_partition_name,
         securefile, 'LOBSEGMENT' seg_type
  FROM   dba_lobs
  WHERE  partitioned = 'NO'
  UNION ALL
  SELECT table_owner, table_name, column_name, lob_name, partition_name, lob_partition_name,
         securefile, 'LOB PARTITION'
  FROM   dba_lob_partitions
  WHERE  composite = 'NO')
SELECT 'LOB|' || l.owner || '|' || l.table_name || '|' || l.column_name || '|' || l.segment_name || '|' ||
       l.partition_name || '|' || c.data_type || '|' || l.securefile || '|' || s.bytes || '|' ||
       s.tablespace_name || '|' || ts.segment_space_management || '|' || tb.row_movement || '|' || l.lob_partition_name
FROM   l
JOIN   dba_users u        ON u.username = l.owner AND u.oracle_maintained = 'N'
JOIN   dba_tab_columns c  ON c.owner = l.owner AND c.table_name = l.table_name AND c.column_name = l.column_name
JOIN   dba_tables tb      ON tb.owner = l.owner AND tb.table_name = l.table_name AND tb.dropped = 'NO' AND tb.temporary = 'N'
JOIN   dba_segments s     ON s.owner = l.owner AND s.segment_name = l.segment_name AND s.segment_type = l.seg_type
                         AND (l.lob_partition_name IS NULL OR s.partition_name = l.lob_partition_name)
JOIN   dba_tablespaces ts ON ts.tablespace_name = s.tablespace_name
WHERE  c.data_type IN ('BLOB', 'CLOB', 'NCLOB')${FILTRO}
ORDER  BY s.bytes DESC;
SQL
)" || die "falha na procura dos segmentos LOB"

L_OWNER=(); L_TAB=(); L_COL=(); L_SEG=(); L_PART=(); L_TYPE=(); L_SF=(); L_BYTES=(); L_TS=(); L_SSM=(); L_RM=(); L_LPART=()
while IFS='|' read -r _ o t c s p ty sf b tsn ssm rm lp; do
    L_OWNER+=("$o"); L_TAB+=("$t"); L_COL+=("$c"); L_SEG+=("$s"); L_PART+=("$p"); L_TYPE+=("$ty")
    L_SF+=("$sf"); L_BYTES+=("$b"); L_TS+=("$tsn"); L_SSM+=("$ssm"); L_RM+=("$rm"); L_LPART+=("$lp")
done < <(grep '^LOB|' <<< "$_lobs")
N=${#L_OWNER[@]}

if (( N == 0 )); then
    log "Nenhum segmento LOB (BLOB/CLOB/NCLOB) de utilizador encontrado para o alvo indicado."
    log "Nada a fazer. Log: $LOG"
    exit 0
fi

_total=0; _acima=0
for ((i = 0; i < N; i++)); do
    _total=$(( _total + L_BYTES[i] ))
    (( L_BYTES[i] >= MIN_GANHO_B )) && _acima=$(( _acima + 1 ))
done
log "Encontrados ${N} segmento(s) LOB, $(mb "$_total") MB no total; ${_acima} com tamanho >= ${MIN_GANHO} MB (os restantes nao podem dar o ganho minimo e nao sao contados)."
echo
printf '  %-4s %-50s %-30s %-6s %-4s %-14s %12s\n' "N" "OWNER.TABELA.COLUNA [PARTICAO]" "SEGMENTO" "TIPO" "ARM" "TABLESPACE" "SEG_MB"
for ((i = 0; i < N; i++)); do
    _obj="${L_OWNER[i]}.${L_TAB[i]}.${L_COL[i]}${L_PART[i]:+ [${L_PART[i]}]}"
    printf '  %-4s %-50s %-30s %-6s %-4s %-14s %12s\n' "$((i + 1))" "$_obj" "${L_SEG[i]}${L_LPART[i]:+/${L_LPART[i]}}" \
        "${L_TYPE[i]}" "$([[ ${L_SF[i]} == YES ]] && echo SF || echo BF)" "${L_TS[i]}" "$(mb "${L_BYTES[i]}")"
done

# ---------- funcoes de decisao / comandos ----------
tab_ref()  { printf '%s.%s' "$(qid "${L_OWNER[$1]}")" "$(qid "${L_TAB[$1]}")"; }
shrink_ok() {   # SHRINK SPACE suportado para o LOB i?
    local i="$1"
    if [[ "${L_SF[i]}" == YES ]]; then (( DB_MAJOR >= 21 )); else [[ "${L_SSM[i]}" == AUTO ]]; fi
}
cmd_shrink() {
    local i="$1"
    if [[ -n "${L_PART[i]}" ]]; then
        printf 'ALTER TABLE %s MODIFY PARTITION %s LOB (%s) (SHRINK SPACE);' "$(tab_ref "$i")" "$(qid "${L_PART[i]}")" "$(qid "${L_COL[i]}")"
    else
        printf 'ALTER TABLE %s MODIFY LOB (%s) (SHRINK SPACE);' "$(tab_ref "$i")" "$(qid "${L_COL[i]}")"
    fi
}
cmd_move() {
    local i="$1" arm
    arm="$([[ ${L_SF[i]} == YES ]] && echo SECUREFILE || echo BASICFILE)"
    if [[ -n "${L_PART[i]}" ]]; then
        printf 'ALTER TABLE %s MOVE PARTITION %s LOB (%s) STORE AS %s (TABLESPACE %s) UPDATE INDEXES%s;' \
            "$(tab_ref "$i")" "$(qid "${L_PART[i]}")" "$(qid "${L_COL[i]}")" "$arm" "$(qid "${L_TS[i]}")" \
            "$([[ $ONLINE_EF == S ]] && echo ' ONLINE')"
    elif [[ "$ONLINE_EF" == S ]]; then
        printf 'ALTER TABLE %s MOVE ONLINE LOB (%s) STORE AS %s (TABLESPACE %s);' \
            "$(tab_ref "$i")" "$(qid "${L_COL[i]}")" "$arm" "$(qid "${L_TS[i]}")"
    else
        printf 'ALTER TABLE %s MOVE LOB (%s) STORE AS %s (TABLESPACE %s) UPDATE INDEXES;' \
            "$(tab_ref "$i")" "$(qid "${L_COL[i]}")" "$arm" "$(qid "${L_TS[i]}")"
    fi
}
free_ts() {     # espaco livre (incluindo autoextend ate MAXBYTES) do tablespace, em bytes
    local out
    out="$(query 1 <<SQL
SELECT 'FREE|' || (NVL((SELECT SUM(bytes) FROM dba_free_space WHERE tablespace_name = $(lit "$1")), 0)
                 + NVL((SELECT SUM(GREATEST(maxbytes - bytes, 0)) FROM dba_data_files
                         WHERE tablespace_name = $(lit "$1") AND autoextensible = 'YES'), 0)) FROM dual;
SQL
)" || { echo 0; return; }
    grep '^FREE|' <<< "$out" | cut -d'|' -f2
}
tab_seg() {     # "bytes|tablespace" do segmento da tabela (ou particao)
    local i="$1" out pf=""
    [[ -n "${L_PART[i]}" ]] && pf=" AND partition_name = $(lit "${L_PART[i]}")"
    out="$(query 1 <<SQL
SELECT 'TAB|' || NVL(SUM(bytes), 0) || '|' || MAX(tablespace_name) FROM dba_segments
WHERE  owner = $(lit "${L_OWNER[i]}") AND segment_name = $(lit "${L_TAB[i]}")
AND    segment_type IN ('TABLE', 'TABLE PARTITION', 'TABLE SUBPARTITION')${pf};
SQL
)" || { echo "0|"; return; }
    grep '^TAB|' <<< "$out" | cut -d'|' -f2-
}
espaco_move() { # devolve "OK|necessario|livre" ou "INSUF|necessario|livre" para o MOVE do LOB i
    local i="$1" need_lob need_tab tb tts free_l free_t
    need_lob=$(( L_DATA[i] + L_DATA[i] / 10 + 10485760 ))
    IFS='|' read -r tb tts <<< "$(tab_seg "$i")"
    need_tab=${tb:-0}
    free_l="$(free_ts "${L_TS[i]}")"; free_l=${free_l:-0}
    if [[ -z "$tts" || "$tts" == "${L_TS[i]}" ]]; then
        if (( free_l >= need_lob + need_tab )); then echo "OK|$((need_lob + need_tab))|$free_l"; else echo "INSUF|$((need_lob + need_tab))|$free_l"; fi
    else
        free_t="$(free_ts "$tts")"; free_t=${free_t:-0}
        if (( free_l >= need_lob && free_t >= need_tab )); then echo "OK|$need_lob|$free_l"
        else echo "INSUF|${need_lob}+${need_tab}(${tts})|${free_l}+${free_t}"; fi
    fi
}
seg_bytes() {
    local i="$1" out pf=""
    [[ -n "${L_LPART[i]}" ]] && pf=" AND partition_name = $(lit "${L_LPART[i]}")"
    out="$(query 1 <<SQL
SELECT 'SEG|' || NVL(SUM(bytes), 0) FROM dba_segments
WHERE  owner = $(lit "${L_OWNER[i]}") AND segment_name = $(lit "${L_SEG[i]}")${pf};
SQL
)" || { echo ""; return; }
    grep '^SEG|' <<< "$out" | cut -d'|' -f2
}

# ---------- 4. analise (dados reais) ----------
titulo "4. Analise: tamanho do segmento vs dados reais"
log "A contagem faz um full scan de cada tabela (progresso em V\$SESSION.ACTION, MODULE = 'COMPACT_LOB')."
L_ROWS=(); L_NN=(); L_DATA=(); L_LIB=(); L_EST=(); L_MET=(); L_CMD=(); L_ESP=(); L_RES=(); L_DEPOIS=()
CAND=()
EST_TOTAL=0
for ((i = 0; i < N; i++)); do
    L_ROWS[i]=""; L_NN[i]=""; L_DATA[i]=0; L_LIB[i]=0; L_MET[i]="-"; L_CMD[i]=""; L_ESP[i]="-"; L_RES[i]="-"; L_DEPOIS[i]=""
    _obj="${L_OWNER[i]}.${L_TAB[i]}.${L_COL[i]}${L_PART[i]:+ [${L_PART[i]}]}"
    if (( L_BYTES[i] < MIN_GANHO_B )); then
        L_EST[i]="segmento < ganho minimo (nao contado)"
        continue
    fi
    ACTION="4 LOB $((i + 1))/${N} ${L_TAB[i]}"
    log "[$((i + 1))/${N}] a contar ${_obj} ..."
    _hint=""; (( PARALELO > 0 )) && _hint="/*+ PARALLEL(t ${PARALELO}) */ "
    _from="$(tab_ref "$i")"; [[ -n "${L_PART[i]}" ]] && _from+=" PARTITION ($(qid "${L_PART[i]}"))"
    _c="$(qid "${L_COL[i]}")"
    _t0=$SECONDS
    _cnt="$(query 1 <<SQL
SELECT ${_hint}'CNT|' || COUNT(*) || '|' || COUNT(CASE WHEN t.${_c} IS NOT NULL THEN 1 END) || '|' || NVL(SUM(DBMS_LOB.GETLENGTH(t.${_c})), 0)
FROM   ${_from} t;
SQL
)" || { L_EST[i]="ERRO na contagem"; log "      erro na contagem - LOB ignorado"; continue; }
    IFS='|' read -r _ L_ROWS[i] L_NN[i] _len <<< "$(grep '^CNT|' <<< "$_cnt")"
    _f=1
    [[ "${L_TYPE[i]}" == NCLOB ]] && _f=2
    [[ "${L_TYPE[i]}" == CLOB ]] && _f=$CLOB_FATOR
    L_DATA[i]=$(( ${_len:-0} * _f ))
    _lib=$(( L_BYTES[i] - L_DATA[i] )); (( _lib < 0 )) && _lib=0
    L_LIB[i]=$_lib
    log "      linhas=${L_ROWS[i]} nao_nulas=${L_NN[i]} dados=$(mb "${L_DATA[i]}") MB segmento=$(mb "${L_BYTES[i]}") MB libertavel=$(mb "$_lib") MB ($((SECONDS - _t0)) s)"

    if (( _lib < MIN_GANHO_B )); then
        L_EST[i]="ganho abaixo do minimo"
        continue
    fi
    # metodo
    case "$METODO" in
        MOVE)   L_MET[i]="MOVE" ;;
        SHRINK) if shrink_ok "$i"; then L_MET[i]="SHRINK"; else L_MET[i]="N/S"; fi ;;
        AUTO)   if shrink_ok "$i"; then L_MET[i]="SHRINK"; else L_MET[i]="MOVE"; fi ;;
    esac
    if [[ "${L_MET[i]}" == "N/S" ]]; then
        L_EST[i]="SHRINK nao suportado (SecureFile<21c ou sem ASSM): usar -k AUTO|MOVE"
        continue
    fi
    if [[ "${L_MET[i]}" == SHRINK ]]; then
        L_CMD[i]="$(cmd_shrink "$i")"; L_ESP[i]="n/a"
    else
        L_CMD[i]="$(cmd_move "$i")"
        IFS='|' read -r _e _need _free <<< "$(espaco_move "$i")"
        L_ESP[i]="$_e"
        [[ "$_e" == INSUF ]] && log "      AVISO: espaco livre insuficiente para o MOVE (necessario ${_need} bytes, livre ${_free} bytes)"
    fi
    if [[ "${L_NN[i]}" == 0 ]]; then L_EST[i]="COLUNA VAZIA (tudo NULL) - a compactar"; else L_EST[i]="a compactar"; fi
    CAND+=("$i")
    EST_TOTAL=$(( EST_TOTAL + _lib ))
done

echo
printf '  %-4s %-45s %-5s %-3s %11s %12s %12s %11s %11s %-7s %-6s %s\n' \
    "N" "OWNER.TABELA.COLUNA [PARTICAO]" "TIPO" "ARM" "SEG_MB" "LINHAS" "NAO_NULL" "DADOS_MB" "LIBERT_MB" "METODO" "ESPACO" "ESTADO"
for ((i = 0; i < N; i++)); do
    _obj="${L_OWNER[i]}.${L_TAB[i]}.${L_COL[i]}${L_PART[i]:+ [${L_PART[i]}]}"
    printf '  %-4s %-45s %-5s %-3s %11s %12s %12s %11s %11s %-7s %-6s %s\n' "$((i + 1))" "$_obj" "${L_TYPE[i]}" \
        "$([[ ${L_SF[i]} == YES ]] && echo SF || echo BF)" "$(mb "${L_BYTES[i]}")" "${L_ROWS[i]:--}" "${L_NN[i]:--}" \
        "$([[ -n ${L_ROWS[i]} ]] && mb "${L_DATA[i]}" || echo -)" "$([[ -n ${L_ROWS[i]} ]] && mb "${L_LIB[i]}" || echo -)" \
        "${L_MET[i]}" "${L_ESP[i]}" "${L_EST[i]}"
done
echo
log "LOBs a compactar: ${#CAND[@]} | espaco libertavel estimado: $(mb "$EST_TOTAL") MB"

if (( ${#CAND[@]} > 0 )); then
    echo
    log "Comandos:"
    {
        echo
        echo "-- ===== Compactacao dos LOBs (estimativa: $(mb "$EST_TOTAL") MB) ====="
        [[ -n "$PDB" ]] && echo "ALTER SESSION SET CONTAINER = $(qid "$PDB");"
    } >> "$SQL_FILE"
    for i in "${CAND[@]}"; do
        if [[ "${L_MET[i]}" == SHRINK && "${L_RM[i]}" != ENABLED ]]; then
            _c1="ALTER TABLE $(tab_ref "$i") ENABLE ROW MOVEMENT;"
            _c2="ALTER TABLE $(tab_ref "$i") DISABLE ROW MOVEMENT;"
            printf '    %s\n    %s\n    %s\n' "$_c1" "${L_CMD[i]}" "$_c2"
            [[ "$MODO" == ANALISE ]] && printf '%s\n%s\n%s\n' "$_c1" "${L_CMD[i]}" "$_c2" >> "$SQL_FILE"
        else
            printf '    %s\n' "${L_CMD[i]}"
            [[ "$MODO" == ANALISE ]] && printf '%s\n' "${L_CMD[i]}" >> "$SQL_FILE"
        fi
    done
fi

# ---------- resize dos datafiles ----------
resize_ts() {   # $1 = tablespace ; $2 = 1 executa
    local tsn="$1" exe="$2" out fid fname fbytes hwm bs alvo ganho
    ACTION="6 resize ${tsn}"
    log "Datafiles do tablespace ${tsn} (HWM via DBA_EXTENTS, pode demorar):"
    out="$(query 1 <<SQL
SELECT 'DF|' || f.file_id || '|' || f.file_name || '|' || f.bytes || '|' || NVL(h.hwm, 0) || '|' || t.block_size
FROM   dba_data_files f
JOIN   dba_tablespaces t ON t.tablespace_name = f.tablespace_name
LEFT   JOIN (SELECT file_id, MAX(block_id + blocks - 1) hwm FROM dba_extents
             WHERE tablespace_name = $(lit "$tsn") GROUP BY file_id) h ON h.file_id = f.file_id
WHERE  f.tablespace_name = $(lit "$tsn")
ORDER  BY f.file_id;
SQL
)" || { log "  erro na consulta dos datafiles"; ERROS=$((ERROS + 1)); return; }
    printf '    %-6s %-60s %12s %12s %12s\n' "FILE" "FICHEIRO" "ATUAL_MB" "MIN_MB" "GANHO_MB"
    while IFS='|' read -r _ fid fname fbytes hwm bs; do
        alvo=$(( ( (hwm + 1) * bs + 1048575 ) / 1048576 + RESIZE_MARGEM_MB ))
        ganho=$(( fbytes / 1048576 - alvo ))
        printf '    %-6s %-60s %12s %12s %12s\n' "$fid" "$fname" "$(mb "$fbytes")" "$alvo" "$(( ganho > 0 ? ganho : 0 ))"
        if (( ganho >= RESIZE_MARGEM_MB )); then
            _cmd="ALTER DATABASE DATAFILE ${fid} RESIZE ${alvo}M;"
            if [[ "$exe" == 1 ]]; then
                if exec_sql "$_cmd"; then RESIZE_OK=$((RESIZE_OK + ganho))
                else
                    ERROS=$((ERROS + 1))
                    grep -q 'ORA-03297' <<< "$LAST_OUT" && log "      ORA-03297: ha extents acima do valor pedido. Use o shrink_tablespace para reorganizar o fim do datafile."
                fi
            else
                printf '      %s\n' "$_cmd"; printf '%s\n' "$_cmd" >> "$SQL_FILE"
            fi
        fi
    done < <(grep '^DF|' <<< "$out")
}

ERROS=0; RESIZE_OK=0
declare -A TS_RES=()
for i in ${CAND[@]+"${CAND[@]}"}; do TS_RES["${L_TS[i]}"]=1; done

if [[ "$MODO" == ANALISE ]]; then
    if [[ "$RESIZE" == S && ${#TS_RES[@]} -gt 0 ]]; then
        titulo "5. Resize dos datafiles (estimativa com o HWM ATUAL, antes da compactacao)"
        echo "-- ===== Resize (HWM atual; volte a calcular depois da compactacao) =====" >> "$SQL_FILE"
        for _t in "${!TS_RES[@]}"; do resize_ts "$_t" 0; done
    fi
    titulo "Fim do modo ANALISE - nada foi alterado"
    log "Para aplicar: ${SCRIPT_NAME} ... -m EXECUTAR   (comandos em ${SQL_FILE})"
    log "Log: ${LOG}"
    exit 0
fi

# ---------- 5. execucao ----------
if (( ${#CAND[@]} == 0 )); then
    titulo "Nada a compactar"
    log "Nenhum LOB com ganho >= ${MIN_GANHO} MB. Log: ${LOG}"
    exit 0
fi

if [[ "$ASSUME_YES" != S ]]; then
    echo
    read -r -p "Confirma a compactacao de ${#CAND[@]} LOB(s) em ${DB_CON} (estimativa $(mb "$EST_TOTAL") MB)? (s/N): " _conf
    [[ "$(upper "${_conf:-N}")" =~ ^(S|SIM|Y|YES)$ ]] || { log "Cancelado pelo utilizador."; exit 0; }
fi

titulo "5. Compactacao"
{ echo; echo "-- ===== Comandos executados ====="; } >> "$SQL_FILE"
declare -A TAB_STATS=()
for i in "${CAND[@]}"; do
    _obj="${L_OWNER[i]}.${L_TAB[i]}.${L_COL[i]}${L_PART[i]:+ [${L_PART[i]}]}"
    ACTION="5 ${L_MET[i]} ${L_TAB[i]}.${L_COL[i]}"
    echo
    log ">>> ${_obj} (${L_MET[i]}, segmento $(mb "${L_BYTES[i]}") MB, libertavel ~$(mb "${L_LIB[i]}") MB)"
    _ok=0
    if [[ "${L_MET[i]}" == SHRINK ]]; then
        _rm_mudou=0
        if [[ "${L_RM[i]}" != ENABLED ]]; then
            exec_sql "ALTER TABLE $(tab_ref "$i") ENABLE ROW MOVEMENT;" && _rm_mudou=1
        fi
        if exec_sql "${L_CMD[i]}"; then
            _ok=1
        elif [[ "$METODO" == AUTO ]] && grep -qE 'ORA-(10631|10635)' <<< "$LAST_OUT"; then
            log "      SHRINK nao suportado neste objeto - alternativa: MOVE LOB"
            L_MET[i]="MOVE"; L_CMD[i]="$(cmd_move "$i")"
            IFS='|' read -r L_ESP[i] _need _free <<< "$(espaco_move "$i")"
        fi
        (( _rm_mudou == 1 )) && exec_sql "ALTER TABLE $(tab_ref "$i") DISABLE ROW MOVEMENT;"
    fi
    if (( _ok == 0 )) && [[ "${L_MET[i]}" == MOVE ]]; then
        if [[ "${L_ESP[i]}" == INSUF && "$FORCAR" != S ]]; then
            log "      IGNORADO: espaco livre insuficiente para o MOVE (use -f para forcar ou aumente o tablespace)"
            L_RES[i]="IGNORADO (espaco)"
            continue
        fi
        exec_sql "${L_CMD[i]}" && _ok=1
    fi

    # indices UNUSABLE da tabela
    ACTION="5 indices ${L_TAB[i]}"
    _idx="$(query 1 <<SQL
SELECT 'IDX|' || i.owner || '|' || i.index_name || '|'
FROM   dba_indexes i
WHERE  i.table_owner = $(lit "${L_OWNER[i]}") AND i.table_name = $(lit "${L_TAB[i]}")
AND    i.status = 'UNUSABLE' AND i.index_type <> 'LOB'
UNION  ALL
SELECT 'IDX|' || p.index_owner || '|' || p.index_name || '|' || p.partition_name
FROM   dba_ind_partitions p
JOIN   dba_indexes i ON i.owner = p.index_owner AND i.index_name = p.index_name
WHERE  i.table_owner = $(lit "${L_OWNER[i]}") AND i.table_name = $(lit "${L_TAB[i]}")
AND    p.status = 'UNUSABLE';
SQL
)" || _idx=""
    while IFS='|' read -r _ io inn ip; do
        _rb="ALTER INDEX $(qid "$io").$(qid "$inn") REBUILD${ip:+ PARTITION $(qid "$ip")}$([[ $ONLINE_EF == S ]] && echo ' ONLINE');"
        exec_sql "$_rb" || ERROS=$((ERROS + 1))
    done < <(grep '^IDX|' <<< "$_idx")

    if (( _ok == 1 )); then
        L_DEPOIS[i]="$(seg_bytes "$i")"
        _real=$(( L_BYTES[i] - ${L_DEPOIS[i]:-${L_BYTES[i]}} ))
        L_RES[i]="OK"
        log "      OK: $(mb "${L_BYTES[i]}") MB -> $(mb "${L_DEPOIS[i]:-0}") MB (libertado $(mb "$_real") MB)"
        TAB_STATS["${L_OWNER[i]}|${L_TAB[i]}"]=1
    else
        L_RES[i]="ERRO"
        ERROS=$((ERROS + 1))
    fi
done

# ---------- estatisticas ----------
if [[ "$STATS" == S && ${#TAB_STATS[@]} -gt 0 ]]; then
    titulo "6. Estatisticas do otimizador"
    for _k in "${!TAB_STATS[@]}"; do
        ACTION="6 stats ${_k#*|}"
        exec_sql "EXEC DBMS_STATS.GATHER_TABLE_STATS(ownname => $(lit "${_k%%|*}"), tabname => $(lit "${_k#*|}"), cascade => TRUE)" \
            || ERROS=$((ERROS + 1))
    done
fi

# ---------- resize ----------
if [[ "$RESIZE" == S ]]; then
    titulo "7. Resize dos datafiles"
    echo "-- resize" >> "$SQL_FILE"
    for _t in "${!TS_RES[@]}"; do resize_ts "$_t" 1; done
fi

# ---------- resumo ----------
titulo "RESUMO"
printf '  %-4s %-45s %-7s %12s %12s %12s  %s\n' "N" "OWNER.TABELA.COLUNA [PARTICAO]" "METODO" "ANTES_MB" "DEPOIS_MB" "LIBERT_MB" "RESULTADO"
_tot=0
for i in "${CAND[@]}"; do
    _obj="${L_OWNER[i]}.${L_TAB[i]}.${L_COL[i]}${L_PART[i]:+ [${L_PART[i]}]}"
    _d="${L_DEPOIS[i]}"; _l=0
    [[ -n "$_d" ]] && _l=$(( L_BYTES[i] - _d )) && _tot=$(( _tot + _l ))
    printf '  %-4s %-45s %-7s %12s %12s %12s  %s\n' "$((i + 1))" "$_obj" "${L_MET[i]}" "$(mb "${L_BYTES[i]}")" \
        "$([[ -n $_d ]] && mb "$_d" || echo -)" "$([[ -n $_d ]] && mb "$_l" || echo -)" "${L_RES[i]}"
done
echo
log "Libertado dentro dos tablespaces: $(mb "$_tot") MB$([[ $RESIZE == S ]] && echo " | devolvido ao disco (resize): ${RESIZE_OK} MB")"
[[ "$RESIZE" != S ]] && log "O espaco fica livre DENTRO do tablespace. Para o devolver ao disco use -R ou o shrink_tablespace."
log "Erros: ${ERROS} | Log: ${LOG} | Comandos: ${SQL_FILE}"
(( ERROS > 0 )) && exit 1
exit 0
