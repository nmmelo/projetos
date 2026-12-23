"""Rotas do modulo Licencas."""
import datetime as dt

from flask import abort, flash, g, redirect, render_template, request, url_for

from ... import auth, licencas as lic
from . import bp, MODULO

ADMIN = "licencas.admin"


def _licenca(lid: int) -> dict:
    x = lic.licenca(lid)
    if not x:
        abort(404)
    return x


def _contratos() -> list[dict]:
    """Contratos que o utilizador ve (so com o modulo Contratos ativo)."""
    if not lic.contratos_ativo():
        return []
    from ... import contratos as ct
    return [{"id": c["id"], "titulo": c["titulo"], "estado": c["estado"], "empresa": c["empresa"]}
            for c in ct.contratos(g.user)]


def _servidores_form() -> list[dict]:
    hs, qs, ns = (request.form.getlist(k) for k in ("s_hostname", "s_quantidade", "s_notas"))
    return [{"hostname": h, "quantidade": qs[i] if i < len(qs) else "", "notas": ns[i] if i < len(ns) else ""}
            for i, h in enumerate(hs)]


@bp.route("/")
@auth.login_required
def index():
    return redirect(url_for("licencas.lista"))


@bp.route("/lista")
@auth.requires(MODULO.acesso)
def lista():
    f = {"q": (request.args.get("q") or "").strip(), "estado": request.args.get("estado", "ativa"),
         "contrato": request.args.get("contrato", type=int) or None, "host": (request.args.get("host") or "").strip(),
         "grupo": request.args.get("grupo", type=int) or None}
    if f["estado"] == "todas":
        f["estado"] = None
    ls = lic.licencas(f)
    gs = lic.grupos()
    todas = lic.licencas()
    agrupada = bool(gs) and request.args.get("ver") != "lista" and not f["grupo"]
    kpi = lic.resumo(lic.licencas({"grupo": f["grupo"]}) if f["grupo"] else todas)
    n = {"geral": len(todas), "sem": sum(1 for x in todas if not x.get("grupo_id")), **{x["id"]: x["n"] for x in gs}}
    return render_template("licencas/lista.html", ls=ls, f=f, kpi=kpi, grupos=gs, n=n,
                           blocos=lic.agrupar(ls) if agrupada else [{"id": None, "nome": None, "cor": None, "licencas": ls}],
                           agrupada=agrupada, contratos=_contratos(), pode=lic.pode_gerir(g.user), avisos=lic.avisos(ls))


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:lid>/editar", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def form(lid=None):
    if not lic.pode_gerir(g.user):
        abort(403)
    x = _licenca(lid) if lid else None
    if request.method == "POST":
        try:
            novo = lic.guardar(request.form, _servidores_form(), g.user.username, lid)
            flash("Licença guardada.", "ok")
            return redirect(url_for("licencas.detalhe", lid=novo))
        except lic.ErroLicencas as exc:
            flash(str(exc), "error")
            x = {**(x or {}), **request.form.to_dict(), "servidores": _servidores_form()}
            try:
                x["contrato_id"] = int(x.get("contrato_id") or 0) or None
            except (TypeError, ValueError):
                x["contrato_id"] = None
    base = x or {"tipo": "perpetua", "metrica": "processadores", "estado": "ativa", "responsavel": g.user.username,
                 "contrato_id": request.args.get("contrato", type=int), "grupo_id": request.args.get("grupo", type=int),
                 "servidores": []}
    return render_template("licencas/form.html", x=base, contratos=_contratos(), pessoas=lic.pessoas(),
                           hosts=lic.hostnames_conhecidos(), TIPOS=lic.TIPOS, METRICAS=lic.METRICAS, ESTADOS=lic.ESTADOS,
                           com_contratos=lic.contratos_ativo(), grupos=lic.grupos())


@bp.route("/<int:lid>", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def detalhe(lid):
    x = _licenca(lid)
    pode = lic.pode_gerir(g.user)
    if request.method == "POST":
        if not pode or request.form.get("acao") != "apagar":
            abort(403)
        lic.apagar(lid)
        flash(f"Licença \"{x['nome']}\" apagada.", "ok")
        return redirect(url_for("licencas.lista"))
    ver_contrato = False
    if x["contrato_id"] and lic.contratos_ativo():
        from ... import contratos as ct
        c = ct.contrato(x["contrato_id"])
        ver_contrato = bool(c and ct.pode_ver(g.user, c))
    return render_template("licencas/detalhe.html", x=x, pode=pode, ver_contrato=ver_contrato,
                           avisos=lic.avisos([x]), custo=lic.custo_contrato(x["contrato_id"]) if ver_contrato else None)


@bp.route("/calendario")
@auth.requires(MODULO.acesso)
def calendario():
    ano = request.args.get("ano", type=int) or dt.date.today().year
    return render_template("licencas/calendario.html", d=lic.calendario(ano), pode=lic.pode_gerir(g.user),
                           hoje=dt.date.today())


@bp.route("/servidores")
@auth.requires(MODULO.acesso)
def servidores():
    q = (request.args.get("q") or "").strip().lower()
    gsel = request.args.get("grupo", type=int) or None
    todos = lic.por_servidor()
    hs = lic.por_servidor(gsel) if gsel else todos
    if q:
        hs = [h for h in hs if q in h["hostname"].lower() or any(q in (x["nome"] or "").lower() for x in h["licencas"])]
    n = {"geral": len(todos)}                     # n.º de servidores com licencas de cada grupo
    for h in todos:
        for k in {x["grupo_id"] or "sem" for x in h["licencas"]}:
            n[k] = n.get(k, 0) + 1
    return render_template("licencas/servidores.html", hs=hs, q=q, gsel=gsel, grupos=lic.grupos(), n=n,
                           pode=lic.pode_gerir(g.user))


@bp.route("/definicoes", methods=["GET", "POST"])
@auth.requires(ADMIN)
def definicoes():
    if request.method == "POST":
        acao, ancora = request.form.get("acao", "alertas"), "alertas"
        try:
            if acao == "grupo":
                lic.guardar_grupo(request.form, request.form.get("id", type=int))
                flash("Grupo guardado.", "ok")
                ancora = "grupos"
            elif acao == "apagar_grupo":
                n = lic.apagar_grupo(request.form.get("id", type=int))
                flash(f"Grupo apagado ({n} licença(s) ficaram sem grupo).", "ok")
                ancora = "grupos"
            else:
                lic.guardar_alertas(request.form)
                flash("Alertas guardados.", "ok")
        except lic.ErroLicencas as exc:
            flash(str(exc), "error")
            ancora = "grupos"
        return redirect(url_for("licencas.definicoes", _anchor=ancora))
    from ... import agendamento, equipa
    return render_template("licencas/definicoes.html", a=lic.config_alertas(), pode=lic.pode_gerir(g.user),
                           proximos=lic.proximos_avisos(), grupos=lic.grupos(),
                           smtp=equipa.smtp_ativo(), agenda=agendamento.obter("licencas.validade"))
