"""Ligacao Oracle com python-oracledb (modo thin: nao precisa de Oracle Client)."""
import os
import re

import oracledb

from ... import agente_rpc

SQL_DIR = os.path.join(os.path.dirname(__file__), "sql")
IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")
TODOS = ("TODOS", "ALL", "*")


class ValidationError(ValueError):
    pass


def valid_ident(value: str, what: str) -> str:
    value = (value or "").strip().upper()
    if not IDENT_RE.match(value):
        raise ValidationError(f"{what} invalido: {value!r}")
    return value


# ------------------------------------------------------------------ ligacao
class ErroLigacao(getattr(oracledb, "DatabaseError", oracledb.Error)):
    """Erro de ligacao com a explicacao/solucao (continua a ser um oracledb.Error para quem o apanha)."""

    def __str__(self):
        return str(self.args[0]) if self.args else ""


def make_dsn(cfg: dict) -> str:
    if cfg.get("service_name"):
        return oracledb.makedsn(cfg["host"], int(cfg["port"]), service_name=cfg["service_name"])
    if cfg.get("sid"):
        return oracledb.makedsn(cfg["host"], int(cfg["port"]), sid=cfg["sid"])
    raise ValidationError("Indique o SID ou o Service Name.")


def connect(cfg: dict, password: str, direto: bool = False) -> oracledb.Connection:
    """Ligacao a base de dados. Se estiver associada a um agente cliente disponivel, os pedidos vao
    pelo agente (agente_rpc.Ligacao, com a mesma interface); senao (ou direto=True) liga-se o portal."""
    if not direto:
        lig = agente_rpc.ligar(cfg, password)
        if lig is not None:
            return lig
    mode = oracledb.AUTH_MODE_SYSDBA if cfg.get("role") == "SYSDBA" else oracledb.AUTH_MODE_DEFAULT
    try:
        conn = oracledb.connect(user=cfg["username"], password=password, dsn=make_dsn(cfg), mode=mode)
    except oracledb.Error as exc:
        dica = agente_rpc.dica_oracle(str(exc), cfg.get("username", ""))
        if dica:
            if cfg.get("cliente_id"):
                try:
                    _a, motivo = agente_rpc.alvo(cfg)
                except Exception as e2:  # noqa: BLE001
                    motivo = str(e2)
                via = (f" [Esta ligação foi feita pelo portal, não pelo agente do cliente"
                       f"{': ' + motivo if motivo else ''}.]")
            else:
                via = (" [Esta base de dados não está associada a um cliente: em Oracle → Definições → editar, escolha o "
                       "cliente (servidor da BD) e 'Pedidos feitos por: agente', para usar o modo thick do agente.]")
            raise ErroLigacao(str(exc).splitlines()[0] + dica + via) from None
        raise
    if cfg.get("pdb"):
        pdb = valid_ident(cfg["pdb"], "PDB")
        with conn.cursor() as cur:
            cur.execute(f"ALTER SESSION SET CONTAINER = {pdb}")
    return conn


def test_connection(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT SYS_CONTEXT('USERENV', 'SESSION_USER'),
                   SYS_CONTEXT('USERENV', 'CON_NAME'),
                   SYS_CONTEXT('USERENV', 'DB_NAME')
            FROM dual""")
        user, con, db = cur.fetchone()
    return {"user": user, "container": con, "db": db, "version": conn.version, "hwm": metodo_hwm(conn)}


def metodo_hwm(conn) -> str:
    """Como o shrink vai calcular o HWM com esta ligacao: X$KTFBUE (SYSDBA), vista X_$KTFBUE
    (GRANT) ou DBA_FREE_SPACE (estimativa) + DBA_EXTENTS."""
    for tab in ("sys.x$ktfbue", "sys.x_$ktfbue"):
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT 1 FROM {tab} WHERE ROWNUM = 1")
                if cur.fetchone():
                    return tab.split(".")[1].upper()
        except oracledb.Error:
            continue
    return "DBA_FREE_SPACE"


def session_id(conn):
    """SID e SERIAL# da sessao (para acompanhar o progresso e permitir cancelar)."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT sid, serial# FROM v$session
            WHERE  sid = SYS_CONTEXT('USERENV', 'SID')""")
        row = cur.fetchone()
    return (row[0], row[1]) if row else (None, None)


def current_action(conn, sid, serial):
    with conn.cursor() as cur:
        cur.execute("SELECT action, event FROM v$session WHERE sid = :1 AND serial# = :2", [sid, serial])
        row = cur.fetchone()
    return f"{row[0] or '-'} ({row[1]})" if row else None


def current_progress(conn, sid, serial):
    """Permilagem (0-1000) registada pelo bloco em V$SESSION_LONGOPS, ou None."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT sofar, totalwork FROM v$session_longops
             WHERE sid = :1 AND serial# = :2 AND opname = 'SHRINK_TS'
             ORDER BY last_update_time DESC FETCH FIRST 1 ROWS ONLY""", [sid, serial])
        row = cur.fetchone()
    if not row or not row[1]:
        return None
    return max(0, min(1000, round(1000 * row[0] / row[1])))


_PIPE_READ = """
DECLARE
  s  INTEGER;
  l  VARCHAR2(4000);
  b  VARCHAR2(32767);
BEGIN
  LOOP
    EXIT WHEN NVL(LENGTH(b), 0) > 28000;            -- o resto fica para a proxima leitura
    s := DBMS_PIPE.RECEIVE_MESSAGE(:pipe, 0);
    EXIT WHEN s <> 0;                               -- 1 = vazio (timeout 0)
    WHILE DBMS_PIPE.NEXT_ITEM_TYPE <> 0 LOOP
      DBMS_PIPE.UNPACK_MESSAGE(l);
      b := b || l || CHR(10);
    END LOOP;
  END LOOP;
  :buf := b;
END;"""


def read_pipe(conn, pipe: str) -> list[str]:
    """Linhas enviadas pelo bloco desde a ultima leitura (DBMS_PIPE). Erro se nao houver privilegio."""
    lines = []
    with conn.cursor() as cur:
        while True:
            buf = cur.var(str, 32767)
            cur.execute(_PIPE_READ, pipe=pipe, buf=buf)
            text = buf.getvalue() or ""
            if not text:
                break
            lines.extend(text.rstrip("\n").split("\n"))
            if len(text) <= 28000:
                break
    return lines


def purge_pipe(conn, pipe: str) -> None:
    with conn.cursor() as cur:
        cur.execute("BEGIN DBMS_PIPE.PURGE(:1); END;", [pipe])


def kill_session(conn, sid, serial) -> None:
    with conn.cursor() as cur:
        cur.execute(f"ALTER SYSTEM KILL SESSION '{int(sid)},{int(serial)}' IMMEDIATE")


# ------------------------------------------------------------------ consultas
def list_tablespaces(conn):
    """Tablespaces elegiveis (exclui SYSTEM, SYSAUX, UNDO e TEMP), com o espaco em segmentos LOB de utilizador
    (para o Shrink sugerir a compactacao de LOBs num tablespace de LOBs, ex. TS_<NOME>_LOB)."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT tablespace_name, status
            FROM   dba_tablespaces
            WHERE  contents = 'PERMANENT'
            AND    tablespace_name NOT IN ('SYSTEM', 'SYSAUX')
            ORDER  BY tablespace_name""")
        out = [{"name": r[0], "status": r[1], "lob_mb": 0, "total_mb": 0, "lobs": 0} for r in cur]
        try:
            cur.execute("""
                SELECT s.tablespace_name,
                       ROUND(SUM(CASE WHEN s.segment_type IN ('LOBSEGMENT', 'LOB PARTITION') THEN s.bytes END) / 1048576),
                       ROUND(SUM(s.bytes) / 1048576),
                       COUNT(CASE WHEN s.segment_type IN ('LOBSEGMENT', 'LOB PARTITION') THEN 1 END)
                FROM   dba_segments s
                JOIN   dba_users u ON u.username = s.owner AND u.oracle_maintained = 'N'
                GROUP  BY s.tablespace_name""")
            lob = {r[0]: r for r in cur}
            for t in out:
                if t["name"] in lob:
                    t["lob_mb"], t["total_mb"], t["lobs"] = int(lob[t["name"]][1] or 0), int(lob[t["name"]][2] or 0), int(lob[t["name"]][3] or 0)
        except Exception:  # noqa: BLE001 - sem acesso a DBA_SEGMENTS: so a lista
            pass
        for t in out:
            t["lob"] = t["lobs"] > 0 and (t["name"].endswith("_LOB") or "LOB" in t["name"].split("_")
                                          or (t["total_mb"] and t["lob_mb"] >= t["total_mb"] * 0.5))
        return out


REPORT_FAST = """
SELECT m.tablespace_name,
       ROUND(d.bytes / 1048576)                                  tamanho_mb,
       ROUND(m.used_space * t.block_size / 1048576)              usado_mb,
       ROUND((d.bytes - m.used_space * t.block_size) / 1048576)  livre_mb,
       ROUND(d.max_bytes / 1048576)                              max_mb
FROM   dba_tablespace_usage_metrics m
JOIN   dba_tablespaces t ON t.tablespace_name = m.tablespace_name
JOIN  (SELECT tablespace_name, SUM(bytes) bytes,
              SUM(CASE WHEN autoextensible = 'YES' THEN GREATEST(maxbytes, bytes) ELSE bytes END) max_bytes
       FROM   dba_data_files GROUP BY tablespace_name) d
       ON d.tablespace_name = m.tablespace_name
WHERE  t.contents = 'PERMANENT'
AND    t.tablespace_name NOT IN ('SYSTEM', 'SYSAUX')
ORDER  BY d.bytes DESC"""

REPORT_EXACT = """
WITH df AS (
  SELECT tablespace_name, SUM(bytes) bytes,
         SUM(CASE WHEN autoextensible = 'YES' THEN GREATEST(maxbytes, bytes) ELSE bytes END) max_bytes
  FROM   dba_data_files GROUP BY tablespace_name),
fs AS (
  SELECT tablespace_name, SUM(bytes) free_bytes
  FROM   dba_free_space GROUP BY tablespace_name)
SELECT df.tablespace_name,
       ROUND(df.bytes / 1048576)                            tamanho_mb,
       ROUND((df.bytes - NVL(fs.free_bytes, 0)) / 1048576)  usado_mb,
       ROUND(NVL(fs.free_bytes, 0) / 1048576)               livre_mb,
       ROUND(df.max_bytes / 1048576)                        max_mb
FROM   df
JOIN   dba_tablespaces t ON t.tablespace_name = df.tablespace_name
LEFT   JOIN fs ON fs.tablespace_name = df.tablespace_name
WHERE  t.contents = 'PERMANENT'
AND    t.tablespace_name NOT IN ('SYSTEM', 'SYSAUX')
ORDER  BY df.bytes DESC"""


def tablespace_report(conn, exact: bool = False):
    with conn.cursor() as cur:
        cur.execute(REPORT_EXACT if exact else REPORT_FAST)
        cols = [d[0].lower() for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur]
    for r in rows:
        r["pct_livre"] = round(r["livre_mb"] / r["tamanho_mb"] * 100, 1) if r["tamanho_mb"] else 0
    return rows


# ------------------------------------------------------------------ shrink
def validate_shrink_params(form) -> dict:
    ts = (form.get("tablespace") or "TODOS").strip().upper()
    if ts not in TODOS:
        ts = valid_ident(ts, "Tablespace")
    modo = (form.get("modo") or "ANALISE").upper()
    if modo not in ("ANALISE", "EXECUTAR"):
        raise ValidationError("Modo invalido.")
    # checkbox desmarcada nao e enviada pelo browser: ausente = N
    online = "S" if form.get("online") in ("S", "on", "1", True) else "N"
    purge = "S" if form.get("purge") in ("S", "on", "1", True) else "N"
    try:
        min_ganho = int(form.get("min_ganho") or 100)
        margem = int(form.get("margem") or 10)
        paralelo = int(form.get("paralelo") or 1)
    except ValueError as exc:
        raise ValidationError("Ganho minimo, margem e paralelismo tem de ser numeros inteiros.") from exc
    if not 1 <= paralelo <= 32:
        raise ValidationError("Paralelismo entre 1 (sem) e 32.")
    if not 0 <= min_ganho <= 10_000_000 or not 0 <= margem <= 100:
        raise ValidationError("Ganho minimo (0-10000000) ou margem (0-100) fora dos limites.")
    return {"ts": ts, "modo": modo, "online": online, "purge": purge,
            "min_ganho": min_ganho, "margem": margem, "paralelo": paralelo}


def validate_recyclebin_params(form) -> dict:
    """Purge da recyclebin: schemas (lista; vazia = todos os que tem objetos) e modo."""
    lista = form.getlist("schemas") if hasattr(form, "getlist") else (form.get("schemas") or [])
    schemas = sorted({valid_ident(x, "Schema") for x in lista if str(x).strip()})
    if len(schemas) > 200:
        raise ValidationError("No maximo 200 schemas de cada vez (ou escolha todos).")
    modo = (form.get("modo") or "ANALISE").upper()
    if modo not in ("ANALISE", "EXECUTAR"):
        raise ValidationError("Modo invalido.")
    return {"tipo": "recyclebin", "ts": "RECYCLEBIN", "modo": modo, "schemas": schemas}


def validate_compact_params(form) -> dict:
    """Compactacao de LOBs (compact_lob): tablespace (ou TODOS) e/ou OWNER.TABELA[.COLUNA], modo e opcoes."""
    s = lambda k, d="": str(form.get(k) or d).strip().upper()  # noqa: E731
    ts = s("tablespace") if "tablespace" in form else s("ts")
    if ts in TODOS:
        ts = "TODOS"
    elif ts:
        ts = valid_ident(ts, "Tablespace")
        if ts in ("SYSTEM", "SYSAUX"):
            raise ValidationError(f"O tablespace {ts} não é suportado.")
    obj = s("objeto")
    owner, tabela, coluna = s("owner"), s("tabela"), s("coluna")
    if obj:
        partes = obj.split(".")
        if len(partes) < 2 or len(partes) > 3:
            raise ValidationError("Tabela no formato OWNER.TABELA ou OWNER.TABELA.COLUNA.")
        owner, tabela = partes[0], partes[1]
        coluna = partes[2] if len(partes) == 3 else ""
    owner = valid_ident(owner, "Owner") if owner else ""
    tabela = valid_ident(tabela, "Tabela") if tabela else ""
    coluna = valid_ident(coluna, "Coluna") if coluna else ""
    if not ts and not tabela:
        raise ValidationError("Indique o tablespace (ou TODOS) ou a tabela OWNER.TABELA.")
    if tabela and not owner:
        raise ValidationError("Indique o owner da tabela (OWNER.TABELA).")
    if coluna and not tabela:
        raise ValidationError("A coluna precisa da tabela.")
    modo = s("modo", "ANALISE")
    if modo not in ("ANALISE", "EXECUTAR"):
        raise ValidationError("Modo invalido.")
    metodo = s("metodo", "AUTO")
    if metodo not in ("AUTO", "SHRINK", "MOVE"):
        raise ValidationError("Método inválido (AUTO, SHRINK ou MOVE).")
    sn = lambda k, d: "S" if form.get(k, d) in ("S", "on", "1", True) else "N"  # noqa: E731
    try:
        min_ganho = int(form.get("min_ganho") or 100)
        paralelo = int(form.get("paralelo") or 0)
    except ValueError as exc:
        raise ValidationError("Ganho mínimo e paralelismo têm de ser números inteiros.") from exc
    if not 0 <= min_ganho <= 10_000_000 or not 0 <= paralelo <= 32:
        raise ValidationError("Ganho mínimo (0-10000000) ou paralelismo (0-32) fora dos limites.")
    return {"tipo": "compact_lob", "ts": ts or f"{owner}.{tabela}", "tablespace": ts, "owner": owner, "tabela": tabela,
            "coluna": coluna, "modo": modo, "metodo": metodo, "online": sn("online", "N"), "stats": sn("stats", "N"),
            "resize": sn("resize", "N"), "forcar": sn("forcar", "N"), "min_ganho": min_ganho, "paralelo": paralelo}


def _build_compact(p: dict, pipe: str) -> str:
    with open(os.path.join(SQL_DIR, "compact_lob_block.sql")) as fh:
        block = fh.read()
    block = block[block.index("DECLARE"):].rstrip().removesuffix("/").rstrip()
    v = validate_compact_params({**p, "tablespace": p.get("tablespace") or "", "objeto": ""})   # valida de novo
    for key, val in (("&p_ts", v["tablespace"]), ("&p_owner", v["owner"]), ("&p_tabela", v["tabela"]),
                     ("&p_coluna", v["coluna"]), ("&p_modo", v["modo"]), ("&p_online", v["online"]),
                     ("&p_min_ganho", v["min_ganho"]), ("&p_metodo", v["metodo"]), ("&p_stats", v["stats"]),
                     ("&p_resize", v["resize"]), ("&p_forcar", v["forcar"]), ("&p_paralelo", v["paralelo"]),
                     ("&p_pipe", pipe)):
        block = block.replace(key, str(val))
    if "&p_" in block:
        raise RuntimeError("Marcador por substituir no bloco PL/SQL.")
    return block


def build_block(p: dict, pipe: str = "") -> str:
    """Substitui os marcadores &p_* do bloco PL/SQL (valores ja validados: sem aspas nem codigo)."""
    if p.get("tipo") == "recyclebin":
        return _build_recyclebin(p, pipe)
    if p.get("tipo") == "compact_lob":
        return _build_compact(p, pipe)
    with open(os.path.join(SQL_DIR, "shrink_block.sql")) as fh:
        block = fh.read()
    block = block[block.index("DECLARE"):]          # sem o comentario de cabecalho
    block = block.rstrip().removesuffix("/").rstrip()  # sem o "/" do SQL*Plus, se existir
    for key, val in (("&p_min_ganho", p["min_ganho"]), ("&p_margem", p["margem"]),
                     ("&p_modo", p["modo"]), ("&p_online", p["online"]),
                     ("&p_purge", p["purge"]), ("&p_ts", p["ts"]), ("&p_pipe", pipe),
                     ("&p_paralelo", int(p.get("paralelo") or 1))):
        block = block.replace(key, str(val))
    if "&p_" in block:
        raise RuntimeError("Marcador por substituir no bloco PL/SQL.")
    return block


def read_dbms_output(conn) -> list[str]:
    if getattr(conn, "remoto", False):
        return conn.dbms_output()
    lines = []
    chunk = 1000
    with conn.cursor() as cur:
        lines_var = cur.arrayvar(str, chunk, 32767)
        num_var = cur.var(int)
        while True:
            num_var.setvalue(0, chunk)
            cur.callproc("dbms_output.get_lines", (lines_var, num_var))
            n = num_var.getvalue()
            lines.extend((l or "") for l in lines_var.getvalue()[:n])
            if n < chunk:
                break
    return lines


def _build_recyclebin(p: dict, pipe: str) -> str:
    with open(os.path.join(SQL_DIR, "recyclebin_block.sql")) as fh:
        block = fh.read()
    block = block[block.index("DECLARE"):].rstrip().removesuffix("/").rstrip()
    schemas = ", ".join(f"'{valid_ident(x, 'Schema')}'" for x in p.get("schemas") or [])
    modo = "EXECUTAR" if p.get("modo") == "EXECUTAR" else "ANALISE"
    for key, val in (("&p_modo", modo), ("&p_schemas", schemas), ("&p_pipe", pipe)):
        block = block.replace(key, str(val))
    if "&p_" in block:
        raise RuntimeError("Marcador por substituir no bloco PL/SQL.")
    return block


def run_shrink(conn, params: dict, pipe: str = "") -> list[str]:
    block = build_block(params, pipe)
    with conn.cursor() as cur:
        cur.callproc("dbms_output.enable", [None])
        cur.execute(block)
    return read_dbms_output(conn)
