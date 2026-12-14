"""Rotas do modulo GitLab: lista de repositorios, configuracao, IDE (arvore + editor) e operacoes git/ansible."""
import time

from flask import abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from ... import auth, gitrepo, seguranca, sistema_info

VAULT_MIN = 10          # minutos em que a password confirmada vale para ver/editar ficheiros do vault


def _vault_ok() -> bool:
    return session.get("vault_ok_ate", 0) > time.time() and session.get("vault_ok_user") == g.user.username


def _vault_negado():
    return jsonify(ok=False, reauth=True, erro="Confirme a sua password para ver ficheiros do vault."), 401
from . import bp, MODULO


def _repo(rid: int, segredos: bool = False) -> dict:
    r = gitrepo.obter(rid, segredos=segredos)
    if not r:
        abort(404)
    return r


def _erro(exc, status=400):
    return jsonify(ok=False, erro=str(exc)), status


def _clonado(r):
    if not gitrepo.obter(r["id"])["clonado"]:
        raise gitrepo.ErroGit("O repositório ainda não foi clonado.")


@bp.route("/")
@auth.requires(MODULO.acesso)
def index():
    repos = gitrepo.listar()
    for r in repos:
        if r["clonado"]:
            gitrepo.fetch_auto(r["id"])       # indicador "por puxar" (no maximo de 5 em 5 minutos)
            try:
                st = gitrepo.status(gitrepo.obter(r["id"], segredos=True))
                r["st"] = {"branch": st["branch"], "ahead": st["ahead"], "behind": st["behind"],
                           "alterados": len(st["alterados"]), "ultimo": st.get("ultimo")}
            except gitrepo.ErroGit as exc:
                r["st"] = {"erro": str(exc)[:200]}
    return render_template("gitlab/index.html", repos=repos, fz=gitrepo.ferramentas(), prep=gitrepo.preparacao())


_limpo = False


@bp.before_app_request
def _limpar_uma_vez():
    global _limpo
    if not _limpo:
        _limpo = True
        try:
            gitrepo.limpar_registos_inventario()
        except Exception:  # noqa: BLE001 - BD ainda sem a tabela
            _limpo = False


@bp.route("/<int:rid>/inventario")
@auth.requires("gitlab.gerir")
def inventario(rid):
    return render_template("gitlab/inventario.html", r=_repo(rid))


@bp.route("/<int:rid>/api/inventario")
@auth.requires("gitlab.gerir")
def api_inventario(rid):
    r = _repo(rid, True)
    try:
        h = request.args.get("host")
        if h:
            return jsonify(ok=True, **gitrepo.inventario_host(r, h, request.args.get("mostrar") == "1"))
        return jsonify(ok=True, **gitrepo.inventario_grupos(r))
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/preparar")
@auth.requires(MODULO.acesso)
def preparar():
    return render_template("gitlab/preparar.html", p=gitrepo.preparacao())


@bp.route("/novo", methods=["GET", "POST"])
@bp.route("/<int:rid>/config", methods=["GET", "POST"])
@auth.requires("gitlab.gerir")
def config(rid=None):
    r = _repo(rid) if rid else None
    if request.method == "POST":
        if request.form.get("acao") == "apagar" and r:
            gitrepo.apagar(rid, bool(request.form.get("apagar_pasta")))
            flash(f"Repositório {r['nome']} removido do portal.", "ok")
            return redirect(url_for("gitlab.index"))
        try:
            novo = gitrepo.guardar(request.form, g.user.username, rid)
            flash("Repositório guardado.", "ok")
            nr = gitrepo.obter(novo)
            if not nr["clonado"]:
                oid = gitrepo.lancar(novo, "clone", f"Clonar {nr['url']} ({nr['branch']})", g.user.username, gitrepo.op_clonar)
                return redirect(url_for("gitlab.repo", rid=novo, op=oid))
            return redirect(url_for("gitlab.repo", rid=novo))
        except gitrepo.ErroGit as exc:
            flash(str(exc), "error")
            r = {**(r or {}), **{k: v for k, v in request.form.items() if k not in ("token", "ssh_key", "vault")}}
    import getpass
    return render_template("gitlab/config.html", r=r or {}, base=gitrepo.base_pasta(), fz=gitrepo.ferramentas(),
                           utilizador_portal=getpass.getuser(), instancia=sistema_info.instancia() or "<instância>")


@bp.route("/<int:rid>/")
@auth.requires(MODULO.acesso)
def repo(rid):
    r = _repo(rid)
    return render_template("gitlab/repo.html", r=r, fz=gitrepo.ferramentas(), op=request.args.get("op", type=int),
                           pode_editar=g.user.can("gitlab.editar"), pode_publicar=g.user.can("gitlab.publicar"),
                           pode_ansible=g.user.can("gitlab.ansible"), pode_gerir=g.user.can("gitlab.gerir"))


# ============================================================================ API (JSON)
@bp.route("/<int:rid>/api/estado")
@auth.requires(MODULO.acesso)
def api_estado(rid):
    r = _repo(rid, True)
    pub = gitrepo.obter(rid)
    em_curso = gitrepo.op_em_curso(rid)
    if not pub["clonado"]:
        return jsonify(ok=True, clonado=False, op=em_curso and em_curso["id"], estado=pub["estado"])
    if request.args.get("auto") == "1":
        gitrepo.fetch_auto(rid)       # o indicador "por puxar" fica atualizado no pedido seguinte
    try:
        st = gitrepo.status(r)
        st["sugestao"] = gitrepo.sugerir_mensagem(st["alterados"])
        return jsonify(ok=True, clonado=True, status=st, estado=pub["estado"], op=em_curso and em_curso["id"])
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/<int:rid>/api/arvore")
@auth.requires(MODULO.acesso)
def api_arvore(rid):
    r = _repo(rid, True)
    try:
        _clonado(r)
        return jsonify(ok=True, arvore=gitrepo.arvore(r), ansible=gitrepo.ansible(r), vault=gitrepo.vault_ficheiros(r),
                       vault_ok=_vault_ok(), pode_vault=g.user.can("gitlab.ansible"))
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/<int:rid>/api/branches")
@auth.requires(MODULO.acesso)
def api_branches(rid):
    try:
        return jsonify(ok=True, **gitrepo.branches(_repo(rid, True)))
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/<int:rid>/api/ficheiro")
@auth.requires(MODULO.acesso)
def api_ficheiro(rid):
    r = _repo(rid, True)
    desenc = request.args.get("vault") == "1"
    if desenc and not g.user.can("gitlab.ansible"):
        abort(403)
    if desenc and not _vault_ok():
        return _vault_negado()
    try:
        d = gitrepo.ler(r, request.args.get("p", ""), desencriptar=desenc)
        if desenc:
            seguranca.auditar("gitlab.vault", "INFO", ip=request.remote_addr or "", utilizador=g.user.username,
                              detalhe=f"viu {d['caminho']} desencriptado ({r['nome']})"[:200], caminho=request.path)
        d["avisos"] = gitrepo.validar_conteudo(d["caminho"], d["conteudo"]) if not d["vault"] else []
        return jsonify(ok=True, **d)
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/api/vault/confirmar", methods=["POST"])
@auth.requires("gitlab.ansible")
def api_vault_confirmar():
    """Confirma a password do proprio utilizador (local ou AD) antes de mostrar o vault; vale VAULT_MIN minutos."""
    falhas = [t for t in session.get("vault_falhas", []) if t > time.time() - 600]
    if len(falhas) >= 5:
        return jsonify(ok=False, erro="Demasiadas tentativas: espere 10 minutos."), 429
    pw = str((request.get_json(silent=True) or {}).get("password") or "")
    u = auth.authenticate(g.user.username, pw, request.remote_addr or "") if pw else None
    if not u or u.username.lower() != g.user.username.lower():
        falhas.append(time.time())
        session["vault_falhas"] = falhas
        seguranca.auditar("gitlab.vault", "AVISO", ip=request.remote_addr or "", utilizador=g.user.username,
                          detalhe="password errada ao abrir o vault", caminho=request.path)
        return jsonify(ok=False, erro="Password errada."), 403
    session.pop("vault_falhas", None)
    session["vault_ok_ate"], session["vault_ok_user"] = time.time() + VAULT_MIN * 60, g.user.username
    return jsonify(ok=True, minutos=VAULT_MIN)


@bp.route("/<int:rid>/api/guardar", methods=["POST"])
@auth.requires("gitlab.editar")
def api_guardar(rid):
    r = _repo(rid, True)
    d = request.get_json(silent=True) or {}
    vault = bool(d.get("vault"))
    if vault and not g.user.can("gitlab.ansible"):
        abort(403)
    if vault and not _vault_ok():
        return _vault_negado()
    try:
        return jsonify(ok=True, **gitrepo.gravar(r, str(d.get("p") or ""), str(d.get("conteudo") or ""), d.get("hash"), vault=vault))
    except gitrepo.ErroGit as exc:
        return _erro(exc, 409 if "mudou" in str(exc) else 400)


@bp.route("/<int:rid>/api/validar", methods=["POST"])
@auth.requires(MODULO.acesso)
def api_validar(rid):
    d = request.get_json(silent=True) or {}
    return jsonify(ok=True, avisos=gitrepo.validar_conteudo(str(d.get("p") or ""), str(d.get("conteudo") or "")))


@bp.route("/<int:rid>/api/ficheiros", methods=["POST"])
@auth.requires("gitlab.editar")
def api_ficheiros(rid):
    """Criar ficheiro/pasta, renomear, apagar, descartar alteracoes."""
    r = _repo(rid, True)
    d = request.get_json(silent=True) or {}
    acao, p = d.get("acao"), str(d.get("p") or "")
    try:
        if acao == "criar":
            gitrepo.criar(r, p, bool(d.get("pasta")))
        elif acao == "renomear":
            gitrepo.renomear(r, p, str(d.get("novo") or ""))
        elif acao == "apagar":
            gitrepo.apagar_ficheiro(r, p)
        elif acao == "descartar":
            gitrepo.descartar(r, p)
        else:
            raise gitrepo.ErroGit("ação desconhecida")
        return jsonify(ok=True)
    except (gitrepo.ErroGit, OSError) as exc:
        return _erro(exc)


@bp.route("/<int:rid>/api/diff")
@auth.requires(MODULO.acesso)
def api_diff(rid):
    try:
        return jsonify(ok=True, diff=gitrepo.diff(_repo(rid, True), request.args.get("p") or None))
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/<int:rid>/api/op", methods=["POST"])
@auth.login_required
def api_op(rid):
    """Operacoes em segundo plano: fetch, pull, publicar, clonar, verificacoes do Ansible."""
    r = _repo(rid, True)
    d = request.get_json(silent=True) or {}
    op = d.get("op")
    try:
        if op in ("fetch", "pull", "publicar", "clonar", "testar"):
            if not g.user.can("gitlab.publicar") and not (op == "fetch" and g.user.can(MODULO.acesso)):
                abort(403)
        elif op == "ansible":
            if not g.user.can("gitlab.ansible"):
                abort(403)
        else:
            raise gitrepo.ErroGit("operação desconhecida")
        u = g.user.username
        if op == "clonar":
            oid = gitrepo.lancar(rid, "clone", f"Clonar {r['url']} ({r['branch']})", u, gitrepo.op_clonar)
        elif op == "fetch":
            oid = gitrepo.lancar(rid, "fetch", "Fetch da origem", u, gitrepo.op_fetch)
        elif op == "testar":
            oid = gitrepo.lancar(rid, "testar", "Testar o acesso ao GitLab", u, gitrepo.op_testar)
        elif op == "pull":
            oid = gitrepo.lancar(rid, "pull", "Pull", u, gitrepo.op_pull)
        elif op == "publicar":
            msg = str(d.get("mensagem") or "").strip()
            if len(msg) < 3:
                raise gitrepo.ErroGit("Escreva o comentário do commit.")
            fs = [str(x) for x in (d.get("ficheiros") or []) if x]
            for x in fs:
                gitrepo._caminho(r, x, existir=False)
            oid = gitrepo.lancar(rid, "publicar", f"Publicar: {msg[:200]}", u, gitrepo.op_publicar, msg[:2000], fs)
        else:
            tipo, alvo = str(d.get("tipo") or ""), str(d.get("alvo") or "")
            gitrepo._caminho(r, alvo)
            oid = gitrepo.lancar(rid, "ansible", f"Ansible {tipo} {alvo}".strip(), u, gitrepo.op_ansible, tipo, alvo)
        return jsonify(ok=True, id=oid)
    except gitrepo.ErroGit as exc:
        return _erro(exc)


@bp.route("/op/<int:oid>")
@auth.requires(MODULO.acesso)
def api_op_estado(oid):
    o = gitrepo.op_obter(oid) or abort(404)
    return jsonify(ok=True, id=o["id"], op=o["op"], descricao=o["descricao"], estado=o["estado"], output=o["output"] or "",
                   inicio=o["inicio"], fim=o["fim"], por=o["por"])


@bp.route("/<int:rid>/api/ops")
@auth.requires(MODULO.acesso)
def api_ops(rid):
    return jsonify(ok=True, ops=gitrepo.op_lista(rid))


@bp.route("/<int:rid>/api/branch", methods=["POST"])
@auth.requires("gitlab.publicar")
def api_branch(rid):
    d = request.get_json(silent=True) or {}
    try:
        gitrepo.checkout(_repo(rid, True), str(d.get("nome") or ""), bool(d.get("novo")))
        return jsonify(ok=True)
    except gitrepo.ErroGit as exc:
        return _erro(exc)
