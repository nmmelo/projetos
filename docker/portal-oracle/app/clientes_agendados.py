"""Scripts agendados dos clientes: o agente (1.9+) deteta o crontab de cada utilizador, /etc/crontab, /etc/cron.d e
os timers systemd, vigia as execucoes e reporta o resultado; os scripts tambem se podem reportar sozinhos
('agente-portal executado' ou 'agente-portal executar -- script'). Aqui ficam os trabalhos, as execucoes, os
trabalhos manuais (caminho do script/log escolhido no portal) e a deteccao de execucoes que nao aconteceram."""
from __future__ import annotations

import datetime
import json
import os
import re

from . import eventos, store

ESTADOS = {"ok": "OK", "aviso": "Aviso", "erro": "Erro", "info": "Correu", "nao_correu": "Não correu"}
SITUACAO = {"ok": "recuperou", "aviso": "aviso", "erro": "erro", "info": "info"}
ESPECIAIS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
             "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
JOB_RE = re.compile(r"^[jm][0-9a-f]{11}$")
CAMINHO_RE = re.compile(r"^/[\w./@+-]{1,490}$")
NOMES_MES = {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
NOMES_DIA = {n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())}


DIAS_LOGS_PADRAO, DIAS_LOGS_MAX = 90, 366
LOG_KB_PADRAO, LOG_KB_MAX = 1024, 10240


def dias_logs_padrao() -> int:
    try:
        return max(1, min(DIAS_LOGS_MAX, int(store.get_setting("clientes_dias_logs_agendados") or DIAS_LOGS_PADRAO)))
    except ValueError:
        return DIAS_LOGS_PADRAO


def dias_logs(c: dict) -> int:
    """Dias que os logs (e as execucoes) ficam guardados neste cliente: o do cliente ou o de Configuracao -> Clientes."""
    try:
        v = int(c.get("dias_logs_agendados") or 0)
    except (TypeError, ValueError):
        v = 0
    return max(1, min(DIAS_LOGS_MAX, v)) if v else dias_logs_padrao()


def log_kb() -> int:
    try:
        return max(16, min(LOG_KB_MAX, int(store.get_setting("clientes_log_agendados_kb") or LOG_KB_PADRAO)))
    except ValueError:
        return LOG_KB_PADRAO


SISTEMA_PREFIXOS = ("/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/etc/cron.", "/etc/rc.")
SISTEMA_CMDS = ("run-parts", "anacron", "0anacron", "raid-check", "logrotate", "e2scrub", "sa1", "sa2", "debian-sa1",
                "popularity-contest", "systemd-tmpfiles", "updatedb", "mandb", "unattended-upgrade", "dnf-automatic",
                "fstrim", "certbot", "php/sessionclean", "sessionclean")


def e_sistema(j: dict) -> bool:
    """Rotina do sistema operativo (run-parts /etc/cron.hourly, /usr/sbin/raid-check, sysstat...): o script ou o
    primeiro comando esta em /usr, /bin, /sbin, /lib (fora de /usr/local) ou e uma ferramenta conhecida do sistema."""
    if j.get("manual"):
        return False
    alvo = (j.get("script") or "").strip()
    cmd = (j.get("comando") or "").strip()
    toks = [x for x in re.split(r"[\s;&|()]+", cmd) if x and "=" not in x.split("/")[0]]
    for t in toks:
        if t in ("[", "test", "-x", "-e", "-f", "then", "if", "fi", "exec", "nice", "ionice", "nohup", "sh", "bash",
                 "/bin/sh", "/bin/bash", "cd", "sleep"):
            continue
        if not alvo:
            alvo = t
        break
    base = os.path.basename(alvo)
    if any(x in cmd for x in ("run-parts", "anacron")) or base in SISTEMA_CMDS or any(c in alvo for c in SISTEMA_CMDS[-2:]):
        return True
    return alvo.startswith(SISTEMA_PREFIXOS) and not alvo.startswith("/usr/local/")


def vigiar_sistema() -> bool:
    return store.get_setting("clientes_agendados_sistema") == "1"


# ============================================================ expressoes cron
def _campo(txt: str, lo: int, hi: int, nomes: dict | None = None) -> set:
    out = set()
    for parte in txt.lower().split(","):
        passo, com_passo = 1, "/" in parte
        if com_passo:
            parte, p = parte.split("/", 1)
            passo = int(p)
        if parte in ("*", ""):
            a, b = lo, hi
        elif "-" in parte:
            a, b = (int(nomes.get(x, x)) if nomes else int(x) for x in parte.split("-", 1))
        else:
            a = int(nomes.get(parte, parte)) if nomes else int(parte)
            b = hi if com_passo else a
        out.update(range(a, b + 1, max(1, passo)))
    return out


def analisar(horario: str) -> dict | None:
    """{min, hora, dia, mes, dsem, dia_restrito, dsem_restrito} ou None (@reboot, timers, invalido)."""
    h = ESPECIAIS.get((horario or "").strip(), (horario or "").strip())
    p = h.split()
    if len(p) != 5:
        return None
    try:
        dsem = {d % 7 for d in _campo(p[4], 0, 7, NOMES_DIA)}
        return {"min": _campo(p[0], 0, 59), "hora": _campo(p[1], 0, 23), "dia": _campo(p[2], 1, 31),
                "mes": _campo(p[3], 1, 12, NOMES_MES), "dsem": dsem,
                "dia_r": p[2] != "*", "dsem_r": p[4] != "*"}
    except (ValueError, TypeError):
        return None


def _dia_ok(c: dict, d: datetime.date) -> bool:
    if d.month not in c["mes"]:
        return False
    dm, ds = d.day in c["dia"], (d.isoweekday() % 7) in c["dsem"]
    if c["dia_r"] and c["dsem_r"]:
        return dm or ds                      # semantica do cron: basta um dos dois
    return dm and ds


def anterior(horario: str, ate: datetime.datetime) -> datetime.datetime | None:
    """A ultima hora prevista <= ate (procura ate ~400 dias para tras)."""
    c = analisar(horario)
    if not c:
        return None
    ate = ate.replace(second=0, microsecond=0)
    for k in range(0, 400):
        d = (ate - datetime.timedelta(days=k)).date()
        if not _dia_ok(c, d):
            continue
        for h in sorted(c["hora"], reverse=True):
            for m in sorted(c["min"], reverse=True):
                t = datetime.datetime(d.year, d.month, d.day, h, m)
                if t <= ate:
                    return t
    return None


def seguinte(horario: str, desde: datetime.datetime) -> datetime.datetime | None:
    c = analisar(horario)
    if not c:
        return None
    desde = desde.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    for k in range(0, 400):
        d = (desde + datetime.timedelta(days=k)).date()
        if not _dia_ok(c, d):
            continue
        for h in sorted(c["hora"]):
            for m in sorted(c["min"]):
                t = datetime.datetime(d.year, d.month, d.day, h, m)
                if t >= desde:
                    return t
    return None


def descrever_horario(horario: str) -> str:
    h = (horario or "").strip()
    if h == "@reboot":
        return "no arranque"
    p = ESPECIAIS.get(h, h).split()
    if len(p) != 5:
        return h
    m, hr, dia, mes, ds = p
    if m.isdigit() and hr.isdigit():
        hora = f"{int(hr):02d}:{int(m):02d}"
        if dia == mes == ds == "*":
            return f"todos os dias às {hora}"
        if dia == mes == "*":
            return f"às {hora} (dias da semana {ds})"
        if mes == ds == "*":
            return f"dia {dia} de cada mês às {hora}"
        return f"às {hora} (dia {dia}, mês {mes}, semana {ds})"
    if m.isdigit() and hr == "*" and dia == mes == ds == "*":
        return f"de hora a hora, aos {int(m)} min"
    if m.startswith("*/") and hr == dia == mes == ds == "*":
        return f"a cada {m[2:]} min"
    return h


# ============================================================ dados
def _dt(txt) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(str(txt)[:19].replace("T", " "))
    except (TypeError, ValueError):
        return None


def listar(cid: int | None = None, incluir_removidos: bool = False, sistema: bool | None = False) -> list[dict]:
    """sistema: False = so os trabalhos (sem as rotinas do sistema), True = so as rotinas, None = todos."""
    q = ("SELECT a.*, c.nome AS cliente_nome FROM cliente_agendados a JOIN clientes c ON c.id = a.cliente_id WHERE 1=1")
    par: list = []
    if sistema is True:
        q += " AND a.sistema = 1"
    elif sistema is False:
        q += " AND (a.sistema IS NULL OR a.sistema = 0)"
    if cid:
        q += " AND a.cliente_id = ?"
        par.append(cid)
    if not incluir_removidos:
        q += " AND a.removido = 0"
    with store.tx() as t:
        rows = t.all(q + " ORDER BY c.nome, a.manual DESC, a.script, a.horario", tuple(par))
    agora = datetime.datetime.now()
    for r in rows:
        r["horario_txt"] = descrever_horario(r["horario"] or "") if r["tipo"] != "timer" else (r["horario"] or "")
        r["proxima"] = seguinte(r["horario"], agora) if r["tipo"] in ("cron", "manual") else None
        r["prevista"] = anterior(r["horario"], agora) if r["tipo"] in ("cron", "manual") else None
        r["estado_atual"] = r["ultimo_estado"] or ""
        if r.get("falta_em") and (not r["ultimo_inicio"] or r["ultimo_inicio"] < r["falta_em"]):
            r["estado_atual"] = "nao_correu"
        r["nome_mostrar"] = r["nome"] or (r["script"] or (r["comando"] or "")[:80])
        r["log_detetado"] = r["log_path"] or ""
        r["log_efetivo"] = r.get("log_portal") or r["log_path"] or ""
    return rows


def obter(aid: int) -> dict | None:
    with store.tx() as t:
        return t.one("SELECT * FROM cliente_agendados WHERE id = ?", (aid,))


def execucoes(cid: int | None = None, aid: int | None = None, estado: str = "", limite: int = 200) -> list[dict]:
    q = ("SELECT e.id, e.cliente_id, e.agendado_id, e.job_id, e.script, e.inicio, e.fim, e.duracao, e.codigo, e.estado, "
         "e.fonte, e.mensagem, e.recebido, e.log_path, e.log_bytes, c.nome AS cliente_nome, a.nome AS ag_nome, "
         "a.script AS ag_script FROM cliente_execucoes e "
         "JOIN clientes c ON c.id = e.cliente_id LEFT JOIN cliente_agendados a ON a.id = e.agendado_id WHERE 1=1")
    par: list = []
    if cid:
        q += " AND e.cliente_id = ?"
        par.append(cid)
    if aid:
        q += " AND e.agendado_id = ?"
        par.append(aid)
    if estado:
        q += " AND e.estado = ?"
        par.append(estado)
    with store.tx() as t:
        return t.all(q + f" ORDER BY e.id DESC LIMIT {int(limite)}", tuple(par))


def log_execucao(cid: int, xid: int) -> dict | None:
    with store.tx() as t:
        return t.one("SELECT e.id, e.inicio, e.fim, e.estado, e.codigo, e.log, e.log_path, e.log_bytes, e.script, "
                     "a.nome AS ag_nome FROM cliente_execucoes e LEFT JOIN cliente_agendados a ON a.id = e.agendado_id "
                     "WHERE e.id = ? AND e.cliente_id = ?", (xid, cid))


def receber_inventario(c: dict, dados: dict) -> None:
    """Lista de trabalhos detetada pelo agente: acrescenta os novos, atualiza e marca os que desapareceram."""
    jobs = dados.get("jobs") if isinstance(dados, dict) else None
    if not isinstance(jobs, list):
        return
    agora = store.now()
    vistos = set()
    with store.tx() as t:
        atuais = {r["job_id"]: r for r in t.all("SELECT * FROM cliente_agendados WHERE cliente_id = ? AND manual = 0",
                                               (c["id"],))}
        for j in jobs[:500]:
            if not isinstance(j, dict) or not JOB_RE.match(str(j.get("id", ""))):
                continue
            jid = j["id"]
            vistos.add(jid)
            campos = {"tipo": str(j.get("tipo", ""))[:10], "origem": str(j.get("origem", ""))[:255],
                      "utilizador": str(j.get("utilizador", ""))[:64], "horario": str(j.get("horario", ""))[:255],
                      "comando": str(j.get("comando", ""))[:2000], "script": str(j.get("script", ""))[:500],
                      "log_path": str(j.get("log", ""))[:500], "visto": agora, "removido": 0}
            sis = 1 if e_sistema({**campos, "manual": 0}) else 0
            campos["sistema"] = sis
            if jid in atuais:
                if atuais[jid].get("sistema") is None and sis and not vigiar_sistema():
                    campos["ativo"] = 0            # rotina do sistema ja existente: deixa de ser vigiada (uma vez)
                t.update("cliente_agendados", atuais[jid]["id"], campos)
            else:
                t.insert("cliente_agendados", {**campos, "cliente_id": c["id"], "job_id": jid, "manual": 0,
                                               "ativo": 0 if sis and not vigiar_sistema() else 1,
                                               "alertar_falta": 0 if sis else 1, "tolerancia": 15, "detetado": agora,
                                               "criado": agora, "execucoes": 0})
        for jid, r in atuais.items():
            if jid not in vistos and not r["removido"]:
                t.update("cliente_agendados", r["id"], {"removido": 1})


def para_agente(cid: int) -> dict:
    """O que segue na resposta da sincronizacao: trabalhos manuais e os desligados."""
    with store.tx() as t:
        rows = t.all("SELECT job_id, manual, ativo, script, log_path, log_portal FROM cliente_agendados WHERE cliente_id = ? "
                     "AND removido = 0", (cid,))
    return {"manuais": [{"id": r["job_id"], "script": r["script"] or "", "log": r["log_portal"] or r["log_path"] or ""}
                        for r in rows if r["manual"] and r["ativo"]],
            "desligados": [r["job_id"] for r in rows if not r["manual"] and not r["ativo"]],
            "logs": {r["job_id"]: r["log_portal"] for r in rows if not r["manual"] and r["log_portal"]},
            "log_max": log_kb() * 1024, "guardar_log": True, "dias_logs": _dias_cliente(cid)}


def _dias_cliente(cid: int) -> int:
    with store.tx() as t:
        c = t.one("SELECT dias_logs_agendados FROM clientes WHERE id = ?", (cid,))
    return dias_logs(c or {})


# ============================================================ logs de pastas (nomes com datas)
def receber_log(c: dict, e: dict) -> None:
    """Ficheiro de log de uma pasta (ou padrao) vigiada: o agente envia cada ficheiro novo ou alterado; um ficheiro
    com o mesmo caminho e substituido (log que cresce)."""
    f = str(e.get("ficheiro") or "")[:500]
    if not f.startswith("/"):
        return
    txt = e.get("log") if isinstance(e.get("log"), str) else ""
    lim = log_kb() * 1024
    if len(txt) > lim:
        txt = f"[… início cortado: o log tinha {len(txt)} caracteres]\n" + txt[-lim:]
    jid = str(e.get("job") or "")[:20]
    est = e.get("estado") if e.get("estado") in ("ok", "aviso", "erro", "info") else "info"
    try:
        tam = int(e.get("tamanho") or 0)
        nerr, nav = int(e.get("erros") or 0), int(e.get("avisos") or 0)
    except (TypeError, ValueError):
        tam, nerr, nav = 0, 0, 0
    campos = {"mtime": str(e.get("mtime") or "")[:19].replace("T", " "), "tamanho": tam, "bytes": len(txt.encode()),
              "estado": est, "erros": nerr, "avisos": nav, "conteudo": txt, "recebido": store.now()}
    with store.tx() as t:
        a = t.one("SELECT id FROM cliente_agendados WHERE cliente_id = ? AND job_id = ?", (c["id"], jid)) if jid else None
        campos.update(agendado_id=a["id"] if a else None, job_id=jid)
        r = t.one("SELECT id FROM cliente_ag_logs WHERE cliente_id = ? AND ficheiro = ?", (c["id"], f))
        if r:
            t.update("cliente_ag_logs", r["id"], campos)
        else:
            t.insert("cliente_ag_logs", {**campos, "cliente_id": c["id"], "ficheiro": f})


def listar_logs(cid: int | None = None, aid: int | None = None, q: str = "", desde: str = "", ate: str = "",
                limite: int = 500) -> list[dict]:
    sql = ("SELECT l.id, l.cliente_id, l.agendado_id, l.ficheiro, l.mtime, l.tamanho, l.bytes, l.estado, l.erros, l.avisos, "
           "l.recebido, c.nome AS cliente_nome, a.nome AS ag_nome, a.script AS ag_script, a.comando AS ag_comando "
           "FROM cliente_ag_logs l JOIN clientes c ON c.id = l.cliente_id LEFT JOIN cliente_agendados a ON a.id = l.agendado_id "
           "WHERE 1=1")
    par: list = []
    for cond, val in (("l.cliente_id = ?", cid), ("l.agendado_id = ?", aid), ("l.mtime >= ?", desde), ("l.mtime <= ?", ate)):
        if val:
            sql += " AND " + cond
            par.append(val)
    if q:
        sql += " AND l.ficheiro LIKE ?"
        par.append(f"%{q}%")
    with store.tx() as t:
        rows = t.all(sql + f" ORDER BY l.mtime DESC LIMIT {int(limite)}", tuple(par))
    for r in rows:
        r["nome"] = os.path.basename(r["ficheiro"])
        r["pasta"] = os.path.dirname(r["ficheiro"])
        r["dia"] = (r["mtime"] or "")[:10]
        r["trabalho"] = r["ag_nome"] or r["ag_script"] or (r["ag_comando"] or "")[:60]
    return rows


def obter_log(cid: int, lid: int) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT l.*, a.nome AS ag_nome, a.script AS ag_script FROM cliente_ag_logs l "
                  "LEFT JOIN cliente_agendados a ON a.id = l.agendado_id WHERE l.id = ? AND l.cliente_id = ?", (lid, cid))
        if r:                                  # vizinhos por data (anterior / seguinte do mesmo trabalho)
            base = "SELECT id FROM cliente_ag_logs WHERE cliente_id = ? AND " + \
                   ("agendado_id = ?" if r["agendado_id"] else "agendado_id IS NULL")
            par = (cid, r["agendado_id"]) if r["agendado_id"] else (cid,)
            ant = t.one(base + " AND (mtime < ? OR (mtime = ? AND id < ?)) ORDER BY mtime DESC, id DESC LIMIT 1",
                        par + (r["mtime"], r["mtime"], lid))
            seg = t.one(base + " AND (mtime > ? OR (mtime = ? AND id > ?)) ORDER BY mtime, id LIMIT 1",
                        par + (r["mtime"], r["mtime"], lid))
            r["anterior"], r["seguinte"] = (ant or {}).get("id"), (seg or {}).get("id")
    return r


def logs_da_execucao(x: dict) -> list[dict]:
    """Logs de pasta escritos durante uma execucao (mtime entre o inicio e o fim + 2 min)."""
    ini, fim = _dt(x.get("inicio")), _dt(x.get("fim")) or _dt(x.get("inicio"))
    if not ini or not x.get("agendado_id"):
        return []
    return listar_logs(x["cliente_id"], x["agendado_id"], desde=(ini - datetime.timedelta(seconds=30)).isoformat(sep=" "),
                       ate=(fim + datetime.timedelta(minutes=2)).isoformat(sep=" "), limite=50)


def guardar_manual(cid: int, d: dict, aid: int | None = None) -> int:
    script = (d.get("script") or "").strip()
    log = (d.get("log_path") or "").strip()
    if script and not CAMINHO_RE.match(script):
        raise ValueError("Caminho do script inválido (absoluto, sem espaços).")
    if log and not CAMINHO_RE.match(log):
        raise ValueError("Caminho do log inválido (absoluto, sem espaços).")
    if not script and not log and not aid:
        raise ValueError("Indique o caminho do script e/ou do log.")
    horario = (d.get("horario") or "").strip()
    if horario and not analisar(horario):
        raise ValueError("Horário cron inválido (5 campos, ex. 30 2 * * *, ou @daily).")
    campos = {"nome": (d.get("nome") or "").strip()[:200], "script": script, "log_path": log, "horario": horario,
              "tolerancia": max(1, min(1440, int(d.get("tolerancia") or 15))),
              "alertar_falta": 1 if d.get("alertar_falta") else 0, "ativo": 1 if d.get("ativo", True) else 0}
    with store.tx() as t:
        if aid:
            r = t.one("SELECT * FROM cliente_agendados WHERE id = ? AND cliente_id = ?", (aid, cid))
            if not r:
                raise ValueError("Trabalho inexistente.")
            if not r["manual"]:                 # nos detetados: nome, log (substitui o detetado), alertas, tolerancia, ativo
                campos = {**{k: campos[k] for k in ("nome", "tolerancia", "alertar_falta", "ativo")},
                          "log_portal": log if log and log != (r["log_path"] or "") else None}
            t.update("cliente_agendados", aid, campos)
            return aid
        import hashlib
        jid = "m" + hashlib.sha1(f"{cid}|{script}|{log}|{store.now()}".encode()).hexdigest()[:11]
        return t.insert("cliente_agendados", {**campos, "cliente_id": cid, "job_id": jid, "tipo": "manual", "manual": 1,
                                              "origem": "portal", "comando": script, "criado": store.now(),
                                              "detetado": store.now(), "execucoes": 0, "removido": 0})


def apagar(cid: int, aid: int) -> None:
    with store.tx() as t:
        r = t.one("SELECT manual FROM cliente_agendados WHERE id = ? AND cliente_id = ?", (aid, cid))
        if r and r["manual"]:
            t.run("DELETE FROM cliente_execucoes WHERE agendado_id = ?", (aid,))
            t.run("DELETE FROM cliente_agendados WHERE id = ?", (aid,))
        elif r:
            t.update("cliente_agendados", aid, {"ativo": 0})


def receber_execucao(c: dict, e: dict, link: str = "") -> None:
    """Evento do agente com tipo 'agendado' (execucao terminada)."""
    est = e.get("estado") if e.get("estado") in ("ok", "aviso", "erro", "info") else "info"
    jid = str(e.get("job", ""))[:20]
    script = str(e.get("script", ""))[:500]
    msg = str(e.get("mensagem", ""))[:4000]
    ini = str(e.get("inicio", ""))[:19].replace("T", " ") or store.now()
    fim = str(e.get("fim", ""))[:19].replace("T", " ") or store.now()
    try:
        cod = int(e["codigo"]) if e.get("codigo") is not None else None
    except (TypeError, ValueError):
        cod = None
    try:
        dur = int(e["duracao"]) if e.get("duracao") is not None else None
    except (TypeError, ValueError):
        dur = None
    log_txt = e.get("log") if isinstance(e.get("log"), str) else None
    if log_txt is not None:
        lim = log_kb() * 1024
        if len(log_txt) > lim:
            log_txt = "[… início cortado: o log tinha " + f"{len(log_txt)} caracteres]\n" + log_txt[-lim:]
    with store.tx() as t:
        a = None
        if JOB_RE.match(jid):
            a = t.one("SELECT * FROM cliente_agendados WHERE cliente_id = ? AND job_id = ?", (c["id"], jid))
        if not a and script:
            a = t.one("SELECT * FROM cliente_agendados WHERE cliente_id = ? AND script = ? AND removido = 0 "
                      "ORDER BY manual, id", (c["id"], script))
        if not a and script:                   # script que se reporta e ainda nao foi detetado: fica como manual
            import hashlib
            jid = "m" + hashlib.sha1(f"{c['id']}|{script}".encode()).hexdigest()[:11]
            aid = t.insert("cliente_agendados", {"cliente_id": c["id"], "job_id": jid, "tipo": "manual", "manual": 1,
                                                 "origem": "reportado pelo script", "script": script, "comando": script,
                                                 "horario": "", "ativo": 1, "alertar_falta": 0, "tolerancia": 15,
                                                 "criado": store.now(), "detetado": store.now(), "execucoes": 0,
                                                 "removido": 0})
            a = t.one("SELECT * FROM cliente_agendados WHERE id = ?", (aid,))
        t.insert("cliente_execucoes", {"cliente_id": c["id"], "agendado_id": a["id"] if a else None, "job_id": jid,
                                       "script": script, "inicio": ini, "fim": fim, "duracao": dur, "codigo": cod,
                                       "estado": est, "fonte": str(e.get("fonte", ""))[:20], "mensagem": msg,
                                       "recebido": store.now(), "log": log_txt,
                                       "log_path": str(e.get("log_path") or "")[:500] or None,
                                       "log_bytes": len(log_txt.encode()) if log_txt is not None else None})
        anterior_est = None
        if a:
            anterior_est = "nao_correu" if a.get("falta_em") and (not a["ultimo_inicio"] or a["ultimo_inicio"] < a["falta_em"]) \
                else a["ultimo_estado"]
            t.update("cliente_agendados", a["id"], {"ultimo_inicio": ini, "ultimo_fim": fim, "ultimo_estado": est,
                                                    "ultimo_codigo": cod, "ultima_duracao": dur, "ultima_msg": msg,
                                                    "execucoes": (a["execucoes"] or 0) + 1})
    if a and not a["ativo"]:
        return
    nome = (a and (a["nome"] or a["script"])) or script or "script"
    dados = {"cliente": c["nome"], "script": script or (a and a["script"]) or ""}
    if est in ("erro", "aviso"):
        eventos.emitir("clientes.agendado", est, f"{c['nome']} · {nome}: {ESTADOS[est].lower()}",
                       f"{msg}\n\nInício {ini}" + (f", duração {dur} s" if dur is not None else "") + (f", código {cod}" if cod is not None else "") + ".",
                       link, dados=dados)
    elif est == "ok" and anterior_est in ("erro", "aviso", "nao_correu"):
        eventos.emitir("clientes.agendado", "recuperou", f"{c['nome']} · {nome}: voltou a correr bem",
                       f"Estado anterior: {ESTADOS.get(anterior_est, anterior_est)}. {msg}", link, dados=dados)


def verificar_faltas(_par=None) -> tuple[str, str]:
    """Tarefa agendada: trabalhos com alerta que deviam ter corrido (hora prevista + tolerancia) e nao correram.
    So para trabalhos ja vistos a correr pelo menos uma vez (a vigilancia funciona nesse cliente) e com o agente
    em contacto (sem contacto avisa o evento 'Contacto do agente')."""
    from . import clientes
    agora = datetime.datetime.now()
    faltas = []
    estados = {c["id"]: c for c in clientes.listar()}
    for a in listar():
        c = estados.get(a["cliente_id"])
        if not c or not a["ativo"] or not a["alertar_falta"] or not a["execucoes"] or a["tipo"] not in ("cron", "manual"):
            continue
        if c["contacto"]["cor"] == "vermelho":
            continue
        prev = anterior(a["horario"], agora - datetime.timedelta(minutes=int(a["tolerancia"] or 15)))
        if not prev:
            continue
        det = _dt(a["detetado"])
        if det and prev < det:
            continue
        ult = _dt(a["ultimo_inicio"])
        if ult and ult >= prev - datetime.timedelta(minutes=2):
            continue
        p = prev.isoformat(sep=" ", timespec="seconds")
        if a.get("falta_em") == p:
            continue
        with store.tx() as t:
            t.update("cliente_agendados", a["id"], {"falta_em": p})
        faltas.append(f"{c['nome']} · {a['nome_mostrar']}")
        eventos.emitir("clientes.agendado", "nao_correu", f"{c['nome']} · {a['nome_mostrar']}: não correu",
                       f"Devia ter corrido às {p} ({a['horario_txt']}); última execução: {a['ultimo_inicio'] or 'nunca'}. "
                       f"Tolerância {a['tolerancia']} min.", f"/clientes/cliente/{c['id']}?aba=agendados",
                       dados={"cliente": c["nome"], "script": a["script"] or ""})
    for c in estados.values():                # execucoes e logs: guardados os dias do cliente (ou os de omissao)
        with store.tx() as t:
            t.run("DELETE FROM cliente_execucoes WHERE cliente_id = ? AND recebido < ?",
                  (c["id"], store.ago(days=dias_logs(c))))
            t.run("DELETE FROM cliente_ag_logs WHERE cliente_id = ? AND (mtime < ? OR (mtime IS NULL AND recebido < ?))",
                  (c["id"], store.ago(days=dias_logs(c)), store.ago(days=dias_logs(c))))
    if faltas:
        return "aviso", "Não correram: " + ", ".join(faltas)
    return "sucesso", "Sem execuções em falta."


def resumo(rows: list[dict]) -> dict:
    out = {"total": len(rows), "ok": 0, "erro": 0, "aviso": 0, "nao_correu": 0, "sem": 0}
    for r in rows:
        e = r["estado_atual"]
        if e in ("ok", "info"):
            out["ok"] += 1
        elif e in out:
            out[e] += 1
        else:
            out["sem"] += 1
    return out


def json_curto(v) -> str:
    return json.dumps(v, ensure_ascii=False)
