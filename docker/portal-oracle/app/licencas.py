"""Modulo Licencas: licencas de software (nome, descricao, fabricante, tipo, metrica e quantidade), datas de validade
(da licenca e do suporte/manutencao), servidores onde estao instaladas (hostname e quantidade em cada um), ligacao
opcional a um contrato do modulo Contratos e avisos de validade (tarefa agendada).

Conceitos:
  - Licenca: quantidade comprada numa metrica (utilizadores, processadores, cores, servidores...). Sem data de fim
    = perpetua. O suporte/manutencao pode ter uma data de fim propria (ex. licenca perpetua com suporte anual).
  - Servidores: hostname e quantidade usada em cada um; a soma e comparada com a quantidade da licenca
    ("excedida" quando passa).
  - Contrato: opcional; so com o modulo Contratos ativo (lista dos contratos que o utilizador ve).
"""
import datetime as dt
import json
import re

from . import eventos, modulos, store


class ErroLicencas(Exception):
    pass


DATA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
USER_RE = re.compile(r"^[\w.@\\-]{1,64}$")
COR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

TIPOS = {"perpetua": "Perpétua", "subscricao": "Subscrição", "suporte": "Suporte / manutenção",
         "termo": "Por período (termo)", "oem": "OEM / incluída no equipamento", "outro": "Outro"}
METRICAS = {"utilizadores": "Utilizadores", "nup": "Named User Plus (NUP)", "processadores": "Processadores",
            "cores": "Cores", "servidores": "Servidores", "instancias": "Instâncias", "dispositivos": "Dispositivos",
            "postos": "Postos de trabalho", "unidades": "Unidades", "outra": "Outra"}
ESTADOS = {"ativa": "Ativa", "terminada": "Terminada"}
ALERTAS_PADRAO = {"dias": [90, 60, 30, 7], "responsavel": True, "emails": "", "portal": True, "email": True,
                  "suporte": True}


def hoje() -> dt.date:
    return dt.date.today()


def _json(v, padrao):
    try:
        return json.loads(v) if v else padrao
    except (TypeError, ValueError):
        return padrao


def _data(v, nome: str) -> str | None:
    s = str(v or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)          # 31/12/2027
    if m:
        s = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    if not DATA_RE.match(s):
        raise ErroLicencas(f"{nome}: data inválida (use aaaa-mm-dd).")
    try:
        dt.date.fromisoformat(s)
    except ValueError:
        raise ErroLicencas(f"{nome}: data inválida.") from None
    return s


def _qtd(v, nome: str = "Quantidade") -> int | None:
    s = str(v or "").strip().replace(" ", "")
    if not s:
        return None
    try:
        n = int(float(s.replace(",", ".")))
    except ValueError:
        raise ErroLicencas(f"{nome}: número inválido.") from None
    if n < 0 or n > 10_000_000:
        raise ErroLicencas(f"{nome}: fora dos limites.")
    return n


def _dias(d: str | None) -> int | None:
    return (dt.date.fromisoformat(d) - hoje()).days if d else None


def pessoas() -> dict:
    from . import equipa
    return equipa.pessoas()


def contratos_ativo() -> bool:
    return "contratos" in modulos.ativos()


# ============================================================================ permissoes
def pode_gerir(user) -> bool:
    return bool(user.total or user.can("licencas.gerir") or user.can("licencas.admin"))


# ============================================================================ leitura
def _contratos_map() -> dict:
    try:
        with store.tx() as t:
            return {c["id"]: c for c in t.all("SELECT id, titulo, estado FROM ct_contratos")}
    except Exception:  # noqa: BLE001  (tabela inexistente numa BD antiga)
        return {}


def _enriquecer(ls: list[dict], cfg: dict | None = None) -> list[dict]:
    if not ls:
        return ls
    cfg = cfg or config_alertas()
    maior = max(cfg["dias"] or [30])
    ids = [x["id"] for x in ls]
    marca = ",".join("?" * len(ids))
    with store.tx() as t:
        ss = t.all(f"SELECT * FROM lic_servidores WHERE licenca_id IN ({marca}) ORDER BY hostname", ids)
    por = {}
    for s in ss:
        por.setdefault(s["licenca_id"], []).append(s)
    cts = _contratos_map()
    gs = {gr["id"]: gr for gr in grupos()}
    ps = pessoas()
    for x in ls:
        gr = gs.get(x.get("grupo_id"))
        x["grupo"] = gr["nome"] if gr else None
        x["grupo_cor"] = (gr or {}).get("cor") or "#64748b"
        x["grupo_ordem"] = (gr["ordem"], gr["nome"].lower()) if gr else (10 ** 6, "")
        x["servidores"] = por.get(x["id"], [])
        x["em_uso"] = sum(s["quantidade"] or 0 for s in x["servidores"])
        x["livres"] = None if x["quantidade"] is None else x["quantidade"] - x["em_uso"]
        x["excedida"] = x["livres"] is not None and x["livres"] < 0
        x["tipo_txt"] = TIPOS.get(x["tipo"], x["tipo"] or "—")
        x["metrica_txt"] = x["metrica_outra"] if x["metrica"] == "outra" and x["metrica_outra"] else \
            METRICAS.get(x["metrica"], x["metrica"] or "")
        c = cts.get(x["contrato_id"])
        x["contrato"] = c["titulo"] if c else None
        x["responsavel_nome"] = (ps.get(x["responsavel"]) or {}).get("nome") or x["responsavel"] or ""
        x["dias"] = _dias(x["data_fim"])
        x["dias_suporte"] = _dias(x["suporte_fim"])
        # situacao da validade (a licenca e, se configurado, o suporte)
        sit = "ok"
        if x["estado"] != "ativa":
            sit = "terminada"
        else:
            for d in (x["dias"], x["dias_suporte"] if cfg.get("suporte", True) else None):
                if d is None:
                    continue
                if d < 0:
                    sit = "expirada"
                elif d <= maior and sit != "expirada":
                    sit = "a_expirar"
        x["situacao"] = sit
    return ls


def licencas(filtros: dict | None = None) -> list[dict]:
    f = filtros or {}
    with store.tx() as t:
        ls = t.all("SELECT * FROM lic_licencas ORDER BY nome")
    if f.get("contrato"):
        ls = [x for x in ls if x["contrato_id"] == f["contrato"]]
    if f.get("grupo") == -1:
        ls = [x for x in ls if not x.get("grupo_id")]
    elif f.get("grupo"):
        ls = [x for x in ls if x.get("grupo_id") == f["grupo"]]
    ls = _enriquecer(ls)
    est = f.get("estado")
    if est == "ativa":
        ls = [x for x in ls if x["estado"] == "ativa"]
    elif est in ("a_expirar", "expirada"):
        ls = [x for x in ls if x["situacao"] == est]
    elif est == "excedida":
        ls = [x for x in ls if x["excedida"] and x["estado"] == "ativa"]
    elif est == "terminada":
        ls = [x for x in ls if x["estado"] == "terminada"]
    if f.get("host"):
        h = f["host"].lower()
        ls = [x for x in ls if any(s["hostname"].lower() == h for s in x["servidores"])]
    if f.get("q"):
        q = f["q"].lower()
        ls = [x for x in ls if q in " ".join(str(v or "") for v in (
            x["nome"], x["descricao"], x["fabricante"], x["versao"], x["referencia"], x["contrato"], x["grupo"],
            " ".join(s["hostname"] for s in x["servidores"]))).lower()]
    return ls


def licenca(lid: int) -> dict | None:
    with store.tx() as t:
        x = t.one("SELECT * FROM lic_licencas WHERE id = ?", (lid,))
    return _enriquecer([x])[0] if x else None


def do_contrato(cid: int) -> list[dict]:
    """Licencas ligadas a um contrato (para a pagina do contrato)."""
    with store.tx() as t:
        ls = t.all("SELECT * FROM lic_licencas WHERE contrato_id = ? ORDER BY nome", (cid,))
    return _enriquecer(ls)


def resumo(ls: list[dict]) -> dict:
    at = [x for x in ls if x["estado"] == "ativa"]
    return {"ativas": len(at), "a_expirar": sum(1 for x in at if x["situacao"] == "a_expirar"),
            "expiradas": sum(1 for x in at if x["situacao"] == "expirada"),
            "excedidas": sum(1 for x in at if x["excedida"]),
            "servidores": len({s["hostname"].lower() for x in at for s in x["servidores"]})}


def por_servidor(grupo: int | None = None) -> list[dict]:
    """hostname -> licencas instaladas (ativas e terminadas, estas marcadas); so as de um grupo (-1 = sem grupo)."""
    out = {}
    for x in licencas({"grupo": grupo}):
        for s in x["servidores"]:
            k = s["hostname"].lower()
            h = out.setdefault(k, {"hostname": s["hostname"], "licencas": [], "alertas": 0})
            h["licencas"].append({"id": x["id"], "nome": x["nome"], "fabricante": x["fabricante"], "grupo": x["grupo"],
                                  "grupo_cor": x["grupo_cor"], "grupo_id": x.get("grupo_id"),
                                  "quantidade": s["quantidade"],
                                  "metrica": x["metrica_txt"], "notas": s["notas"], "situacao": x["situacao"],
                                  "data_fim": x["data_fim"], "dias": x["dias"], "estado": x["estado"]})
            h["alertas"] += x["situacao"] in ("a_expirar", "expirada")
    return sorted(out.values(), key=lambda h: h["hostname"].lower())


def hostnames_conhecidos() -> list[str]:
    """Sugestoes para o campo hostname: servidores ja usados e os clientes do modulo Clientes."""
    nomes = set()
    with store.tx() as t:
        nomes |= {r["hostname"] for r in t.all("SELECT DISTINCT hostname FROM lic_servidores")}
        try:
            nomes |= {r["nome"] for r in t.all("SELECT nome FROM clientes")}
        except Exception:  # noqa: BLE001
            pass
    return sorted((n for n in nomes if n), key=str.lower)


def calendario(ano: int) -> dict:
    """Licencas (e suportes) que terminam em cada mes do ano."""
    meses = [{"mes": m, "itens": []} for m in range(1, 13)]
    for x in licencas():
        for qual, fim in (("licenca", x["data_fim"]), ("suporte", x["suporte_fim"])):
            if fim and fim[:4] == str(ano):
                meses[int(fim[5:7]) - 1]["itens"].append({
                    "id": x["id"], "nome": x["nome"], "fabricante": x["fabricante"], "qual": qual, "fim": fim,
                    "dias": _dias(fim), "situacao": x["situacao"] if x["estado"] == "ativa" else "terminada",
                    "quantidade": x["quantidade"], "metrica": x["metrica_txt"], "contrato": x["contrato"],
                    "servidores": [s["hostname"] for s in x["servidores"]]})
    for m in meses:
        m["itens"].sort(key=lambda i: i["fim"])
    return {"ano": ano, "meses": meses, "total": sum(len(m["itens"]) for m in meses)}


def proximos_avisos(limite: int = 40) -> list[dict]:
    """Quando vai avisar: para cada licenca ativa e cada marco, a data do aviso (a partir de hoje)."""
    cfg = config_alertas()
    h = hoje()
    out = []
    for x in licencas({"estado": "ativa"}):
        for qual, fim in (("licenca", x["data_fim"]), ("suporte", x["suporte_fim"] if cfg.get("suporte", True) else None)):
            if not fim:
                continue
            f = dt.date.fromisoformat(fim)
            for m in sorted(cfg["dias"], reverse=True) + [0]:
                quando = f - dt.timedelta(days=m)
                if quando >= h:
                    out.append({"id": x["id"], "nome": x["nome"], "qual": qual, "fim": fim, "marco": m,
                                "quando": quando.isoformat(), "dias": (quando - h).days})
                    break
    out.sort(key=lambda a: a["quando"])
    return out[:limite]


def custo_contrato(cid: int | None) -> dict | None:
    """Custo do contrato ligado (o custo fica no contrato): ano atual / ultimo ano com valor."""
    if not cid or not contratos_ativo():
        return None
    from . import contratos as ct
    c = ct.contrato(cid)
    if not c:
        return None
    hc = ct.historico_custos(c)
    if not hc["linhas"]:
        return {"linhas": [], "atual": None, "estimativa": None}
    ano = hoje().year
    atual = next((x for x in hc["linhas"] if x["ano"] == ano), None) or hc["linhas"][-1]
    return {"linhas": hc["linhas"], "atual": atual, "estimativa": hc["estimativa"]}


# ============================================================================ grupos
def grupos() -> list[dict]:
    with store.tx() as t:
        gs = t.all("SELECT * FROM lic_grupos ORDER BY ordem, nome")
        n = {r["grupo_id"]: r["n"] for r in t.all(
            "SELECT grupo_id, COUNT(*) AS n FROM lic_licencas WHERE grupo_id IS NOT NULL GROUP BY grupo_id")}
    for gr in gs:
        gr["n"] = n.get(gr["id"], 0)
    return gs


def guardar_grupo(f, gid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:100]
    if not nome:
        raise ErroLicencas("Indique o nome do grupo.")
    cor = str(f.get("cor") or "").strip()
    try:
        ordem = int(f.get("ordem") or 0)
    except ValueError:
        ordem = 0
    d = {"nome": nome, "descricao": str(f.get("descricao") or "").strip()[:500],
         "cor": cor if COR_RE.match(cor) else None, "ordem": ordem}
    with store.tx() as t:
        if any(gr["nome"].lower() == nome.lower() and gr["id"] != gid for gr in t.all("SELECT id, nome FROM lic_grupos")):
            raise ErroLicencas("Já existe um grupo com esse nome.")
        if gid:
            t.update("lic_grupos", gid, d)
            return gid
        return t.insert("lic_grupos", d)


def apagar_grupo(gid: int) -> int:
    """Apaga o grupo; as licencas desse grupo ficam sem grupo. Devolve quantas eram."""
    with store.tx() as t:
        n = len(t.all("SELECT id FROM lic_licencas WHERE grupo_id = ?", (gid,)))
        t.run("UPDATE lic_licencas SET grupo_id = NULL WHERE grupo_id = ?", (gid,))
        t.run("DELETE FROM lic_grupos WHERE id = ?", (gid,))
    return n


def agrupar(ls: list[dict]) -> list[dict]:
    """Lista de licencas -> [{nome, cor, licencas}] pela ordem dos grupos (sem grupo no fim)."""
    out = {}
    for x in sorted(ls, key=lambda x: x["grupo_ordem"]):
        k = x.get("grupo_id") or 0
        out.setdefault(k, {"id": k, "nome": x["grupo"] or "Sem grupo", "cor": x["grupo_cor"] if k else None,
                           "licencas": []})["licencas"].append(x)
    return list(out.values())


# ============================================================================ escrita
def guardar(f, servidores: list[dict], por: str, lid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:200]
    if not nome:
        raise ErroLicencas("Indique o nome da licença.")
    tipo = f.get("tipo") if f.get("tipo") in TIPOS else "outro"
    metrica = f.get("metrica") if f.get("metrica") in METRICAS else "unidades"
    ini, fim = _data(f.get("data_inicio"), "Início"), _data(f.get("data_fim"), "Fim da validade")
    if ini and fim and fim < ini:
        raise ErroLicencas("O fim da validade é anterior ao início.")
    sup = _data(f.get("suporte_fim"), "Fim do suporte")
    cid = None
    try:
        cid = int(f.get("contrato_id") or 0) or None
    except (TypeError, ValueError):
        cid = None
    if cid and cid not in _contratos_map():
        raise ErroLicencas("Contrato inválido.")
    try:
        gid = int(f.get("grupo_id") or 0) or None
    except (TypeError, ValueError):
        gid = None
    if gid and not any(gr["id"] == gid for gr in grupos()):
        raise ErroLicencas("Grupo inválido.")
    resp = str(f.get("responsavel") or "").strip()
    ss, vistos = [], set()
    for s in servidores:
        h = str(s.get("hostname") or "").strip()
        if not h:
            continue
        if not HOST_RE.match(h):
            raise ErroLicencas(f"Hostname inválido: {h[:60]}")
        if h.lower() in vistos:
            raise ErroLicencas(f"Hostname repetido: {h}")
        vistos.add(h.lower())
        ss.append({"hostname": h, "quantidade": _qtd(s.get("quantidade"), f"Quantidade em {h}") or 0,
                   "notas": str(s.get("notas") or "").strip()[:300]})
    d = {"nome": nome, "descricao": str(f.get("descricao") or "").strip()[:4000],
         "fabricante": str(f.get("fabricante") or "").strip()[:150], "versao": str(f.get("versao") or "").strip()[:60],
         "tipo": tipo, "metrica": metrica,
         "metrica_outra": str(f.get("metrica_outra") or "").strip()[:60] if metrica == "outra" else "",
         "quantidade": _qtd(f.get("quantidade")), "referencia": str(f.get("referencia") or "").strip()[:150],
         "contrato_id": cid, "grupo_id": gid, "data_inicio": ini, "data_fim": fim, "suporte_fim": sup,
         "responsavel": resp if USER_RE.match(resp) else None,
         "estado": f.get("estado") if f.get("estado") in ESTADOS else "ativa",
         "notas": str(f.get("notas") or "").strip()[:4000], "atualizado_em": store.now()}
    with store.tx() as t:
        if lid:
            t.update("lic_licencas", lid, d)
            t.run("DELETE FROM lic_servidores WHERE licenca_id = ?", (lid,))
        else:
            lid = t.insert("lic_licencas", {**d, "criado_em": store.now(), "criado_por": por})
        for s in ss:
            t.insert("lic_servidores", {"licenca_id": lid, **s})
    return lid


def apagar(lid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM lic_servidores WHERE licenca_id = ?", (lid,))
        t.run("DELETE FROM lic_alertas WHERE licenca_id = ?", (lid,))
        t.run("DELETE FROM lic_licencas WHERE id = ?", (lid,))


# ============================================================================ alertas
def config_alertas() -> dict:
    return {**ALERTAS_PADRAO, **_json(store.get_setting("licencas_alertas"), {})}


def guardar_alertas(f) -> None:
    dias = sorted({int(x) for x in re.findall(r"\d+", str(f.get("dias") or "")) if 0 < int(x) <= 999}, reverse=True)
    emails = ", ".join(e.strip() for e in re.split(r"[,;\s]+", str(f.get("emails") or "")) if "@" in e)
    store.save_settings({"licencas_alertas": json.dumps({
        "dias": dias or ALERTAS_PADRAO["dias"], "emails": emails,
        **{k: bool(f.get(k)) for k in ("responsavel", "portal", "email", "suporte")}})})


def avisos(ls: list[dict], cfg: dict | None = None) -> list[dict]:
    """Licencas ativas com a validade (ou o suporte) a terminar dentro do maior prazo, ou ja terminada."""
    cfg = cfg or config_alertas()
    maior = max(cfg["dias"] or [30])
    out = []
    for x in ls:
        if x["estado"] != "ativa":
            continue
        for qual, fim, d in (("licenca", x["data_fim"], x["dias"]),
                             ("suporte", x["suporte_fim"], x["dias_suporte"] if cfg.get("suporte", True) else None)):
            if d is None or d > maior:
                continue
            o = "Validade" if qual == "licenca" else "Suporte"
            if d < 0:
                out.append({"nivel": "erro", "tipo": "expirado", "qual": qual, "licenca": x, "fim": fim, "dias": d,
                            "marco": fim, "texto": f"{o} terminou há {-d} dia(s)"})
            else:
                marco = min((m for m in cfg["dias"] if d <= m), default=maior)
                out.append({"nivel": "erro" if d <= 7 else "aviso", "tipo": "a_expirar", "qual": qual, "licenca": x,
                            "fim": fim, "dias": d, "marco": f"{fim}:{marco}",
                            "texto": f"{o} termina em {d} dia(s)" if d else f"{o} termina hoje"})
    out.sort(key=lambda a: a["dias"])
    return out


def _avisar(usernames: list[str], extra: list[str], cfg: dict, titulo: str, texto: str, link: str) -> int:
    ps = pessoas()
    smtp_on = "smtp" in modulos.ativos() and store.get_setting("smtp_ativo") == "1"
    emails = list(dict.fromkeys([ps[u]["email"].lower() for u in usernames if u in ps and ps[u]["email"]] +
                                [e.lower() for e in extra]))
    n = 0
    with store.tx() as t:
        if cfg.get("portal", True):
            for u in usernames:
                if u in ps:
                    t.insert("notifications", {"user_key": ps[u]["key"], "created_at": store.now(),
                                               "evento": "licencas.validade", "nivel": "aviso", "titulo": titulo[:255],
                                               "texto": texto[:4000], "link": link[:255], "lida": 0})
                    n += 1
        if cfg.get("email", True) and smtp_on and emails:
            t.insert("email_queue", {"created_at": store.now(), "tipo": "email", "evento": "licencas.validade",
                                     "regra": "Licenças (Definições → Alertas)", "destinatarios": ", ".join(emails),
                                     "assunto": titulo[:255], "corpo": eventos.corpo_email(titulo, texto, link),
                                     "status": "PENDENTE", "tentativas": 0, "pedido_por": ""})
            n += len(emails)
    if cfg.get("email", True) and smtp_on and emails:
        eventos.enviar_ja_se_sem_agente()
    return n


def verificar_validade(par: dict | None = None) -> tuple[str, str]:
    """Tarefa agendada: um aviso por licenca, por marco (ex. 90, 60, 30 e 7 dias) e quando termina."""
    cfg = config_alertas()
    ls = licencas()
    av = avisos(ls, cfg)
    extra = [e.strip() for e in (cfg.get("emails") or "").split(",") if "@" in e]
    enviados = 0
    with store.tx() as t:
        ja = {(a["licenca_id"], a["tipo"], a["marco"]) for a in t.all("SELECT licenca_id, tipo, marco FROM lic_alertas")}
    for a in av:
        x = a["licenca"]
        marco = f"{a['qual']}:{a['marco']}"
        if (x["id"], a["tipo"], marco) in ja:
            continue
        link = f"/licencas/{x['id']}"
        titulo = f"Licença \"{x['nome']}\": {a['texto']}"
        texto = "\n".join(v for v in (
            f"Licença: {x['nome']}" + (f" ({x['fabricante']})" if x["fabricante"] else ""),
            f"Quantidade: {x['quantidade'] if x['quantidade'] is not None else '—'} {x['metrica_txt']}".rstrip(),
            f"Contrato: {x['contrato']}" if x["contrato"] else "",
            "Servidores: " + ", ".join(s["hostname"] for s in x["servidores"]) if x["servidores"] else "",
            f"Responsável: {x['responsavel_nome'] or '—'}",
            f"{'Fim da validade' if a['qual'] == 'licenca' else 'Fim do suporte'}: {a['fim']}", a["texto"]) if v)
        users = [x["responsavel"]] if cfg.get("responsavel") and x["responsavel"] else []
        enviados += _avisar(users, extra, cfg, titulo, texto, link)
        eventos.emitir("licencas.validade", a["tipo"], titulo, texto, link)
        with store.tx() as t:
            t.insert("lic_alertas", {"licenca_id": x["id"], "tipo": a["tipo"], "marco": marco, "enviado_em": store.now()})
    with store.tx() as t:
        t.run("DELETE FROM lic_alertas WHERE enviado_em < ?", (store.ago(days=800),))
    exc = sum(1 for x in ls if x["estado"] == "ativa" and x["excedida"])
    msg = f"{len(ls)} licença(s), {len(av)} aviso(s) em aberto, {enviados} notificação(ões)/email(s) enviados."
    if exc:
        return "aviso", msg + f" {exc} licença(s) com mais instalações do que a quantidade."
    return "sucesso", msg
