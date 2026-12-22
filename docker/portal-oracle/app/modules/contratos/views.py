"""Rotas do modulo Contratos."""
import datetime as dt

from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ... import auth, contratos as ct, ldap_auth, modulos
from . import bp, MODULO

ADMIN = "contratos.admin"


def _int(nome: str) -> int | None:
    return request.args.get(nome, type=int) or None


def _contrato(cid: int) -> dict:
    c = ct.contrato(cid)
    if not c or not ct.pode_ver(g.user, c):
        abort(404)
    return c


def _renovacao(rid: int) -> tuple[dict, dict]:
    r = ct.renovacao(rid)
    if not r:
        abort(404)
    return r, _contrato(r["contrato_id"])


def _comum() -> dict:
    return {"unidades": ct.unidades(), "pode_gerir": ct.pode_editar(g.user, None), "admin": ct.ve_tudo(g.user)}


def _json_erro(exc, status=400):
    return jsonify(ok=False, erro=str(exc)), status


# ============================================================================ home (dashboard)
@bp.route("/")
@auth.login_required
def index():
    return redirect(url_for("contratos.home"))


@bp.route("/home")
@auth.requires(MODULO.acesso)
def home():
    u, ano = _int("u"), _int("ano") or dt.date.today().year
    return render_template("contratos/home.html", d=ct.dados_dashboard(g.user, u, ano), u=u, **_comum())


# ============================================================================ contratos
@bp.route("/contratos")
@auth.requires(MODULO.acesso)
def lista():
    f = {"unidade": _int("u"), "estado": request.args.get("estado", "ativo"), "empresa": _int("empresa"),
         "q": (request.args.get("q") or "").strip()}
    if f["estado"] == "todos":
        f["estado"] = None
    cs = ct.contratos(g.user, f)
    f["aviso"] = request.args.get("aviso") == "expirar"
    if f["aviso"]:                                   # Home -> "A expirar / expirados"
        av = {a["contrato"]["id"]: a for a in ct.avisos(cs) if a["tipo"] in ("a_expirar", "expirado")}
        cs = sorted((c for c in cs if c["id"] in av), key=lambda c: c["dias"] if c["dias"] is not None else 9999)
        for c in cs:
            c["aviso_txt"] = av[c["id"]]["texto"]
    return render_template("contratos/lista.html", cs=cs, f=f, u=f["unidade"],
                           empresas=ct.entidades(), **_comum())


@bp.route("/contratos/novo", methods=["GET", "POST"])
@bp.route("/contratos/<int:cid>/editar", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def contrato_form(cid=None):
    c = _contrato(cid) if cid else None
    if not ct.pode_editar(g.user, c):
        abort(403)
    if request.method == "POST":
        try:
            novo = ct.guardar_contrato(request.form, g.user, cid)
            flash("Contrato guardado.", "ok")
            if not cid and request.form.get("e_renovar"):
                return redirect(url_for("contratos.renovacao_form", cid=novo))
            return redirect(url_for("contratos.contrato", cid=novo))
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
            c = {**(c or {}), **request.form.to_dict()}
            for k in ("empresa_id", "parceiro_id", "unidade_id", "fluxo_id", "validade_meses"):
                try:
                    c[k] = int(c.get(k) or 0) or None
                except (TypeError, ValueError):
                    c[k] = None
    base = c or {"validade_meses": 12, "ref_inicio": "01-01", "ref_fim": "12-31", "ambito": "nacional",
                 "pagamento": "anual", "objeto": "servicos", "estado": "ativo", "responsavel": g.user.username,
                 "unidade_id": _int("u"), "empresa_id": _int("empresa")}
    us = ct.unidades()
    if not ct.ve_tudo(g.user):
        minhas = ct.unidades_do(g.user, us)
        us = [x for x in us if x["id"] in minhas or x["id"] == base.get("unidade_id")]
    return render_template("contratos/contrato_form.html", c=base, empresas=ct.entidades("empresa"),
                           parceiros=ct.entidades("parceiro"), unidades=us, pessoas=ct.pessoas(),
                           fluxos=ct.fluxos(True), procedimentos=ct.procedimentos(True), AMBITOS=ct.AMBITOS,
                           PAGAMENTOS=ct.PAGAMENTOS, OBJETOS=ct.OBJETOS, VALIDADES=ct.VALIDADES,
                           centros=sorted({x["centro_custo"] for x in ct.contratos(g.user) if x.get("centro_custo")}))


@bp.route("/contratos/<int:cid>", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def contrato(cid):
    c = _contrato(cid)
    pode = ct.pode_editar(g.user, c)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "comentar":
                ct.comentar(None, cid, request.form.get("texto") or "", g.user)
            elif acao == "apagar" and pode:
                ct.apagar_contrato(cid)
                flash(f"Contrato \"{c['titulo']}\" apagado.", "ok")
                return redirect(url_for("contratos.lista"))
            else:
                abort(403)
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
        return redirect(url_for("contratos.contrato", cid=cid))
    for r in c["renovacoes"]:
        x = ct.renovacao(r["id"])
        r.update(progresso=x["progresso"], passo_atual=x["passo_atual"], n_passos=x["n_passos"], n_feitos=x["n_feitos"],
                 procedimento_txt=x["procedimento_txt"])
    lics = None
    if "licencas" in modulos.ativos() and g.user.can("modulo.licencas"):
        from ... import licencas
        lics = licencas.do_contrato(cid)
    return render_template("contratos/contrato.html", c=c, pode=pode, ficha=ct.ficha(cid), licencas=lics, hc=ct.historico_custos(c), empresa=ct.entidade(c["empresa_id"]),
                           parceiro=ct.entidade(c["parceiro_id"]), procedimento=ct.nome_procedimento(c["procedimento"]),
                           AMBITOS=ct.AMBITOS, PAGAMENTOS=ct.PAGAMENTOS, OBJETOS=ct.OBJETOS,
                           avisos=[a for a in ct.avisos([c]) if a["tipo"] != "atrasado"])


@bp.route("/contratos/<int:cid>/ficha", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def ficha(cid):
    """Ficha tecnica (especificacoes) do contrato: editar, importar de PDF, guardar e gerar o PDF (p/ o eAvalia).
    O PDF usa o que esta no formulario, por isso pode-se alterar o titulo/linhas so para o export.
    Importar nao guarda: mostra os dados lidos no editor para confirmar (e corrigir) antes de Guardar."""
    c = _contrato(cid)
    pode = ct.pode_editar(g.user, c)
    f = ct.ficha(cid)
    importado = None
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao in ("guardar", "apagar", "importar") and not pode:
            abort(403)
        d = None
        try:
            if acao == "apagar":
                ct.apagar_ficha(cid, g.user.username)
                flash("Ficha técnica apagada.", "ok")
                return redirect(url_for("contratos.contrato", cid=cid))
            if acao == "importar":
                fich = request.files.get("pdf")
                if not fich or not fich.filename:
                    raise ct.ErroContratos("Escolha o ficheiro PDF a importar.")
                conteudo = fich.read(20 * 1024 * 1024 + 1)
                if len(conteudo) > 20 * 1024 * 1024:
                    raise ct.ErroContratos("O PDF tem mais de 20 MB.")
                d = ct.ficha_importar_pdf(conteudo)
                importado = {"nome": fich.filename, "secoes": len(d["secoes"]),
                             "linhas": sum(len(s["linhas"]) for s in d["secoes"]), "colunas": len(d["colunas"])}
                f = {**(f or {}), **d, "contrato_id": cid}
            else:
                d = ct.ficha_dados(request.form, c)
                if acao == "guardar":
                    ct.guardar_ficha(cid, d, g.user.username)
                    flash("Ficha técnica guardada.", "ok")
                    return redirect(url_for("contratos.ficha", cid=cid))
                if acao == "pdf":
                    if ct._ficha_vazia(d):
                        raise ct.ErroContratos("A ficha está vazia: indique pelo menos uma linha ou o texto das especificações.")
                    return _pdf(d)
                abort(400)
        except ct.ErroContratos as exc:
            if request.headers.get("X-Preview"):     # pre-visualizacao na pagina (fetch): so a mensagem
                return _json_erro(exc)
            flash(str(exc), "error")
            if d is not None and acao != "importar":
                f = {**(f or {}), **d, "contrato_id": cid}
    elif request.args.get("pdf") and f:
        try:
            return _pdf(f)
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
    return render_template("contratos/ficha.html", c=c, f=f, pode=pode, importado=importado,
                           padrao_titulo=ct.FICHA_TITULO, padrao_colunas=ct.FICHA_COLUNAS, max_colunas=ct.FICHA_MAX_COLUNAS)


def _pdf(d: dict) -> Response:
    nome = ct.ficha_nome_ficheiro(d)
    return Response(ct.ficha_pdf(d), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nome}"'})


# ============================================================================ renovacoes
@bp.route("/renovacoes")
@auth.requires(MODULO.acesso)
def renovacoes():
    f = {"unidade": _int("u"), "ano": request.args.get("ano", str(dt.date.today().year)),
         "estado": request.args.get("estado") or None, "procedimento": request.args.get("procedimento") or None}
    if f["ano"] == "todos":
        f["ano"] = None
    rs = ct.renovacoes(g.user, f)
    f["atrasados"] = request.args.get("atrasados") == "1"
    if f["atrasados"]:                               # Home -> "Passos atrasados"
        rs = [r for r in rs if r["atrasados"]]
    return render_template("contratos/renovacoes.html", rs=rs, f=f, u=f["unidade"],
                           procedimentos=ct.procedimentos(), ESTADOS=ct.ESTADOS_RENOV, ano_atual=dt.date.today().year,
                           **_comum())


@bp.route("/contratos/<int:cid>/renovacoes/nova", methods=["GET", "POST"])
@bp.route("/renovacoes/<int:rid>/editar", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def renovacao_form(cid=None, rid=None):
    r = None
    if rid:
        r, c = _renovacao(rid)
    else:
        c = _contrato(cid)
    if not ct.pode_editar(g.user, c):
        abort(403)
    if request.method == "POST":
        try:
            novo = ct.guardar_renovacao(request.form, c, g.user, rid)
            flash("Renovação guardada.", "ok")
            return redirect(url_for("contratos.renovacao", rid=novo))
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
            r = {**(r or {}), **request.form.to_dict(), "encargos": [
                {"ano": a, "valor": v} for a, v in zip(request.form.getlist("enc_ano"), request.form.getlist("enc_valor"))]}
            for k in ("parceiro_id", "fluxo_id", "ano"):
                try:
                    r[k] = int(r.get(k) or 0) or None
                except (TypeError, ValueError):
                    r[k] = None
    base = r or ct.renovacao_padrao(c)
    return render_template("contratos/renovacao_form.html", r=base, c=c, parceiros=ct.entidades("parceiro"),
                           fluxos=ct.fluxos(True), procedimentos=ct.procedimentos(True), params=ct.params(),
                           periodos={a: ct._periodo(c, a) for a in range(dt.date.today().year - 3, dt.date.today().year + 8)})


@bp.route("/renovacoes/<int:rid>")
@auth.requires(MODULO.acesso)
def renovacao(rid):
    r, c = _renovacao(rid)
    p = ct.params()
    sug = ct.sugerir_procedimento(r["valor_sem_iva"], c["objeto"])
    acum = ct.acumulado_empresa(c["empresa_id"], int(r["ano"]), rid)
    proc = next((x for x in ct.procedimentos() if x["chave"] == r["procedimento"]), None)
    return render_template("contratos/renovacao.html", r=r, c=c, hc=ct.historico_custos(c), pode=ct.pode_editar(g.user, c),
                           sug=sug, acum=acum,
                           proc=proc, params=p, pessoas=ct.pessoas(), ESTADOS_PASSO=ct.ESTADOS_PASSO,
                           CAMPOS=ct.CAMPOS, OPERADORES=ct.OPERADORES)


@bp.route("/renovacoes/<int:rid>/api", methods=["POST"])
@auth.requires(MODULO.acesso)
def renovacao_api(rid):
    r, c = _renovacao(rid)
    d = request.get_json(silent=True) or {}
    acao = d.get("acao")
    try:
        if acao == "comentar":
            ct.comentar(rid, None, str(d.get("texto") or ""), g.user)
            return jsonify(ok=True)
        if not ct.pode_editar(g.user, c):
            return _json_erro("sem permissão", 403)
        if acao in ("cancelar", "reativar"):
            ct.mudar_estado_renovacao(rid, acao == "cancelar", g.user, str(d.get("motivo") or ""))
        elif acao == "passo":
            ct.passo(rid, int(d.get("id") or 0), str(d.get("sub") or ""), d, g.user)
        else:
            return _json_erro("ação inválida")
    except (ct.ErroContratos, ValueError) as exc:
        return _json_erro(exc)
    return jsonify(ok=True)


@bp.route("/renovacoes/<int:rid>/apagar", methods=["POST"])
@auth.requires(MODULO.acesso)
def renovacao_apagar(rid):
    r, c = _renovacao(rid)
    if not ct.pode_editar(g.user, c):
        abort(403)
    ct.apagar_renovacao(rid)
    flash(f"Renovação {r['ano']} apagada.", "ok")
    return redirect(url_for("contratos.contrato", cid=c["id"]))


@bp.route("/api/calculo")
@auth.requires(MODULO.acesso)
def api_calculo():
    """IVA, procedimento sugerido, passos do fluxo que se aplicam e acumulado da empresa (art. 113.º)."""
    try:
        valor = ct._num(request.args.get("valor"))
    except ct.ErroContratos as exc:
        return _json_erro(exc)
    c = ct.contrato(_int("c") or 0)
    if c and not ct.pode_ver(g.user, c):
        abort(404)
    ambito = (c or {}).get("ambito") or request.args.get("ambito") or "nacional"
    objeto = (c or {}).get("objeto") or request.args.get("objeto")
    sug = ct.sugerir_procedimento(valor, objeto)
    out = {"ok": True, "iva": ct.iva(valor, ambito), "sugestao": {"chave": sug["chave"], "nome": sug["nome"],
                                                                   "base_legal": sug["base_legal"], "motivo": sug["motivo"]}
           if sug else None}
    if c and _int("fluxo"):
        r = {"valor_sem_iva": valor, "procedimento": request.args.get("procedimento") or (sug or {}).get("chave"),
             "data_inicio": request.args.get("ini") or None, "data_fim": request.args.get("fim") or None,
             "parceiro_id": _int("parceiro")}
        try:
            out["passos"] = ct.simular(_int("fluxo"), ct._ctx(c, r))
        except (ct.ErroContratos, ValueError):
            out["passos"] = []
    if c and _int("ano"):
        out["acumulado"] = ct.acumulado_empresa(c["empresa_id"], _int("ano"), _int("rid"))
    return jsonify(out)


# ============================================================================ calendario
@bp.route("/calendario")
@auth.requires(MODULO.acesso)
def calendario():
    ano, u = _int("ano") or dt.date.today().year, _int("u")
    return render_template("contratos/calendario.html", d=ct.calendario(g.user, ano, u), u=u, **_comum())


# ============================================================================ custos (centro de custos)
@bp.route("/custos", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def custos():
    if request.method == "POST":
        if not ct.ve_tudo(g.user):
            abort(403)
        try:
            ct.guardar_aumento_padrao(request.form.get("pct"))
            flash("Aumento estimado por omissão guardado.", "ok")
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
        return redirect(url_for("contratos.custos"))
    ano, u = _int("ano") or dt.date.today().year, _int("u")
    centro = (request.args.get("centro") or "").strip() or None
    try:
        pct = float(str(request.args.get("pct")).replace(",", ".")) if request.args.get("pct") else None
    except ValueError:
        pct = None
    if pct is not None and not -100 < pct <= 1000:
        pct = None
    return render_template("contratos/custos.html", d=ct.custos(g.user, ano, u, centro, pct), u=u, centro=centro,
                           padrao=ct.aumento_padrao(), **_comum())


# ============================================================================ empresas e parceiros
@bp.route("/empresas")
@auth.requires(MODULO.acesso)
def empresas():
    q = (request.args.get("q") or "").strip().lower()
    es = ct.entidades(request.args.get("tipo") or None)
    if q:
        es = [e for e in es if q in " ".join(str(e.get(k) or "") for k in ("nome", "nif", "codigo_sig", "email")).lower()]
    return render_template("contratos/empresas.html", es=es, q=q, tipo=request.args.get("tipo") or "",
                           TIPOS=ct.TIPOS_ENTIDADE, **_comum())


@bp.route("/empresas/nova", methods=["GET", "POST"])
@bp.route("/empresas/<int:eid>", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def empresa_form(eid=None):
    e = ct.entidade(eid) if eid else None
    if eid and not e:
        abort(404)
    pode = ct.pode_editar(g.user, None)
    if request.method == "POST":
        if not pode:
            abort(403)
        try:
            if request.form.get("acao") == "apagar" and e:
                ct.apagar_entidade(eid)
                flash(f"{e['nome']} apagado.", "ok")
                return redirect(url_for("contratos.empresas"))
            cs = [{"nome": n, "funcao": fu, "telefone": t, "email": em} for n, fu, t, em in zip(
                request.form.getlist("c_nome"), request.form.getlist("c_funcao"), request.form.getlist("c_telefone"),
                request.form.getlist("c_email"))]
            novo = ct.guardar_entidade(request.form, cs, g.user.username, eid)
            flash("Guardado.", "ok")
            return redirect(url_for("contratos.empresa_form", eid=novo))
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
            e = {**(e or {}), **request.form.to_dict(), "contactos": cs if "cs" in locals() else (e or {}).get("contactos", [])}
    cs_e = [c for c in ct.contratos(g.user, {}) if eid and eid in (c["empresa_id"], c["parceiro_id"])] if eid else []
    return render_template("contratos/empresa_form.html", e=e or {"tipo": request.args.get("tipo") or "empresa", "contactos": []},
                           pode=pode, TIPOS=ct.TIPOS_ENTIDADE, cs=cs_e)


# ============================================================================ legislacao
@bp.route("/legislacao", methods=["GET", "POST"])
@auth.requires(MODULO.acesso)
def legislacao():
    if request.method == "POST":
        if not g.user.can(ADMIN):
            abort(403)
        acao = (request.form.getlist("acao") or [None])[-1]       # o botao (ex. Apagar) vem depois do campo escondido
        alvo = request.form.get("id", type=int)
        try:
            if acao == "link":
                ct.guardar_link(request.form, alvo)
            elif acao == "link_apagar":
                ct.apagar_link(alvo)
            elif acao == "fonte":
                ct.guardar_fonte(request.form, alvo)
            elif acao == "fonte_apagar":
                ct.apagar_fonte(alvo)
            elif acao == "novidade":
                ct.guardar_novidade(request.form, g.user.username, alvo)
            elif acao == "novidade_apagar":
                ct.apagar_novidade(alvo)
            elif acao == "verificar":
                estado, msg = ct.verificar_fontes()
                flash(msg, {"sucesso": "ok", "aviso": "warn"}.get(estado, "error"))
                return redirect(url_for("contratos.legislacao", _anchor="fontes"))
            flash("Guardado.", "ok")
        except ct.ErroContratos as exc:
            flash(str(exc), "error")
        return redirect(url_for("contratos.legislacao", _anchor=(acao or "").split("_")[0] + "s"))
    from ... import agendamento
    ls = ct.links()
    cats = {}
    for x in ls:
        cats.setdefault(x["categoria"] or "Outros", []).append(x)
    return render_template("contratos/legislacao.html", cats=cats, links=ls, novidades=ct.novidades(100),
                           fontes=ct.fontes(), agenda=agendamento.obter("contratos.legislacao"), **_comum())


# ============================================================================ definicoes
@bp.route("/definicoes", methods=["GET", "POST"])
@auth.requires(ADMIN)
def definicoes():
    if request.method == "POST":
        acao, alvo = request.form.get("acao"), request.form.get("id", type=int)
        ancora = "parametros"
        try:
            if acao == "parametro":
                ct.guardar_parametro(request.form, g.user.username, alvo)
            elif acao == "parametro_apagar":
                ct.apagar_parametro(alvo)
            elif acao == "procedimento":
                ct.guardar_procedimento(request.form, alvo)
                ancora = "procedimentos"
            elif acao == "alertas":
                ct.guardar_alertas(request.form)
                ancora = "alertas"
            flash("Guardado.", "ok")
        except (ct.ErroContratos, ValueError) as exc:
            flash(str(exc), "error")
        return redirect(url_for("contratos.definicoes", aba=ancora))
    from ... import agendamento, equipa
    aba = request.args.get("aba") if request.args.get("aba") in ("parametros", "procedimentos", "alertas") else "parametros"
    return render_template("contratos/definicoes.html", aba=aba, parametros=ct.parametros(), hist=ct.historico_parametros(),
                           procedimentos=ct.procedimentos(), alertas=ct.config_alertas(), smtp=equipa.smtp_ativo(),
                           agenda=agendamento.obter("contratos.alertas"))


@bp.route("/definicoes/fluxos")
@auth.requires(ADMIN)
def fluxos():
    return render_template("contratos/fluxos.html", fluxos=ct.fluxos(), params=ct.params(), CAMPOS=ct.CAMPOS,
                           OPERADORES=ct.OPERADORES)


@bp.route("/definicoes/fluxos/novo", methods=["GET", "POST"])
@bp.route("/definicoes/fluxos/<int:fid>", methods=["GET", "POST"])
@auth.requires(ADMIN)
def fluxo(fid=None):
    f = ct.fluxo(fid) if fid else None
    if fid and not f:
        abort(404)
    if request.method == "POST":
        d = request.get_json(silent=True)
        try:
            if d is None:                                       # formulario: duplicar / apagar
                if request.form.get("acao") == "duplicar":
                    novo = ct.duplicar_fluxo(fid, g.user.username)
                    flash("Fluxo duplicado.", "ok")
                    return redirect(url_for("contratos.fluxo", fid=novo))
                if request.form.get("acao") == "apagar":
                    ct.apagar_fluxo(fid)
                    flash("Fluxo apagado.", "ok")
                    return redirect(url_for("contratos.fluxos"))
                abort(400)
            novo = ct.guardar_fluxo(d, g.user.username, fid)
            return jsonify(ok=True, id=novo, url=url_for("contratos.fluxo", fid=novo))
        except ct.ErroContratos as exc:
            if d is None:
                flash(str(exc), "error")
                return redirect(url_for("contratos.fluxo", fid=fid))
            return _json_erro(exc)
    base = f or {"nome": "", "descricao": "", "ativo": 1, "padrao": 0, "passos": [
        {"chave": "cotacao", "nome": "Pedido de cotação", "prazo_dias": 15}]}
    return render_template("contratos/fluxo.html", f=base, params=ct.parametros(), procedimentos=ct.procedimentos(),
                           CAMPOS=ct.CAMPOS, OPERADORES=ct.OPERADORES, AMBITOS=ct.AMBITOS, OBJETOS=ct.OBJETOS,
                           PAGAMENTOS=ct.PAGAMENTOS)


@bp.route("/api/simular", methods=["POST"])
@auth.requires(ADMIN)
def api_simular():
    """Simulacao no editor: os passos (ainda nao guardados) que se aplicam a um caso de teste."""
    d = request.get_json(silent=True) or {}
    ctx = d.get("ctx") or {}
    p = ct.params()
    out = []
    for x in d.get("passos") or []:
        ok, motivo = ct.avaliar(ct._limpar_cond(x.get("cond")), ctx, p)
        out.append({"nome": x.get("nome"), "aplicavel": ok, "motivo": motivo})
    return jsonify(ok=True, passos=out)


@bp.route("/definicoes/organizacao", methods=["GET", "POST"])
@auth.requires(ADMIN)
def organizacao():
    if request.method == "POST":
        acao, uid = request.form.get("acao"), request.form.get("id", type=int)
        try:
            if acao == "apagar":
                ct.apagar_unidade(uid)
                flash("Unidade apagada.", "ok")
            else:
                ct.guardar_unidade(request.form, request.form.getlist("membros"), uid)
                flash("Unidade guardada.", "ok")
        except (ct.ErroContratos, ValueError) as exc:
            flash(str(exc), "error")
        return redirect(url_for("contratos.organizacao"))
    from ... import equipa
    us = ct.unidades()
    return render_template("contratos/organizacao.html", arvore=ct.arvore(us), unidades=us, equipas=equipa.equipas(),
                           pessoas=ct.pessoas(), TIPOS=ct.TIPOS_UNIDADE, ldap_ok=ldap_auth.configurado())


@bp.route("/api/ad")
@auth.requires(ADMIN)
def api_ad():
    u = (request.args.get("u") or "").strip()
    if not u:
        return _json_erro("indique o utilizador")
    return jsonify(ldap_auth.consultar(u))
