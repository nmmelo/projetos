"""Rotas do modulo Tarefas de equipa."""
import datetime as dt

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from ... import auth, equipa as eq, ldap_auth, store
from . import bp, MODULO


def _eid():
    return request.args.get("e", type=int) or None


def _filtros_equipas():
    return eq.equipas(g.user)


def _tarefa(tid: int) -> dict:
    x = eq.obter(tid)
    if not x or not eq.pode_ver(g.user, x):
        abort(404)
    return x


def _json_erro(exc, status=400):
    return jsonify(ok=False, erro=str(exc)), status


# ============================================================================ dashboard
@bp.route("/")
@auth.login_required
def index():
    return redirect(url_for("equipa.dashboard"))


@bp.route("/dashboard")
@auth.requires(MODULO.acesso)
def dashboard():
    e = _eid()
    d = eq.dados_dashboard(g.user, e)
    return render_template("equipa/dashboard.html", d=d, equipas=_filtros_equipas(), e=e, estados=eq.estados(),
                           pode_criar=g.user.can("equipa.tarefas") or eq.ve_todas(g.user))


@bp.route("/api/calendario")
@auth.requires(MODULO.acesso)
def api_calendario():
    mes = request.args.get("mes") or dt.date.today().strftime("%Y-%m")
    try:
        ini = dt.date.fromisoformat(mes + "-01")
    except ValueError:
        return _json_erro("mês inválido")
    fim = (ini.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    ts = eq.listar(g.user, {"equipa": _eid()} if _eid() else {})
    out = []
    for x in ts:
        a, b = x["inicio"] or x["prazo"], x["prazo"] or x["inicio"]
        if not a:
            continue
        if b < ini.isoformat() or a >= fim.isoformat():
            continue
        out.append({"id": x["id"], "titulo": x["titulo"], "inicio": a, "prazo": b, "cor": x["prioridade_cor"],
                    "estado": x["estado"], "final": x["final"], "atrasada": x["atrasada"], "equipa": x["equipa"],
                    "responsavel": x["responsavel_nome"], "progresso": x["progresso"]})
    return jsonify(ok=True, mes=mes, tarefas=out)


# ============================================================================ tarefas
@bp.route("/tarefas")
@auth.requires(MODULO.acesso)
def tarefas():
    f = {k: request.args.get(k) for k in ("equipa", "estado", "prioridade", "responsavel", "q")}
    f["minhas"] = request.args.get("minhas") == "1"
    f["abertas"] = request.args.get("abertas") == "1"
    f["atrasadas"] = request.args.get("atrasadas") == "1"
    for k in ("equipa", "estado", "prioridade"):
        try:
            f[k] = int(f[k]) if f[k] else None
        except ValueError:
            f[k] = None
    vista = request.args.get("vista") or request.cookies.get("eq_vista") or "lista"
    ts = eq.listar(g.user, f)
    ordem = request.args.get("ordem") or "prazo"
    if ordem == "prazo":
        ts.sort(key=lambda x: (x["final"], x["prazo"] or "9999", -x["prioridade_ordem"]))
    elif ordem == "prioridade":
        ts.sort(key=lambda x: (x["final"], -x["prioridade_ordem"], x["prazo"] or "9999"))
    resp = render_template("equipa/tarefas.html", ts=ts, f=f, vista=vista, ordem=ordem, equipas=_filtros_equipas(),
                           estados=eq.estados(), prioridades=eq.prioridades(), pessoas=eq.pessoas(),
                           pode_criar=g.user.can("equipa.tarefas") or eq.ve_todas(g.user))
    from flask import make_response
    r = make_response(resp)
    if request.args.get("vista"):
        r.set_cookie("eq_vista", vista, max_age=3600 * 24 * 365, samesite="Lax")
    return r


@bp.route("/tarefas/nova", methods=["GET", "POST"])
@bp.route("/tarefas/<int:tid>/editar", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def tarefa_form(tid=None):
    x = _tarefa(tid) if tid else None
    if x and not eq.pode_editar(g.user, x):
        abort(403)
    if not x and not (g.user.can("equipa.tarefas") or eq.ve_todas(g.user)):
        abort(403)
    eqs = eq.equipas(g.user) if not eq.ve_todas(g.user) else eq.equipas()
    if request.method == "POST":
        try:
            novo, atrib = eq.guardar(request.form, request.form.getlist("participantes"), g.user, tid)
            n = eq.notificar_atribuicao(novo, atrib, g.user.username)
            flash("Tarefa guardada." + (f" Aviso enviado por email a {n} pessoa(s)." if n else ""), "ok")
            return redirect(url_for("equipa.tarefa", tid=novo))
        except eq.ErroEquipa as exc:
            flash(str(exc), "error")
            x = {**(x or {}), **request.form.to_dict(), "participantes": request.form.getlist("participantes"),
                 "toda_equipa": 1 if request.form.get("toda_equipa") else 0}
            for k in ("equipa_id", "relacionada_id", "prioridade_id", "estado_id", "progresso"):
                try:
                    x[k] = int(x.get(k) or 0) or None
                except (TypeError, ValueError):
                    x[k] = None
    base = x or {"equipa_id": request.args.get("e", type=int) or (eqs[0]["id"] if len(eqs) == 1 else None),
                 "relacionada_id": request.args.get("rel", type=int), "progresso": 0, "participantes": []}
    if not x and base.get("relacionada_id"):
        r = eq.obter(base["relacionada_id"])
        if r:
            base["equipa_id"] = base["equipa_id"] or r["equipa_id"]
    outras = [t for t in eq.listar(g.user) if t["id"] != (tid or 0)]
    return render_template("equipa/tarefa_form.html", x=base, equipas=eqs, estados=eq.estados(),
                           prioridades=eq.prioridades(), outras=outras, pessoas=eq.pessoas())


@bp.route("/tarefas/<int:tid>")
@auth.requires(MODULO.acesso)
def tarefa(tid):
    x = _tarefa(tid)
    nomes = {u: p["nome"] for u, p in eq.pessoas().items()}
    return render_template("equipa/tarefa.html", x=x, estados=eq.estados(), nomes=nomes,
                           pode_editar=eq.pode_editar(g.user, x), pode_atualizar=eq.pode_atualizar(g.user, x),
                           membros=(eq.equipa(x["equipa_id"]) or {}).get("membros", []))


@bp.route("/tarefas/<int:tid>/api", methods=["POST"])
@auth.requires(MODULO.acesso)
def tarefa_api(tid):
    x = _tarefa(tid)
    if not eq.pode_atualizar(g.user, x):
        abort(403)
    d = request.get_json(silent=True) or {}
    acao = d.get("acao")
    try:
        if acao == "estado":
            x = eq.mudar_estado(tid, int(d.get("estado_id") or 0), g.user)
        elif acao == "progresso":
            x = eq.mudar_progresso(tid, int(d.get("valor") or 0), g.user)
        elif acao == "fase":
            x = eq.fase(tid, str(d.get("sub") or ""), d, g.user)
        elif acao == "comentar":
            eq.comentar(tid, str(d.get("texto") or ""), g.user)
            x = eq.obter(tid)
        else:
            return _json_erro("ação inválida")
    except (eq.ErroEquipa, ValueError, StopIteration) as exc:
        return _json_erro(exc)
    return jsonify(ok=True, progresso=x["progresso"], estado_id=x["estado_id"], estado=x["estado"],
                   final=x["final"], fases=x["fases"], historico=x["historico"][:50])


@bp.route("/tarefas/<int:tid>/apagar", methods=["POST"])
@auth.requires(MODULO.acesso)
def tarefa_apagar(tid):
    x = _tarefa(tid)
    if not eq.pode_editar(g.user, x):
        abort(403)
    eq.apagar(tid)
    flash(f"Tarefa #{tid} apagada.", "ok")
    return redirect(url_for("equipa.tarefas"))


# ============================================================================ graficos
@bp.route("/graficos")
@auth.requires(MODULO.acesso)
def graficos():
    return render_template("equipa/graficos.html", equipas=_filtros_equipas(), e=_eid())


@bp.route("/api/graficos")
@auth.requires(MODULO.acesso)
def api_graficos():
    return jsonify(ok=True, **eq.dados_graficos(g.user, _eid(), request.args.get("semanas", 12, type=int)))


# ============================================================================ equipas
@bp.route("/equipas")
@auth.requires(MODULO.acesso)
def equipas():
    todas = g.user.can("equipa.equipas") or eq.ve_todas(g.user)
    return render_template("equipa/equipas.html", equipas=eq.equipas(None if todas else g.user),
                           pode_gerir=g.user.can("equipa.equipas"), pessoas=eq.pessoas())


@bp.route("/equipas/nova", methods=["GET", "POST"])
@bp.route("/equipas/<int:eid>", methods=["GET", "POST"])
@auth.requires("equipa.equipas")
def equipa_form(eid=None):
    e = eq.equipa(eid) if eid else None
    if eid and not e:
        abort(404)
    if request.method == "POST":
        if request.form.get("acao") == "apagar" and e:
            try:
                eq.apagar_equipa(eid)
                flash(f"Equipa {e['nome']} apagada.", "ok")
                return redirect(url_for("equipa.equipas"))
            except eq.ErroEquipa as exc:
                flash(str(exc), "error")
                return redirect(url_for("equipa.equipa_form", eid=eid))
        us = request.form.getlist("m_username")
        membros = [{"username": u, "nome": n, "email": em, "origem": o, "papel": p} for u, n, em, o, p in
                   zip(us, request.form.getlist("m_nome"), request.form.getlist("m_email"),
                       request.form.getlist("m_origem"), request.form.getlist("m_papel"))]
        try:
            novo = eq.guardar_equipa(request.form, membros, g.user.username, eid)
            flash("Equipa guardada.", "ok")
            return redirect(url_for("equipa.equipas", _anchor=f"e{novo}"))
        except eq.ErroEquipa as exc:
            flash(str(exc), "error")
            e = {**(e or {}), **request.form.to_dict(), "membros": membros}
    return render_template("equipa/equipa_form.html", e=e or {"cor": "#2563eb", "email_diario": 1, "membros": []},
                           pessoas=eq.pessoas(), ldap_ok=ldap_auth.configurado())


@bp.route("/api/ad")
@auth.requires("equipa.equipas")
def api_ad():
    u = (request.args.get("u") or "").strip()
    if not u:
        return _json_erro("indique o utilizador")
    return jsonify(ldap_auth.consultar(u))


# ============================================================================ definicoes
@bp.route("/definicoes", methods=["GET", "POST"])
@auth.requires("equipa.definicoes")
def definicoes():
    if request.method == "POST":
        acao, tipo = request.form.get("acao"), request.form.get("tipo")
        try:
            if acao == "guardar":
                eq.guardar_definicao(tipo, request.form, request.form.get("id", type=int))
                flash("Guardado.", "ok")
            elif acao == "apagar":
                n = eq.apagar_definicao(tipo, request.form.get("id", type=int), request.form.get("substituto", type=int))
                flash(f"Apagado ({n} tarefa(s) atualizada(s)).", "ok")
            elif acao == "emails":
                store.save_settings({"equipa_email_atribuicao": "1" if request.form.get("atribuicao") else "0"})
                flash("Guardado.", "ok")
        except eq.ErroEquipa as exc:
            flash(str(exc), "error")
        return redirect(url_for("equipa.definicoes", _anchor=tipo or "emails"))
    from ... import agendamento
    return render_template("equipa/definicoes.html", prioridades=eq.prioridades(), estados=eq.estados(),
                           atribuicao=store.get_setting("equipa_email_atribuicao") != "0", smtp=eq.smtp_ativo(),
                           agenda=agendamento.obter("equipa.resumo"))
