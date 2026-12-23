"""Rotas do modulo Migracao PHP-FPM."""
import json

from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ... import auth, clientes, phpfpm, phpfpm_ajuda
from . import bp, MODULO

ANALISAR = "phpfpm.analisar"
MIGRAR = "phpfpm.migrar"
ABAS = ("resumo", "vhosts", "decisoes", "env", "execucoes")


def _cliente(cid: int) -> dict:
    return clientes.obter(cid) or abort(404)


def _pode(acao: str) -> bool:
    return g.user.can(MIGRAR if phpfpm.ACOES.get(acao, ("", "", True))[2] else ANALISAR) or g.user.can(MIGRAR)


@bp.route("/")
@auth.requires(MODULO.acesso)
def index():
    return render_template("phpfpm/servidores.html", servidores=phpfpm.servidores(), candidatos=phpfpm.candidatos(),
                           script=phpfpm.script_info(), acoes=phpfpm.ACOES, versao_min=".".join(map(str, phpfpm.VERSAO_AGENTE)))


@bp.route("/servidor/<int:cid>")
@auth.requires(MODULO.acesso)
def servidor(cid):
    c = _cliente(cid)
    aba = request.args.get("aba") if request.args.get("aba") in ABAS else "resumo"
    rel = phpfpm.relatorio(cid)
    env = phpfpm.env_dados(cid)
    ctx = {"c": c, "aba": aba, "rel": rel, "grp": phpfpm.agrupar_itens(rel), "env": env, "acoes": phpfpm.ACOES,
           "explicar": lambda i: phpfpm_ajuda.explicar(i, rel),
           "quem": phpfpm.QUEM, "ult": phpfpm.ultimo_comando(cid), "pf": (c.get("info") or {}).get("phpfpm") or {},
           "agente_ok": phpfpm._v(c.get("versao") or "0") >= phpfpm.VERSAO_AGENTE,
           "versao_min": ".".join(map(str, phpfpm.VERSAO_AGENTE))}
    ctx["vh"] = phpfpm.vista_vhosts(rel)
    if aba == "decisoes":
        ctx["dec"] = phpfpm.vista_decisoes(cid)
    if aba == "execucoes":
        ctx["cmds"] = phpfpm.comandos(cid, 100)
    return render_template("phpfpm/servidor.html", **ctx)


@bp.route("/servidor/<int:cid>/acao", methods=["POST"])
@auth.requires(MODULO.acesso)
def acao(cid):
    _cliente(cid)
    a = request.form.get("acao") or ""
    if a not in phpfpm.ACOES:
        abort(400)
    if not _pode(a):
        abort(403)
    try:
        cmd = phpfpm.pedir(cid, a, g.user.username)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("phpfpm.servidor", cid=cid))
    return redirect(url_for("phpfpm.execucao", cmd_id=cmd))


@bp.route("/servidor/<int:cid>/decisoes", methods=["POST"])
@auth.requires(MODULO.acesso, MIGRAR)
def decisoes(cid):
    _cliente(cid)
    try:
        texto = phpfpm.decisoes_do_form(cid, request.form)
        phpfpm.guardar_env(cid, texto, g.user.username)
        flash("Decisões guardadas no ficheiro env deste servidor. Use Simular para ver o efeito antes de Migrar.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("phpfpm.servidor", cid=cid, aba="decisoes"))


@bp.route("/servidor/<int:cid>/env", methods=["POST"])
@auth.requires(MODULO.acesso, MIGRAR)
def env(cid):
    _cliente(cid)
    op = request.form.get("op") or "guardar"
    try:
        if op == "apagar":
            phpfpm.apagar_env(cid)
            flash("Ficheiro env apagado: a próxima operação usa os valores por defeito do script.", "ok")
        elif op == "novo":
            phpfpm.guardar_env(cid, phpfpm.env_render({k: d for k, _r, _t, d in phpfpm.GLOBAIS}
                                                      | {k: d for k, _r, d in phpfpm.AUTOS}), g.user.username)
            flash("Novo ficheiro env só com as predefinições (sem decisões por virtualhost).", "ok")
        else:
            phpfpm.guardar_env(cid, request.form.get("texto") or "", g.user.username)
            flash("Ficheiro env guardado.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("phpfpm.servidor", cid=cid, aba="env"))


@bp.route("/servidor/<int:cid>/env.txt")
@auth.requires(MODULO.acesso)
def env_txt(cid):
    c = _cliente(cid)
    return Response(phpfpm.env_dados(cid).get("texto") or "", mimetype="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="migrate-php-fpm-{c["nome"]}.env"'})


@bp.route("/servidor/<int:cid>/relatorio.json")
@auth.requires(MODULO.acesso)
def relatorio_json(cid):
    c = _cliente(cid)
    rel = phpfpm.relatorio(cid) or abort(404)
    return Response(json.dumps(rel, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="relatorio-php-fpm-{c["nome"]}.json"'})


@bp.route("/execucoes")
@auth.requires(MODULO.acesso)
def execucoes():
    return render_template("phpfpm/execucoes.html", cmds=phpfpm.comandos(None, 300), acoes=phpfpm.ACOES)


@bp.route("/execucao/<int:cmd_id>")
@auth.requires(MODULO.acesso)
def execucao(cmd_id):
    r = clientes.comando(cmd_id) or abort(404)
    if r["tipo"] != "phpfpm":
        abort(404)
    a = phpfpm._acao(r)
    return render_template("phpfpm/execucao.html", r=r, acao=a, rot=phpfpm.ACOES.get(a, (a, "", False)),
                           c=clientes.obter(r["cliente_id"]) or {}, res=phpfpm.resultado(r["cliente_id"], cmd_id))


@bp.route("/api/execucao/<int:cmd_id>")
@auth.requires(MODULO.acesso)
def api_execucao(cmd_id):
    r = clientes.comando(cmd_id) or abort(404)
    if r["tipo"] != "phpfpm":
        abort(404)
    res = phpfpm.resultado(r["cliente_id"], cmd_id)
    return jsonify({k: r[k] for k in ("id", "estado", "criado", "iniciado", "terminado", "output")} | {"resultado": res})


@bp.route("/execucao/<int:cmd_id>/repetir", methods=["POST"])
@auth.requires(MODULO.acesso)
def repetir(cmd_id):
    r = clientes.comando(cmd_id) or abort(404)
    if r["tipo"] != "phpfpm" or not _pode(phpfpm._acao(r)):
        abort(403)
    try:
        novo = phpfpm.pedir(r["cliente_id"], phpfpm._acao(r), g.user.username)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("phpfpm.execucao", cmd_id=cmd_id))
    return redirect(url_for("phpfpm.execucao", cmd_id=novo))


@bp.route("/execucao/<int:cmd_id>/cancelar", methods=["POST"])
@auth.requires(MODULO.acesso)
def cancelar(cmd_id):
    r = clientes.comando(cmd_id) or abort(404)
    if r["tipo"] != "phpfpm" or not _pode(phpfpm._acao(r)):
        abort(403)
    clientes.cancelar_comando(cmd_id, g.user.username)
    return redirect(url_for("phpfpm.execucao", cmd_id=cmd_id))


@bp.route("/ajuda")
@auth.requires(MODULO.acesso)
def ajuda():
    return render_template("phpfpm/ajuda.html", acoes=phpfpm.ACOES, script=phpfpm.script_info(),
                           versao_min=".".join(map(str, phpfpm.VERSAO_AGENTE)), autos=phpfpm.AUTOS, globais=phpfpm.GLOBAIS)
