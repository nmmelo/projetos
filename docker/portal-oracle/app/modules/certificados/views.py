"""Rotas do modulo Certificados."""
import io
import zipfile

from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ... import auth, certs, seguranca, store
from . import bp, MODULO

MAX_FICH = 1024 * 1024


def _ficheiros(campo: str = "ficheiros") -> list[tuple[str, bytes]]:
    out = []
    for f in request.files.getlist(campo):
        if not f or not f.filename:
            continue
        dados = f.read(MAX_FICH + 1)
        if len(dados) > MAX_FICH:
            raise certs.ErroCert(f"{f.filename}: ficheiro com mais de 1 MB.")
        if f.filename.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(dados)) as z:
                    for n in z.namelist()[:30]:
                        if not n.endswith("/"):
                            out.append((n, z.read(n)[:MAX_FICH]))
            except zipfile.BadZipFile:
                raise certs.ErroCert(f"{f.filename}: zip inválido.") from None
        else:
            out.append((f.filename, dados))
    return out


def _download(dados: bytes, nome: str, mime: str) -> Response:
    return Response(dados, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{nome}"',
                                                   "Cache-Control": "no-store"})


def _json_erro(exc, st=400):
    return jsonify(ok=False, erro=str(exc)), st


# ============================================================================ certificados
@bp.route("/inicio")
@auth.login_required
def index():
    return redirect(url_for("certificados.lista"))


@bp.route("/")
@auth.requires(MODULO.acesso)
def lista():
    cs = certs.listar()
    kpi = {"total": len(cs), "a_expirar": sum(1 for c in cs if c["estado"] == "a_expirar"),
           "expirados": sum(1 for c in cs if c["estado"] == "expirado"), "com_chave": sum(1 for c in cs if c["tem_chave"])}
    return render_template("certificados/lista.html", cs=cs, kpi=kpi, alerta=certs.alerta_padrao())


@bp.route("/definicoes", methods=["POST"])
@auth.requires("certificados.gerir")
def definicoes():
    try:
        v = max(1, min(365, int(request.form.get("alerta_dias") or 30)))
    except ValueError:
        v = 30
    store.save_settings({"cert_alerta_dias": str(v)})
    flash(f"Aviso por omissão: {v} dias antes de expirar.", "ok")
    return redirect(url_for("certificados.lista"))


@bp.route("/importar", methods=["GET", "POST"])
@bp.route("/<int:cid>/editar", methods=["GET", "POST"])
@auth.requires("certificados.gerir")
def form(cid=None):
    r = certs.obter(cid) if cid else None
    if cid and not r:
        abort(404)
    if request.method == "POST":
        try:
            novo, avisos = certs.guardar(request.form, _ficheiros(), g.user.username, cid)
            seguranca.auditar("certificados.guardar", "ok", request.remote_addr or "", g.user.username,
                              f"certificado #{novo} {request.form.get('nome') or ''}"[:200], request.path)
            flash("Certificado guardado." + ("" if not avisos else " Avisos: " + " ".join(avisos)), "ok" if not avisos else "warn")
            return redirect(url_for("certificados.detalhe", cid=novo))
        except certs.ErroCert as exc:
            flash(str(exc), "error")
            r = {**(r or {}), **{k: request.form.get(k) for k in ("nome", "descricao", "notas", "alerta_dias")}}
    return render_template("certificados/form.html", r=r or {}, alerta=certs.alerta_padrao())


@bp.route("/<int:cid>")
@auth.requires(MODULO.acesso)
def detalhe(cid):
    d = certs.detalhe(cid)
    if not d:
        abort(404)
    return render_template("certificados/detalhe.html", d=d, texto=certs.texto_openssl(d["cert_pem"]),
                           pode_chave=g.user.can("certificados.chave"), pode_gerir=g.user.can("certificados.gerir"))


@bp.route("/<int:cid>/exportar", methods=["POST"])
@auth.requires(MODULO.acesso)
def exportar(cid):
    r = certs.obter(cid, segredos=True) or abort(404)
    fmt = request.form.get("formato") or "crt"
    if fmt in ("pem_completo", "key", "pfx", "keystore") and not g.user.can("certificados.chave"):
        abort(403)
    try:
        dados, nome, mime = certs.exportar(r, fmt, request.form.get("password") or "", request.form.get("formato_chave") or "tradicional",
                                           compat=request.form.get("cifra_pfx") or "moderno", alias=request.form.get("alias") or "tomcat",
                                           tipo_ks=request.form.get("tipo_ks") or "PKCS12")
    except certs.ErroCert as exc:
        flash(str(exc), "error")
        return redirect(url_for("certificados.detalhe", cid=cid))
    if fmt in ("pem_completo", "key", "pfx", "keystore"):
        seguranca.auditar("certificados.chave", "ok", request.remote_addr or "", g.user.username,
                          f"exportou {fmt} do certificado #{cid} {r['nome']}"[:200], request.path)
    return _download(dados, request.form.get("nome_ficheiro") or nome, mime)


@bp.route("/<int:cid>/apagar", methods=["POST"])
@auth.requires("certificados.gerir")
def apagar(cid):
    r = certs.obter(cid) or abort(404)
    certs.apagar(cid)
    seguranca.auditar("certificados.apagar", "ok", request.remote_addr or "", g.user.username,
                      f"certificado #{cid} {r['nome']}"[:200], request.path)
    flash(f"Certificado {r['nome']} apagado.", "ok")
    return redirect(url_for("certificados.lista"))


# ============================================================================ servidores
@bp.route("/servidores")
@auth.requires(MODULO.acesso)
def servidores():
    f = {k: (request.args.get(k) or "").strip() for k in ("grupo", "dominio", "estado", "q")}
    grupos, dominios = certs.grupos_e_dominios()
    return render_template("certificados/servidores.html", es=certs.listar_endpoints(f), tipos=certs.TIPOS_SERVIDOR,
                           f=f, grupos=grupos, dominios=dominios, total=len(certs.listar_endpoints()),
                           pode=g.user.can("certificados.servidores"), pode_gerir=g.user.can("certificados.gerir"),
                           editar=_editar(request.args.get("editar", type=int)))


def _editar(eid):
    e = certs.obter_endpoint(eid or 0)
    if e:
        import json
        try:
            e["aliases_l"] = json.loads(e.get("aliases") or "[]")
        except ValueError:
            e["aliases_l"] = []
    return e


@bp.route("/servidores/guardar", methods=["POST"])
@bp.route("/servidores/<int:eid>/guardar", methods=["POST"])
@auth.requires("certificados.servidores")
def servidor_guardar(eid=None):
    try:
        novo = certs.guardar_endpoint(request.form, eid)
        flash("Servidor guardado; a verificar o certificado.", "ok")
        return redirect(url_for("certificados.servidores", verificar=novo))
    except certs.ErroCert as exc:
        flash(str(exc), "error")
    return redirect(url_for("certificados.servidores"))


@bp.route("/servidores/<int:eid>/verificar", methods=["POST"])
@auth.requires(MODULO.acesso)
def servidor_verificar(eid):
    try:
        e = certs.verificar_endpoint(eid)
        return jsonify(ok=True, erro=e.get("erro") or "")
    except certs.ErroCert as exc:
        return _json_erro(exc)


@bp.route("/servidores/verificar", methods=["POST"])
@auth.requires(MODULO.acesso)
def servidores_verificar():
    """Arranca a verificacao em segundo plano (todos, ou ids=1,2); o progresso vem de /servidores/verificar/estado."""
    ids = [int(x) for x in (request.form.get("ids") or "").split(",") if x.strip().isdigit()]
    if not ids and not g.user.can("certificados.servidores"):
        return _json_erro(certs.ErroCert("Sem permissão para verificar todos os servidores."))
    return jsonify(ok=True, **certs.verificar_em_fundo(ids or None, g.user.username))


@bp.route("/servidores/verificar/estado")
@auth.requires(MODULO.acesso)
def servidores_verificar_estado():
    return jsonify(ok=True, **certs.progresso_verificacao())


@bp.route("/servidores/<int:eid>/apagar", methods=["POST"])
@auth.requires("certificados.servidores")
def servidor_apagar(eid):
    certs.apagar_endpoint(eid)
    flash("Servidor removido da lista.", "ok")
    return redirect(url_for("certificados.servidores"))


@bp.route("/servidores/<int:eid>/guardar-certificado", methods=["POST"])
@auth.requires("certificados.gerir")
def servidor_importar(eid):
    try:
        cid = certs.guardar_do_servidor(eid, g.user.username)
        flash("Certificado do servidor guardado no portal (sem a chave privada).", "ok")
        return redirect(url_for("certificados.detalhe", cid=cid))
    except certs.ErroCert as exc:
        flash(str(exc), "error")
        return redirect(url_for("certificados.servidores"))


# ============================================================================ ferramentas
@bp.route("/ferramentas")
@auth.requires(MODULO.acesso)
def ferramentas():
    return render_template("certificados/ferramentas.html", tool=request.args.get("t") or "")


def _texto(campo: str):
    f = request.files.get(campo + "_f")
    if f and f.filename:
        return f.read(MAX_FICH)
    return request.form.get(campo) or ""


@bp.route("/ferramentas/api", methods=["POST"])
@auth.requires(MODULO.acesso)
def ferramentas_api():
    t = request.form.get("tool")
    pw = request.form.get("password") or ""
    try:
        if t == "checker":
            return jsonify(ok=True, **certs.ferramenta_checker(request.form.get("host") or "", int(request.form.get("porta") or 443),
                                                              request.form.get("sni") or ""))
        if t == "csr":
            return jsonify(ok=True, **certs.ferramenta_csr(_texto("texto")))
        if t == "decoder":
            f = request.files.get("texto_f")
            dados = f.read(MAX_FICH) if f and f.filename else (request.form.get("texto") or "")
            return jsonify(ok=True, **certs.ferramenta_decoder(dados, pw))
        if t == "matcher":
            return jsonify(ok=True, **certs.ferramenta_matcher(_texto("a"), _texto("b"), pw))
    except (certs.ErroCert, ValueError) as exc:
        return _json_erro(exc)
    return _json_erro("ferramenta desconhecida")


@bp.route("/ferramentas/converter", methods=["POST"])
@auth.requires(MODULO.acesso)
def ferramentas_converter():
    blobs = [x.read(MAX_FICH) for x in request.files.getlist("ficheiro") if x and x.filename]
    blobs.append((request.form.get("texto") or "").encode())
    try:
        out, nome, mime = certs.ferramenta_converter(blobs, request.form.get("password") or "", request.form.get("para") or "pem",
                                                     request.form.get("password_saida") or "", request.form.get("formato_chave") or "tradicional",
                                                     request.form.get("alias") or "tomcat")
    except (certs.ErroCert, ValueError) as exc:
        return _json_erro(exc)
    return _download(out, nome, mime)
