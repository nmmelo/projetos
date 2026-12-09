"""Modulo Tarefas de equipa: equipas (utilizadores locais ou do AD), tarefas com responsavel, participantes (ou a
equipa inteira), tarefa relacionada, prioridade, estado do workflow, % feito, prazo, meta e fases; historico e
comentarios; email diario com as tarefas de cada pessoa e aviso por email/sininho quando uma tarefa e atribuida.

Prioridades e estados do workflow sao configuraveis (Definicoes). Um estado "final" conta como concluido.
"""
import datetime as dt
import logging
import re

from . import eventos, modulos, settings, store

log = logging.getLogger(__name__)

COR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DATA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PRIORIDADES_PADRAO = [("Baixa", "#64748b"), ("Média", "#2563eb"), ("Alta", "#d97706"), ("Urgente", "#dc2626")]
ESTADOS_PADRAO = [("Por fazer", "#64748b", 0), ("Em curso", "#2563eb", 0), ("Em revisão", "#7c3aed", 0),
                  ("Bloqueada", "#dc2626", 0), ("Concluída", "#16a34a", 1)]


class ErroEquipa(Exception):
    pass


def hoje() -> str:
    return dt.date.today().isoformat()


# ============================================================================ definicoes (prioridades, workflow)
def garantir_padrao() -> None:
    with store.tx() as t:
        if not t.one("SELECT id FROM eq_prioridades"):
            for i, (n, c) in enumerate(PRIORIDADES_PADRAO):
                t.insert("eq_prioridades", {"nome": n, "cor": c, "ordem": i + 1})
        if not t.one("SELECT id FROM eq_estados"):
            for i, (n, c, f) in enumerate(ESTADOS_PADRAO):
                t.insert("eq_estados", {"nome": n, "cor": c, "ordem": i + 1, "final": f})


def prioridades() -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        return t.all("SELECT * FROM eq_prioridades ORDER BY ordem, id")


def estados() -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        return t.all("SELECT * FROM eq_estados ORDER BY ordem, id")


def _def_tabela(tipo: str) -> str:
    if tipo not in ("prioridade", "estado"):
        raise ErroEquipa("tipo inválido")
    return "eq_prioridades" if tipo == "prioridade" else "eq_estados"


def guardar_definicao(tipo: str, f, did: int | None = None) -> int:
    tab = _def_tabela(tipo)
    nome = str(f.get("nome") or "").strip()[:50]
    cor = str(f.get("cor") or "#64748b").strip()
    if not nome:
        raise ErroEquipa("Indique o nome.")
    if not COR_RE.match(cor):
        raise ErroEquipa("Cor inválida (#rrggbb).")
    d = {"nome": nome, "cor": cor, "ordem": int(f.get("ordem") or 0)}
    if tipo == "estado":
        d["final"] = 1 if f.get("final") else 0
    with store.tx() as t:
        if t.one(f"SELECT id FROM {tab} WHERE LOWER(nome) = ? AND id <> ?", (nome.lower(), did or 0)):
            raise ErroEquipa("Já existe com esse nome.")
        if did:
            t.update(tab, did, d)
            return did
        if not d["ordem"]:
            d["ordem"] = (t.one(f"SELECT MAX(ordem) AS m FROM {tab}") or {}).get("m") or 0
            d["ordem"] += 1
        return t.insert(tab, d)


def apagar_definicao(tipo: str, did: int, substituto: int | None) -> int:
    """Apaga; as tarefas que o usavam passam para o substituto (ou ficam sem prioridade). Devolve quantas mudaram."""
    tab = _def_tabela(tipo)
    col = "prioridade_id" if tipo == "prioridade" else "estado_id"
    with store.tx() as t:
        if tipo == "estado" and len(t.all("SELECT id FROM eq_estados")) <= 2:
            raise ErroEquipa("O workflow precisa de pelo menos dois estados.")
        if tipo == "estado" and not substituto and t.one("SELECT id FROM eq_tarefas WHERE estado_id = ?", (did,)):
            raise ErroEquipa("Há tarefas neste estado: escolha para que estado passam.")
        if substituto == did:
            raise ErroEquipa("O substituto tem de ser outro.")
        n = t.run(f"UPDATE eq_tarefas SET {col} = ? WHERE {col} = ?", (substituto or None, did))
        t.run(f"DELETE FROM {tab} WHERE id = ?", (did,))
        if tipo == "estado" and not t.one("SELECT id FROM eq_estados WHERE final = 1"):
            ultimo = t.one("SELECT id FROM eq_estados ORDER BY ordem DESC, id DESC")
            t.run("UPDATE eq_estados SET final = 1 WHERE id = ?", (ultimo["id"],))
    return n or 0


# ============================================================================ pessoas e equipas
def pessoas() -> dict[str, dict]:
    """username -> {nome, email, origem, key}: utilizadores do portal (locais e do AD) e o administrador."""
    out = {}
    adm = settings.admin()
    if adm:
        out[adm["username"]] = {"nome": adm.get("name") or adm["username"], "email": adm.get("email") or "",
                                "origem": "admin", "key": "admin"}
    for u in store.list_users():
        if not u.get("active"):
            continue
        out[u["username"]] = {"nome": u.get("name") or " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x)
                              or u["username"], "email": u.get("email") or "",
                              "origem": "ad" if (u.get("auth_tipo") or "local") in ("ldap", "ad") else "local",
                              "key": str(u["id"])}
    return out


def equipas(user=None) -> list[dict]:
    with store.tx() as t:
        es = t.all("SELECT * FROM eq_equipas ORDER BY nome")
        ms = t.all("SELECT * FROM eq_membros ORDER BY papel DESC, nome, username")
        nt = {r["equipa_id"]: r for r in t.all(
            "SELECT equipa_id, COUNT(*) AS n, SUM(CASE WHEN concluida_em IS NULL THEN 1 ELSE 0 END) AS abertas "
            "FROM eq_tarefas GROUP BY equipa_id")}
    for e in es:
        e["membros"] = [m for m in ms if m["equipa_id"] == e["id"]]
        e["n_tarefas"] = (nt.get(e["id"]) or {}).get("n") or 0
        e["abertas"] = (nt.get(e["id"]) or {}).get("abertas") or 0
    if user is not None and not ve_todas(user):
        meus = ids_equipas(user)
        es = [e for e in es if e["id"] in meus]
    return es


def equipa(eid: int) -> dict | None:
    return next((e for e in equipas() if e["id"] == eid), None)


def ve_todas(user) -> bool:
    return user.total or user.can("equipa.todas")


def ids_equipas(user) -> set:
    with store.tx() as t:
        return {r["equipa_id"] for r in t.all("SELECT equipa_id FROM eq_membros WHERE username = ?", (user.username,))}


def guardar_equipa(f, membros: list[dict], por: str, eid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:100]
    cor = str(f.get("cor") or "#2563eb").strip()
    if not nome:
        raise ErroEquipa("Indique o nome da equipa.")
    if not COR_RE.match(cor):
        cor = "#2563eb"
    d = {"nome": nome, "descricao": str(f.get("descricao") or "").strip()[:500], "cor": cor,
         "email_diario": 1 if f.get("email_diario") else 0}
    vistos, limpos = set(), []
    for m in membros:
        u = str(m.get("username") or "").strip()
        if not u or u.lower() in vistos or not re.match(r"^[\w.@\\-]{1,64}$", u):
            continue
        vistos.add(u.lower())
        limpos.append({"username": u, "nome": str(m.get("nome") or u)[:150], "email": str(m.get("email") or "")[:255],
                       "origem": m.get("origem") if m.get("origem") in ("local", "ad", "admin") else "ad",
                       "papel": "gestor" if m.get("papel") == "gestor" else "membro"})
    with store.tx() as t:
        if t.one("SELECT id FROM eq_equipas WHERE LOWER(nome) = ? AND id <> ?", (nome.lower(), eid or 0)):
            raise ErroEquipa("Já existe uma equipa com esse nome.")
        if eid:
            t.update("eq_equipas", eid, d)
        else:
            d.update(criado_em=store.now(), criado_por=por)
            eid = t.insert("eq_equipas", d)
        t.run("DELETE FROM eq_membros WHERE equipa_id = ?", (eid,))
        for m in limpos:
            t.insert("eq_membros", {**m, "equipa_id": eid})
    return eid


def apagar_equipa(eid: int) -> None:
    with store.tx() as t:
        if t.one("SELECT id FROM eq_tarefas WHERE equipa_id = ?", (eid,)):
            raise ErroEquipa("A equipa tem tarefas: apague-as ou passe-as para outra equipa primeiro.")
        t.run("DELETE FROM eq_membros WHERE equipa_id = ?", (eid,))
        t.run("DELETE FROM eq_equipas WHERE id = ?", (eid,))


# ============================================================================ tarefas
def _enriquecer(ts: list[dict]) -> list[dict]:
    if not ts:
        return ts
    pr = {p["id"]: p for p in prioridades()}
    es = {e["id"]: e for e in estados()}
    eqs = {e["id"]: e for e in equipas()}
    ps = pessoas()
    ids = [x["id"] for x in ts]
    marca = ",".join("?" * len(ids))
    with store.tx() as t:
        part = t.all(f"SELECT tarefa_id, username FROM eq_participantes WHERE tarefa_id IN ({marca})", ids)
        fases = t.all(f"SELECT tarefa_id, COUNT(*) AS n, SUM(feita) AS feitas FROM eq_fases WHERE tarefa_id IN ({marca}) "
                      "GROUP BY tarefa_id", ids)
    fs = {f["tarefa_id"]: f for f in fases}
    hj = hoje()
    for x in ts:
        p, e, q = pr.get(x["prioridade_id"]), es.get(x["estado_id"]), eqs.get(x["equipa_id"])
        x["prioridade"] = p["nome"] if p else ""
        x["prioridade_cor"] = p["cor"] if p else "#94a3b8"
        x["prioridade_ordem"] = p["ordem"] if p else 0
        x["estado"] = e["nome"] if e else "—"
        x["estado_cor"] = e["cor"] if e else "#94a3b8"
        x["final"] = bool(e and e["final"])
        x["equipa"] = q["nome"] if q else "?"
        x["equipa_cor"] = q["cor"] if q else "#94a3b8"
        x["participantes"] = [r["username"] for r in part if r["tarefa_id"] == x["id"]]
        x["responsavel_nome"] = (ps.get(x["responsavel"] or "") or {}).get("nome") or _nome_membro(x["responsavel"]) or ""
        f = fs.get(x["id"]) or {}
        x["fases_n"], x["fases_feitas"] = f.get("n") or 0, f.get("feitas") or 0
        x["atrasada"] = bool(x["prazo"] and x["prazo"] < hj and not x["final"])
        x["dias"] = (dt.date.fromisoformat(x["prazo"]) - dt.date.today()).days if x["prazo"] else None
    return ts


def _nome_membro(username: str | None) -> str:
    if not username:
        return ""
    with store.tx() as t:
        r = t.one("SELECT nome FROM eq_membros WHERE username = ? AND nome IS NOT NULL", (username,))
    return (r or {}).get("nome") or username


def envolvidos(x: dict) -> set:
    """Usernames responsaveis/participantes (com 'toda a equipa': todos os membros)."""
    out = {x["responsavel"]} if x.get("responsavel") else set()
    out |= set(x.get("participantes") or [])
    if x.get("toda_equipa"):
        with store.tx() as t:
            out |= {r["username"] for r in t.all("SELECT username FROM eq_membros WHERE equipa_id = ?", (x["equipa_id"],))}
    return out


def listar(user, filtros: dict | None = None) -> list[dict]:
    f = filtros or {}
    where, par = ["1=1"], []
    if not ve_todas(user):
        meus = sorted(ids_equipas(user))
        cond = ["t.responsavel = ?", "t.id IN (SELECT tarefa_id FROM eq_participantes WHERE username = ?)"]
        par += [user.username, user.username]
        if meus:
            cond.append(f"t.equipa_id IN ({','.join('?' * len(meus))})")
            par += meus
        where.append("(" + " OR ".join(cond) + ")")
    if f.get("equipa"):
        where.append("t.equipa_id = ?")
        par.append(int(f["equipa"]))
    if f.get("estado"):
        where.append("t.estado_id = ?")
        par.append(int(f["estado"]))
    if f.get("prioridade"):
        where.append("t.prioridade_id = ?")
        par.append(int(f["prioridade"]))
    if f.get("responsavel"):
        where.append("t.responsavel = ?")
        par.append(f["responsavel"])
    if f.get("minhas"):
        where.append("(t.responsavel = ? OR t.id IN (SELECT tarefa_id FROM eq_participantes WHERE username = ?) "
                     "OR (t.toda_equipa = 1 AND t.equipa_id IN (SELECT equipa_id FROM eq_membros WHERE username = ?)))")
        par += [user.username] * 3
    if f.get("q"):
        where.append("(LOWER(t.titulo) LIKE ? OR LOWER(t.descricao) LIKE ?)")
        par += [f"%{f['q'].lower()}%"] * 2
    if f.get("abertas"):
        where.append("t.concluida_em IS NULL")
    with store.tx() as t:
        ts = t.all(f"SELECT t.* FROM eq_tarefas t WHERE {' AND '.join(where)} ORDER BY t.id DESC LIMIT 2000", par)
    ts = _enriquecer(ts)
    if f.get("atrasadas"):
        ts = [x for x in ts if x["atrasada"]]
    return ts


def obter(tid: int) -> dict | None:
    with store.tx() as t:
        x = t.one("SELECT * FROM eq_tarefas WHERE id = ?", (tid,))
        if not x:
            return None
        fases = t.all("SELECT * FROM eq_fases WHERE tarefa_id = ? ORDER BY ordem, id", (tid,))
        hist = t.all("SELECT * FROM eq_historico WHERE tarefa_id = ? ORDER BY id DESC LIMIT 200", (tid,))
        filhas = t.all("SELECT id FROM eq_tarefas WHERE relacionada_id = ? ORDER BY id", (tid,))
        rel = t.one("SELECT id FROM eq_tarefas WHERE id = ?", (x["relacionada_id"],)) if x["relacionada_id"] else None
    x = _enriquecer([x])[0]
    x["fases"], x["historico"] = fases, hist
    rel_ids = [r["id"] for r in filhas] + ([rel["id"]] if rel else [])
    with store.tx() as t:
        rels = t.all(f"SELECT * FROM eq_tarefas WHERE id IN ({','.join('?' * len(rel_ids))})", rel_ids) if rel_ids else []
    rels = {r["id"]: r for r in _enriquecer(rels)}
    x["relacionada"] = rels.get(rel["id"]) if rel else None
    x["filhas"] = [rels[r["id"]] for r in filhas if r["id"] in rels]
    return x


def pode_ver(user, x: dict) -> bool:
    return ve_todas(user) or x["equipa_id"] in ids_equipas(user) or user.username in envolvidos(x)


def pode_editar(user, x: dict | None, equipa_id: int | None = None) -> bool:
    """Criar/editar todos os campos: com equipa.tarefas e membro da equipa (ou equipa.todas); gestores da equipa."""
    if ve_todas(user):
        return True
    eid = x["equipa_id"] if x else equipa_id
    if eid is None:
        return user.can("equipa.tarefas")
    with store.tx() as t:
        m = t.one("SELECT papel FROM eq_membros WHERE equipa_id = ? AND username = ?", (eid, user.username))
    return bool(m) and (m["papel"] == "gestor" or user.can("equipa.tarefas"))


def pode_atualizar(user, x: dict) -> bool:
    """Estado, % feito, fases e comentarios: quem edita, o responsavel e os participantes."""
    return pode_editar(user, x) or user.username in envolvidos(x)


def _hist(t, tid: int, por: str, tipo: str, texto: str) -> None:
    t.insert("eq_historico", {"tarefa_id": tid, "quando": store.now(), "por": por, "tipo": tipo, "texto": texto[:4000]})


def _estado_final(eid: int | None) -> bool:
    return bool(eid) and any(e["id"] == eid and e["final"] for e in estados())


def guardar(f, participantes: list[str], user, tid: int | None = None) -> tuple[int, set]:
    """Cria/edita; devolve (id, usernames que passaram a estar atribuidos)."""
    antigo = obter(tid) if tid else None
    titulo = str(f.get("titulo") or "").strip()[:200]
    if not titulo:
        raise ErroEquipa("Indique a tarefa.")
    try:
        eid = int(f.get("equipa_id") or 0)
    except ValueError:
        eid = 0
    eq = equipa(eid)
    if not eq:
        raise ErroEquipa("Escolha a equipa.")
    if not pode_editar(user, antigo, eid) or (antigo and not pode_editar(user, None, eid)):
        raise ErroEquipa("Sem permissão para criar/editar tarefas nesta equipa.")
    membros = {m["username"] for m in eq["membros"]}
    resp = str(f.get("responsavel") or "").strip() or None
    if resp and resp not in membros and resp not in pessoas():
        raise ErroEquipa("Responsável desconhecido.")
    parts = [p for p in dict.fromkeys(participantes) if p and p != resp and (p in membros or p in pessoas())]
    for k in ("prazo", "inicio"):
        v = str(f.get(k) or "").strip()
        if v and not DATA_RE.match(v):
            raise ErroEquipa("Data inválida.")
    rel = int(f.get("relacionada_id") or 0) or None
    if rel and (rel == tid or not obter(rel)):
        raise ErroEquipa("Tarefa relacionada inválida.")
    ests = estados()
    est = int(f.get("estado_id") or 0) or (antigo["estado_id"] if antigo else ests[0]["id"])
    if not any(e["id"] == est for e in ests):
        est = ests[0]["id"]
    pri = int(f.get("prioridade_id") or 0) or None
    d = {"equipa_id": eid, "titulo": titulo, "descricao": str(f.get("descricao") or "")[:20000],
         "observacoes": str(f.get("observacoes") or "")[:20000], "meta": str(f.get("meta") or "")[:5000],
         "responsavel": resp, "toda_equipa": 1 if f.get("toda_equipa") else 0, "relacionada_id": rel,
         "prioridade_id": pri, "estado_id": est, "inicio": str(f.get("inicio") or "") or None,
         "prazo": str(f.get("prazo") or "") or None, "atualizado_em": store.now()}
    try:
        prog = max(0, min(100, int(f.get("progresso") or 0)))
    except ValueError:
        prog = 0
    final = _estado_final(est)
    with store.tx() as t:
        if tid:
            if not (antigo or {}).get("fases_n"):
                d["progresso"] = 100 if final else prog
            elif final:
                d["progresso"] = 100
            if final and not antigo["concluida_em"]:
                d["concluida_em"] = store.now()
            elif not final:
                d["concluida_em"] = None
            t.update("eq_tarefas", tid, d)
            mud = [k for k in ("titulo", "responsavel", "prazo", "estado_id", "prioridade_id", "equipa_id")
                   if str(antigo.get(k) or "") != str(d.get(k) or "")]
            _hist(t, tid, user.username, "edicao", "Editou: " + (", ".join(mud) if mud else "descrição/notas"))
        else:
            d.update(criado_em=store.now(), criado_por=user.username, progresso=100 if final else prog,
                     concluida_em=store.now() if final else None)
            tid = t.insert("eq_tarefas", d)
            _hist(t, tid, user.username, "criacao", "Criou a tarefa")
        t.run("DELETE FROM eq_participantes WHERE tarefa_id = ?", (tid,))
        for p in parts:
            t.insert("eq_participantes", {"tarefa_id": tid, "username": p})
    novo = obter(tid)
    antes = envolvidos(antigo) if antigo else set()
    return tid, envolvidos(novo) - antes - {user.username}


def apagar(tid: int) -> None:
    with store.tx() as t:
        t.run("UPDATE eq_tarefas SET relacionada_id = NULL WHERE relacionada_id = ?", (tid,))
        for tab in ("eq_participantes", "eq_fases", "eq_historico"):
            t.run(f"DELETE FROM {tab} WHERE tarefa_id = ?", (tid,))
        t.run("DELETE FROM eq_tarefas WHERE id = ?", (tid,))


def _recalcular(t, tid: int) -> None:
    fs = t.all("SELECT feita FROM eq_fases WHERE tarefa_id = ?", (tid,))
    if fs:
        t.run("UPDATE eq_tarefas SET progresso = ?, atualizado_em = ? WHERE id = ?",
              (round(100 * sum(f["feita"] for f in fs) / len(fs)), store.now(), tid))


def mudar_estado(tid: int, estado_id: int, user) -> dict:
    x = obter(tid)
    e = next((e for e in estados() if e["id"] == estado_id), None)
    if not x or not e:
        raise ErroEquipa("Tarefa ou estado inválido.")
    with store.tx() as t:
        d = {"estado_id": estado_id, "atualizado_em": store.now()}
        if e["final"]:
            d.update(progresso=100, concluida_em=x["concluida_em"] or store.now())
        else:
            d["concluida_em"] = None
            if x["progresso"] == 100 and not x["fases_n"]:
                d["progresso"] = 90
        t.update("eq_tarefas", tid, d)
        _hist(t, tid, user.username, "estado", f"Estado: {x['estado']} → {e['nome']}")
    return obter(tid)


def mudar_progresso(tid: int, valor: int, user) -> dict:
    x = obter(tid)
    if not x:
        raise ErroEquipa("Tarefa inválida.")
    if x["fases_n"]:
        raise ErroEquipa("Esta tarefa tem fases: o % feito é calculado pelas fases concluídas.")
    v = max(0, min(100, int(valor)))
    with store.tx() as t:
        t.run("UPDATE eq_tarefas SET progresso = ?, atualizado_em = ? WHERE id = ?", (v, store.now(), tid))
        _hist(t, tid, user.username, "progresso", f"% feito: {x['progresso']}% → {v}%")
    return obter(tid)


def fase(tid: int, acao: str, dados: dict, user) -> dict:
    x = obter(tid)
    if not x:
        raise ErroEquipa("Tarefa inválida.")
    with store.tx() as t:
        if acao == "criar":
            nome = str(dados.get("nome") or "").strip()[:200]
            if not nome:
                raise ErroEquipa("Indique o nome da fase.")
            prazo = str(dados.get("prazo") or "") or None
            if prazo and not DATA_RE.match(prazo):
                raise ErroEquipa("Data inválida.")
            ordem = ((t.one("SELECT MAX(ordem) AS m FROM eq_fases WHERE tarefa_id = ?", (tid,)) or {}).get("m") or 0) + 1
            t.insert("eq_fases", {"tarefa_id": tid, "nome": nome, "ordem": ordem, "feita": 0, "prazo": prazo,
                                  "responsavel": str(dados.get("responsavel") or "") or None})
            _hist(t, tid, user.username, "fase", f"Fase adicionada: {nome}")
        else:
            fid = int(dados.get("fase_id") or 0)
            f = t.one("SELECT * FROM eq_fases WHERE id = ? AND tarefa_id = ?", (fid, tid))
            if not f:
                raise ErroEquipa("Fase inválida.")
            if acao == "alternar":
                feita = 0 if f["feita"] else 1
                t.run("UPDATE eq_fases SET feita = ?, feita_em = ? WHERE id = ?", (feita, store.now() if feita else None, fid))
                _hist(t, tid, user.username, "fase", f"Fase {'concluída' if feita else 'reaberta'}: {f['nome']}")
            elif acao == "apagar":
                t.run("DELETE FROM eq_fases WHERE id = ?", (fid,))
                _hist(t, tid, user.username, "fase", f"Fase removida: {f['nome']}")
            elif acao in ("subir", "descer"):
                todas = t.all("SELECT id, ordem FROM eq_fases WHERE tarefa_id = ? ORDER BY ordem, id", (tid,))
                i = next(i for i, r in enumerate(todas) if r["id"] == fid)
                j = i - 1 if acao == "subir" else i + 1
                if 0 <= j < len(todas):
                    todas[i], todas[j] = todas[j], todas[i]
                    for k, r in enumerate(todas):
                        t.run("UPDATE eq_fases SET ordem = ? WHERE id = ?", (k + 1, r["id"]))
            else:
                raise ErroEquipa("ação inválida")
        _recalcular(t, tid)
    return obter(tid)


def comentar(tid: int, texto: str, user) -> None:
    texto = (texto or "").strip()
    if not texto:
        raise ErroEquipa("Comentário vazio.")
    with store.tx() as t:
        _hist(t, tid, user.username, "comentario", texto[:4000])


# ============================================================================ notificacoes
def _email_de(username: str) -> tuple[str, str, str]:
    """(email, nome, key do sininho ou ''): o email posto na equipa tem prioridade sobre o da ficha do portal."""
    p = pessoas().get(username) or {}
    with store.tx() as t:
        m = t.one("SELECT nome, email FROM eq_membros WHERE username = ? AND email IS NOT NULL AND email <> '' ORDER BY id",
                  (username,))
    m = m or {}
    return (m.get("email") or p.get("email") or "", p.get("nome") or m.get("nome") or username, p.get("key") or "")


def smtp_ativo() -> bool:
    return "smtp" in modulos.ativos() and store.get_setting("smtp_ativo") == "1"


def _fila(dest: list[str], assunto: str, corpo: str, evento: str, por: str = "") -> None:
    with store.tx() as t:
        t.insert("email_queue", {"created_at": store.now(), "tipo": "email", "evento": evento, "regra": "Tarefas de equipa",
                                 "destinatarios": ", ".join(dest), "assunto": assunto[:255], "corpo": corpo,
                                 "status": "PENDENTE", "tentativas": 0, "pedido_por": por})


def _linha(x: dict) -> str:
    p = f" [{x['prioridade']}]" if x["prioridade"] else ""
    prazo = f" · prazo {x['prazo']}" + (" (ATRASADA)" if x["atrasada"] else "") if x["prazo"] else ""
    return f"  #{x['id']} {x['titulo']}{p} · {x['estado']} · {x['progresso']}%{prazo}"


def notificar_atribuicao(tid: int, usernames: set, por: str) -> int:
    """Email (SMTP) e sininho a quem passou a estar atribuido. Devolve quantos emails pos na fila."""
    if not usernames or store.get_setting("equipa_email_atribuicao") == "0":
        return 0
    x = obter(tid)
    base = (store.get_setting("smtp_url_portal") or "").rstrip("/")
    link = f"/equipa/tarefas/{tid}"
    nome_portal = store.get_setting("portal_name") or "Portal"
    n = 0
    for u in sorted(usernames):
        email, nome, key = _email_de(u)
        papel = "responsável" if x["responsavel"] == u else "participante"
        titulo = f"Tarefa atribuída: #{tid} {x['titulo']}"
        texto = (f"Olá {nome},\n\n{por} atribuiu-lhe a tarefa #{tid} ({papel}) na equipa {x['equipa']}.\n\n"
                 f"Tarefa: {x['titulo']}\nPrioridade: {x['prioridade'] or '-'}\nPrazo: {x['prazo'] or '-'}\n"
                 f"Estado: {x['estado']}\n" + (f"\nDescrição:\n{x['descricao']}\n" if x["descricao"] else "")
                 + (f"\nMeta:\n{x['meta']}\n" if x["meta"] else ""))
        if key:
            with store.tx() as t:
                t.insert("notifications", {"user_key": key, "created_at": store.now(), "evento": "equipa.atribuida",
                                           "nivel": "info", "titulo": titulo[:255], "texto": texto[:4000], "link": link,
                                           "lida": 0})
        if email and smtp_ativo():
            _fila([email], titulo, texto + f"\nVer no portal: {base + link if base else link}\n\n--\n{nome_portal} - "
                                           f"Tarefas de equipa (mensagem automática).", "equipa.atribuida", por)
            n += 1
    if n:
        eventos.enviar_ja_se_sem_agente()
    return n


def resumo_diario(par: dict | None = None) -> tuple[str, str]:
    """Tarefa agendada: a cada pessoa das equipas (com email), as tarefas abertas das suas equipas e as suas."""
    if not smtp_ativo():
        return "aviso", "SMTP desligado (módulo SMTP inativo ou envio desligado): nenhum email enviado."
    so_dias_uteis = str((par or {}).get("dias_uteis", "1")) == "1"
    if so_dias_uteis and dt.date.today().isoweekday() > 5:
        return "sucesso", "Fim de semana: sem resumo."
    with store.tx() as t:
        ts = t.all("SELECT * FROM eq_tarefas WHERE concluida_em IS NULL ORDER BY prazo IS NULL, prazo, id")
        ms = t.all("SELECT m.* FROM eq_membros m JOIN eq_equipas e ON e.id = m.equipa_id WHERE e.email_diario = 1")
    ts = _enriquecer(ts)
    base = (store.get_setting("smtp_url_portal") or "").rstrip("/")
    nome_portal = store.get_setting("portal_name") or "Portal"
    users = {m["username"] for m in ms}
    enviados, sem_email = 0, []
    for u in sorted(users):
        email, nome, _ = _email_de(u)
        if not email:
            sem_email.append(u)
            continue
        eqs = {m["equipa_id"] for m in ms if m["username"] == u}
        minhas = [x for x in ts if u in envolvidos(x)]
        da_equipa = [x for x in ts if x["equipa_id"] in eqs and x not in minhas]
        if not minhas and not da_equipa:
            continue
        atras = sum(1 for x in minhas if x["atrasada"])
        partes = [f"Olá {nome},", "", f"Tarefas em aberto a {hoje()}.", ""]
        partes += [f"AS SUAS TAREFAS ({len(minhas)}" + (f", {atras} atrasada(s)" if atras else "") + ")"]
        partes += [_linha(x) for x in minhas] or ["  (nenhuma)"]
        for eid in sorted(eqs):
            lst = [x for x in da_equipa if x["equipa_id"] == eid]
            if lst:
                partes += ["", f"EQUIPA {lst[0]['equipa'].upper()} ({len(lst)})"] + [_linha(x) for x in lst]
        partes += ["", f"Ver no portal: {base}/equipa/" if base else "", "", "--",
                   f"{nome_portal} - Tarefas de equipa (resumo diário automático)."]
        _fila([email], f"Tarefas de equipa: {len(minhas)} suas" + (f", {atras} atrasada(s)" if atras else ""),
              "\n".join(partes), "equipa.resumo")
        enviados += 1
    if enviados:
        eventos.enviar_ja_se_sem_agente()
    msg = f"{enviados} email(s) de resumo na fila."
    if sem_email:
        msg += f" Sem email: {', '.join(sem_email[:10])}" + ("…" if len(sem_email) > 10 else "") + "."
    return ("aviso" if sem_email and not enviados else "sucesso"), msg


# ============================================================================ dashboard e graficos
def dados_dashboard(user, equipa_id: int | None) -> dict:
    ts = listar(user, {"equipa": equipa_id} if equipa_id else {})
    abertas = sorted([x for x in ts if not x["final"]], key=lambda x: (x["prazo"] or "9999", -x["prioridade_ordem"]))
    feitas = sorted([x for x in ts if x["final"]], key=lambda x: x["concluida_em"] or "", reverse=True)
    minhas = [x for x in abertas if user.username in envolvidos(x)]
    lim = (dt.date.today() + dt.timedelta(days=7)).isoformat()
    kpi = {"abertas": len(abertas), "feitas": len(feitas), "atrasadas": sum(1 for x in abertas if x["atrasada"]),
           "semana": sum(1 for x in abertas if x["prazo"] and hoje() <= x["prazo"] <= lim),
           "minhas": len(minhas), "total": len(ts)}
    return {"tarefas": ts, "abertas": abertas, "feitas": feitas[:15], "minhas": minhas, "kpi": kpi}


def dados_graficos(user, equipa_id: int | None, semanas: int = 12) -> dict:
    ts = listar(user, {"equipa": equipa_id} if equipa_id else {})
    por_estado, por_prio, por_resp = {}, {}, {}
    for x in ts:
        por_estado.setdefault(x["estado"], {"valor": 0, "cor": x["estado_cor"]})["valor"] += 1
        if not x["final"]:
            k = x["prioridade"] or "Sem prioridade"
            por_prio.setdefault(k, {"valor": 0, "cor": x["prioridade_cor"]})["valor"] += 1
        r = por_resp.setdefault(x["responsavel_nome"] or "(sem responsável)", {"feitas": 0, "abertas": 0, "atrasadas": 0})
        r["feitas" if x["final"] else "abertas"] += 1
        if x["atrasada"]:
            r["atrasadas"] += 1
    hj = dt.date.today()
    seg = hj - dt.timedelta(days=hj.weekday())
    semanas_l = [seg - dt.timedelta(weeks=i) for i in range(semanas - 1, -1, -1)]
    criadas, concluidas = [0] * semanas, [0] * semanas
    for x in ts:
        for campo, lst in (("criado_em", criadas), ("concluida_em", concluidas)):
            v = x.get(campo)
            if v:
                d = dt.date.fromisoformat(v[:10])
                i = (d - semanas_l[0]).days // 7
                if 0 <= i < semanas:
                    lst[i] += 1
    return {"estado": [{"nome": k, **v} for k, v in por_estado.items()],
            "prioridade": [{"nome": k, **v} for k, v in por_prio.items()],
            "responsavel": sorted(({"nome": k, **v} for k, v in por_resp.items()), key=lambda r: -(r["abertas"] + r["feitas"])),
            "semanas": [s.isoformat() for s in semanas_l], "criadas": criadas, "concluidas": concluidas,
            "total": len(ts), "feitas": sum(1 for x in ts if x["final"]), "atrasadas": sum(1 for x in ts if x["atrasada"])}
