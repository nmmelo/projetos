"""Modulo GitLab: repositorios Git (Ansible) clonados no servidor do portal, com editor, publicar (commit +
push), pull, branches, vault e verificacoes do Ansible.

Os comandos git/ansible correm com o utilizador do servico do portal, ou com outro utilizador do sistema
(utilizador_so) por 'sudo -n -u <utilizador>' (regra no sudoers: ver pagina do repositorio). As credenciais
(token HTTPS ou chave SSH) e a password do vault ficam cifradas na BD do portal e so passam ao git/ansible
por variaveis de ambiente ou ficheiros temporarios 0600 apagados no fim (nunca na linha de comandos).
"""
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading

from . import crypto, settings, store

log = logging.getLogger(__name__)

NOME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}$")
BRANCH_RE = re.compile(r"^(?!.*\.\.)(?!/)(?!.*//)[A-Za-z0-9._/-]{1,200}(?<!/)(?<!\.lock)$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
URL_RE = re.compile(r"^(https?://[^\s'\"]+|ssh://[^\s'\"]+|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s'\"]+)$")
PROIBIDAS = ("/", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/proc", "/sys", "/dev", "/root", "/var",
             "/opt", "/home", "/srv", "/tmp", "/run")
MAX_FICH = 2 * 1024 * 1024
MAX_ARVORE = 8000
TEXTO_EXT = (".yml", ".yaml", ".j2", ".jinja", ".jinja2", ".cfg", ".ini", ".txt", ".md", ".json", ".sh", ".py", ".conf",
             ".service", ".xml", ".sql", ".ps1", ".toml", ".env", ".csv", ".repo", ".pem", ".crt", ".properties", "")


class ErroGit(Exception):
    pass


def base_pasta() -> str:
    return os.path.join(settings.DATA_DIR, "git")


def ferramentas() -> dict:
    """git e ansible disponiveis (o ansible-core vem do venv do portal: requirements.txt)."""
    venv_bin = os.path.dirname(sys.executable)
    def onde(n):
        p = os.path.join(venv_bin, n)
        return p if os.access(p, os.X_OK) else shutil.which(n)
    out = {"git": shutil.which("git"), "ansible-playbook": onde("ansible-playbook"), "ansible-vault": onde("ansible-vault"),
           "ansible-inventory": onde("ansible-inventory"), "ansible-lint": onde("ansible-lint")}
    try:
        out["git_versao"] = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=10).stdout.strip() \
            if out["git"] else ""
    except (OSError, subprocess.SubprocessError):
        out["git_versao"] = ""
    out["ansible_versao"], out["ansible_erro"] = "", ""
    if out["ansible-playbook"]:
        try:
            # o servico do portal costuma ter LANG vazio e um HOME sem escrita: o ansible recusa-se a arrancar
            p = subprocess.run([out["ansible-playbook"], "--version"], capture_output=True, text=True, timeout=60,
                               env=ambiente_ansible())
            if p.returncode == 0 and p.stdout.strip():
                out["ansible_versao"] = p.stdout.splitlines()[0]
            else:
                out["ansible_erro"] = ((p.stderr or p.stdout).strip().splitlines() or [f"código {p.returncode}"])[-1][:300]
        except (OSError, subprocess.SubprocessError) as exc:
            out["ansible_erro"] = str(exc)[:300]
    return out


def ambiente_ansible(base: dict | None = None) -> dict:
    """Ambiente para correr o ansible com o utilizador do portal: locale UTF-8 e pastas de trabalho em data/ansible."""
    env = dict(base if base is not None else {k: v for k, v in os.environ.items() if k in ("PATH", "TZ", "USER", "HOME")})
    env.update(LC_ALL="C.UTF-8", LANG="C.UTF-8", ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0")
    casa = os.path.join(settings.DATA_DIR, "ansible")
    try:
        os.makedirs(os.path.join(casa, "tmp"), exist_ok=True)
        env.update(ANSIBLE_HOME=casa, ANSIBLE_LOCAL_TEMP=os.path.join(casa, "tmp"))
    except OSError:
        pass
    env["PATH"] = os.path.dirname(sys.executable) + ":" + env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


# ============================================================================ repositorios (BD)
def listar() -> list[dict]:
    with store.tx() as t:
        rs = t.all("SELECT * FROM git_repos ORDER BY nome")
    return [_publico(r) for r in rs]


def obter(rid: int, segredos: bool = False) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT * FROM git_repos WHERE id = ?", (rid,))
    if not r:
        return None
    return r if segredos else _publico(r)


def _publico(r: dict) -> dict:
    d = {k: v for k, v in r.items() if not k.endswith("_enc")}
    d["tem_token"] = bool(r.get("token_enc"))
    d["tem_chave"] = bool(r.get("ssh_key_enc"))
    d["tem_vault"] = bool(r.get("vault_enc"))
    try:
        d["estado"] = json.loads(r.get("estado") or "{}")
    except ValueError:
        d["estado"] = {}
    d["clonado"] = os.path.isdir(os.path.join(r["pasta"], ".git"))
    return d


def validar(f, rid: int | None = None) -> dict:
    g = lambda k: str(f.get(k) or "").strip()  # noqa: E731
    d = {"nome": g("nome"), "url": g("url"), "branch": g("branch") or "main", "pasta": g("pasta").rstrip("/"),
         "auth_tipo": g("auth_tipo") or "token", "git_user": g("git_user")[:100], "tls_verificar": 0 if f.get("tls_inseguro") else 1,
         "autor_nome": g("autor_nome")[:100], "autor_email": g("autor_email")[:200], "utilizador_so": g("utilizador_so"),
         "inventario": g("inventario")[:500], "ansible_user": g("ansible_user")[:100], "descricao": g("descricao")[:500]}
    if not NOME_RE.match(d["nome"]):
        raise ErroGit("Nome inválido (letras, números, espaço, . _ -).")
    if not URL_RE.match(d["url"]):
        raise ErroGit("Endereço do repositório inválido (https://gitlab.exemplo/grupo/projeto.git ou git@gitlab.exemplo:grupo/projeto.git).")
    if "@" in d["url"].split("://", 1)[-1].split("/", 1)[0] and d["url"].startswith("http"):
        raise ErroGit("Não ponha o utilizador/token no endereço: use os campos de autenticação.")
    if not BRANCH_RE.match(d["branch"]):
        raise ErroGit("Branch inválido.")
    if d["auth_tipo"] not in ("token", "ssh", "nenhuma"):
        raise ErroGit("Autenticação inválida.")
    if d["utilizador_so"] and not USER_RE.match(d["utilizador_so"]):
        raise ErroGit("Utilizador do sistema inválido.")
    if not d["pasta"]:
        d["pasta"] = os.path.join(base_pasta(), re.sub(r"[^A-Za-z0-9._-]+", "-", d["nome"]).strip("-").lower())
    p = os.path.realpath(d["pasta"])
    if not os.path.isabs(d["pasta"]) or p in PROIBIDAS or any(p == x or p.startswith(x + "/") for x in ("/etc", "/usr", "/boot", "/proc", "/sys", "/dev", "/bin", "/sbin", "/lib")):
        raise ErroGit("Pasta inválida: indique um caminho absoluto próprio (ex. /srv/ansible/infra ou deixe vazio).")
    d["pasta"] = p
    if d["autor_email"] and not re.match(r"^[^@\s]+@[^@\s]+$", d["autor_email"]):
        raise ErroGit("Email do autor inválido.")
    if d["inventario"] and (d["inventario"].startswith("/") or ".." in d["inventario"].split("/")):
        raise ErroGit("Inventário: caminho relativo à raiz do repositório (ex. inventories/producao/hosts.yml).")
    with store.tx() as t:
        outro = t.one("SELECT id FROM git_repos WHERE (nome = ? OR pasta = ?) AND id <> ?", (d["nome"], d["pasta"], rid or 0))
    if outro:
        raise ErroGit("Já existe um repositório com esse nome ou essa pasta.")
    return d


def guardar(f, por: str, rid: int | None = None) -> int:
    d = validar(f, rid)
    for campo, chave in (("token", "token_enc"), ("ssh_key", "ssh_key_enc"), ("vault", "vault_enc")):
        v = str(f.get(campo) or "")
        if campo == "ssh_key":
            v = v.strip().replace("\r\n", "\n") + ("\n" if v.strip() else "")
        if v.strip():
            d[chave] = crypto.encrypt(v.strip() if campo != "ssh_key" else v)
        elif f.get("limpar_" + campo):
            d[chave] = ""
    with store.tx() as t:
        if rid:
            t.update("git_repos", rid, d)
        else:
            d.update(criado_em=store.now(), criado_por=por, estado="{}")
            rid = t.insert("git_repos", d)
    return rid


def apagar(rid: int, apagar_pasta: bool) -> None:
    r = obter(rid)
    if not r:
        return
    with store.tx() as t:
        t.run("DELETE FROM git_repos WHERE id = ?", (rid,))
        t.run("DELETE FROM git_ops WHERE repo_id = ?", (rid,))
    if apagar_pasta and r["pasta"].startswith(base_pasta() + "/") and os.path.isdir(r["pasta"]):
        shutil.rmtree(r["pasta"], ignore_errors=True)


def _estado(rid: int, **kw) -> None:
    r = obter(rid)
    if r:
        e = {**r["estado"], **kw}
        with store.tx() as t:
            t.run("UPDATE git_repos SET estado = ? WHERE id = ?", (json.dumps(e), rid))


# ============================================================================ execucao de comandos
# Credenciais HTTPS: helper "inline" do git (corre por 'sh -c', sem executar ficheiros: o /tmp pode ser noexec e o
# outro utilizador nao le ficheiros do portal); o token so existe na variavel de ambiente PORTAL_GIT_TOKEN.
_HELPER = ('!f() { test "$1" = get || return 0; printf "username=%s\\npassword=%s\\n" '
           '"$PORTAL_GIT_USER" "$PORTAL_GIT_TOKEN"; }; f')


class _Ctx:
    """Ambiente de um comando: credenciais em variaveis/ficheiros temporarios (apagados no fim)."""

    def __init__(self, r: dict):
        self.r, self.tmp = r, tempfile.mkdtemp(prefix="portal-git-")
        os.chmod(self.tmp, 0o711 if r.get("utilizador_so") else 0o700)
        self.env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ", "HOME", "USER")}
        self.env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8", LANG="C.UTF-8", GIT_EDITOR="true", ANSIBLE_FORCE_COLOR="0",
                        ANSIBLE_NOCOLOR="1", PYTHONUNBUFFERED="1")
        self.env["PATH"] = os.path.dirname(sys.executable) + ":" + self.env.get("PATH", "/usr/bin:/bin")
        if not r.get("utilizador_so"):      # com sudo -u -H o ansible usa o HOME desse utilizador
            self.env = ambiente_ansible(self.env)
        if r.get("autor_nome"):
            self.env.update(GIT_AUTHOR_NAME=r["autor_nome"], GIT_COMMITTER_NAME=r["autor_nome"])
        if r.get("autor_email"):
            self.env.update(GIT_AUTHOR_EMAIL=r["autor_email"], GIT_COMMITTER_EMAIL=r["autor_email"])
        if not r.get("tls_verificar", 1):
            self.env["GIT_SSL_NO_VERIFY"] = "1"
        self.git_cfg: list = []
        if r.get("auth_tipo") == "token" and r.get("token_enc"):
            self.git_cfg = ["-c", "credential.helper=", "-c", f"credential.helper={_HELPER}"]
            self.env.update(PORTAL_GIT_USER=r.get("git_user") or "oauth2", PORTAL_GIT_TOKEN=crypto.decrypt(r["token_enc"]))
        if r.get("auth_tipo") == "ssh" and r.get("ssh_key_enc") and not r.get("utilizador_so"):
            k = self._ficheiro("id_chave", crypto.decrypt(r["ssh_key_enc"]), 0o600)
            kh = os.path.join(self.tmp, "known_hosts")
            self.env["GIT_SSH_COMMAND"] = (f"ssh -i {k} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new "
                                           f"-o UserKnownHostsFile={kh} -o BatchMode=yes")
        elif r.get("auth_tipo") == "ssh":
            # outro utilizador do sistema: um ficheiro do portal (0600) nao lhe e legivel; usa as chaves de ~/.ssh dele
            self.env["GIT_SSH_COMMAND"] = "ssh -o StrictHostKeyChecking=accept-new -o BatchMode=yes"
        # password do vault: para o ansible-playbook/inventory vai pelo stdin (--vault-password-file /dev/stdin)
        self.vault = crypto.decrypt(r["vault_enc"]) if r.get("vault_enc") else ""

    def _ficheiro(self, nome, conteudo, modo) -> str:
        p = os.path.join(self.tmp, nome)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, modo)
        with os.fdopen(fd, "w") as f:
            f.write(conteudo)
        return p

    def cmd(self, args: list) -> list:
        u = self.r.get("utilizador_so")
        if not u:
            return args
        manter = ",".join(k for k in self.env if k.startswith(("GIT_", "PORTAL_", "ANSIBLE_", "LC_", "LANG", "PYTHON")))
        return ["sudo", "-n", "-u", u, "-H", f"--preserve-env={manter}"] + args

    def fechar(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def _git(r: dict, args: list, ctx: _Ctx | None = None, timeout: int = 120, cwd: str | None = None,
         entrada: str | None = None) -> tuple[int, str]:
    proprio = ctx is None
    ctx = ctx or _Ctx(r)
    try:
        base = ["git", "-c", f"safe.directory={r['pasta']}", "-c", "core.quotepath=off"] + ctx.git_cfg
        if args and (args[0] == "clone" or args[0] == "ls-remote" and not os.path.isdir(os.path.join(r["pasta"], ".git"))):
            cmd = base + args
        else:
            cmd = base + ["-C", r["pasta"]] + args
        p = subprocess.run(ctx.cmd(cmd), capture_output=True, text=True, timeout=timeout, env=ctx.env, cwd=cwd or "/",
                           input=entrada)
        return p.returncode, (p.stdout + p.stderr).replace(ctx.env.get("PORTAL_GIT_TOKEN") or "\0", "******")
    except FileNotFoundError as exc:
        return 127, f"{exc.filename or 'git'}: não encontrado"
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0]}: sem resposta em {timeout} s"
    except OSError as exc:
        return 127, f"git: {exc}"
    finally:
        if proprio:
            ctx.fechar()


def git_ok(r: dict, args: list, **kw) -> str:
    rc, out = _git(r, args, **kw)
    if rc != 0:
        raise ErroGit(out.strip() or f"git {args[0]} falhou ({rc})")
    return out


# ============================================================================ operacoes em segundo plano
_travas: dict = {}


def _trava(rid) -> threading.Lock:
    return _travas.setdefault(rid, threading.Lock())


def op_em_curso(rid: int) -> dict | None:
    with store.tx() as t:
        return t.one("SELECT * FROM git_ops WHERE repo_id = ? AND estado = 'EM CURSO' AND inicio >= ? ORDER BY id DESC",
                     (rid, store.ago(minutes=30)))


def op_obter(oid: int) -> dict | None:
    with store.tx() as t:
        return t.one("SELECT * FROM git_ops WHERE id = ?", (oid,))


def op_lista(rid: int, n: int = 30) -> list[dict]:
    with store.tx() as t:
        return t.all(f"SELECT id, op, descricao, estado, inicio, fim, por FROM git_ops WHERE repo_id = ? ORDER BY id DESC LIMIT {int(n)}",
                     (rid,))


def lancar(rid: int, op: str, descricao: str, por: str, fn, *args) -> int:
    """Corre fn(r, linha, *args) numa thread; as linhas ficam em git_ops.output. Uma operacao de cada vez por repo."""
    if op_em_curso(rid):
        raise ErroGit("Já há uma operação a correr neste repositório: espere que termine.")
    with store.tx() as t:
        oid = t.insert("git_ops", {"repo_id": rid, "op": op, "descricao": descricao[:500], "estado": "EM CURSO",
                                   "output": "", "inicio": store.now(), "por": por})
    linhas: list[str] = []

    def linha(s: str):
        linhas.extend(str(s).rstrip("\n").splitlines() or [""])
        with store.tx() as t:
            t.run("UPDATE git_ops SET output = ? WHERE id = ?", ("\n".join(linhas[-4000:]), oid))

    def corre():
        estado = "OK"
        with _trava(rid):
            try:
                r = obter(rid, segredos=True)
                fn(r, linha, *args)
            except ErroGit as exc:
                linha(f"ERRO: {exc}")
                estado = "ERRO"
            except Exception as exc:  # noqa: BLE001
                log.exception("git op")
                linha(f"ERRO: {exc}")
                estado = "ERRO"
        with store.tx() as t:
            t.run("UPDATE git_ops SET estado = ?, fim = ?, output = ? WHERE id = ?",
                  (estado, store.now(), "\n".join(linhas[-4000:]), oid))
    threading.Thread(target=corre, daemon=True, name=f"git-{op}-{rid}").start()
    return oid


def _passo(r, linha, args, ctx=None, timeout=600, falha_ok=False) -> tuple[int, str]:
    linha("$ git " + " ".join(args))
    rc, out = _git(r, args, ctx=ctx, timeout=timeout)
    if out.strip():
        linha(out.rstrip())
    if rc != 0 and not falha_ok:
        raise ErroGit(f"git {args[0]} terminou com o código {rc}")
    return rc, out


def op_clonar(r, linha):
    p = r["pasta"]
    if os.path.isdir(os.path.join(p, ".git")):
        linha(f"{p} já é um repositório git: a atualizar a origem e o branch")
        _passo(r, linha, ["remote", "set-url", "origin", r["url"]])
        _passo(r, linha, ["fetch", "--prune", "origin"])
        return
    if os.path.isdir(p) and os.listdir(p):
        raise ErroGit(f"A pasta {p} existe e não está vazia.")
    if r.get("utilizador_so"):
        # o git do outro utilizador cria a pasta; uma vazia criada pelo portal (tentativa anterior) atrapalha
        if os.path.isdir(p) and os.stat(p).st_uid == os.getuid():
            os.rmdir(p)
        if not os.path.isdir(os.path.dirname(p)):
            _fs(r, ["mkdir", "-p", os.path.dirname(p)], lambda: os.makedirs(os.path.dirname(p)))
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
    linha(f"$ git clone --branch {r['branch']} {r['url']} {p}")
    rc, out = _git(r, ["clone", "--branch", r["branch"], "--origin", "origin", r["url"], p], timeout=1800)
    linha(out.rstrip())
    if rc != 0:
        if r.get("utilizador_so") and ("could not create work tree" in out.lower() or "could not create leading" in out.lower()
                                       or re.search(r"(mkdir|create).*permission denied", out.lower())):
            u = r["utilizador_so"]
            linha(f"Permissões do caminho (o utilizador {u} tem de atravessar cada pasta e escrever na última):")
            for x in _permissoes(os.path.dirname(p)):
                linha("  " + x)
            raise ErroGit(f"O utilizador {u} não pode criar {p}. No servidor: 'sudo ./instalar.sh --gitlab <instância> on {u}' "
                          f"(ACL em data/git; o --status diz se {u} já consegue escrever lá). Alternativa sem ACL: "
                          f"'sudo install -d -o {u} -g {u} -m 0755 /srv/ansible' e, na configuração do repositório, "
                          f"pasta /srv/ansible/{os.path.basename(p)}.")
        _diagnostico_se_acesso(r, linha, out)
        raise ErroGit(_explicar(out) or f"git clone terminou com o código {rc}")
    _estado(r["id"], fetch_em=store.now(), fetch_erro="")
    linha("clonado.")


def _permissoes(p: str) -> list[str]:
    """Como o 'namei -l': modo, dono e grupo de cada pasta do caminho ('+' = tem ACL)."""
    import grp
    import pwd
    out, atual = [], "/"
    for parte in [""] + [x for x in p.split("/") if x]:
        atual = os.path.join(atual, parte) if parte else "/"
        try:
            st = os.stat(atual)
        except OSError as exc:
            out.append(f"?????????? {atual} ({exc.strerror})")
            break
        try:
            acl = "+" if "system.posix_acl_access" in os.listxattr(atual) else " "
        except OSError:
            acl = " "
        try:
            dono = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            dono = str(st.st_uid)
        try:
            grupo = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            grupo = str(st.st_gid)
        out.append(f"{stat.filemode(st.st_mode)}{acl} {dono:<10} {grupo:<10} {atual}")
    return out


def op_fetch(r, linha):
    rc, out = _passo(r, linha, ["fetch", "--prune", "origin"], falha_ok=True, timeout=300)
    if rc != 0 and "cannot change to" in out.lower():
        linha(f"Permissões do caminho (o utilizador {r.get('utilizador_so') or 'do portal'} tem de atravessar cada pasta):")
        for x in _permissoes(r["pasta"]):
            linha("  " + x)
    _estado(r["id"], fetch_em=store.now(), fetch_erro="" if rc == 0 else (_explicar(out) or out.strip()[-300:]))
    if rc != 0:
        _diagnostico_se_acesso(r, linha, out)
        raise ErroGit(_explicar(out) or "fetch falhou")
    st = status(r)
    linha(f"{st['branch']}: {st['behind']} commit(s) por puxar, {st['ahead']} por enviar")


def op_pull(r, linha):
    _passo(r, linha, ["fetch", "--prune", "origin"], timeout=300)
    st = status(r)
    if not st["upstream"]:
        raise ErroGit(f"O branch {st['branch']} não existe na origem (ainda não foi publicado).")
    if st["behind"] == 0:
        linha("já está atualizado.")
        return
    if st["ahead"] == 0:
        rc, out = _passo(r, linha, ["merge", "--ff-only", st["upstream"]], falha_ok=True)
        if rc != 0:
            raise ErroGit("Não foi possível atualizar: há alterações locais nos mesmos ficheiros. Publique-as ou "
                          "desfaça-as primeiro.\n" + out.strip()[-500:])
    else:
        rc, out = _passo(r, linha, ["rebase", "--autostash", st["upstream"]], falha_ok=True)
        if rc != 0:
            _git(r, ["rebase", "--abort"])
            raise ErroGit("Conflito entre os commits locais e os da origem: o pull foi anulado (nada mudou). "
                          "Resolva fora do portal ou desfaça os commits locais.\n" + out.strip()[-500:])
    _estado(r["id"], fetch_em=store.now(), fetch_erro="")
    linha(f"atualizado: {st['behind']} commit(s) recebidos.")


def op_publicar(r, linha, mensagem: str, ficheiros: list):
    if ficheiros:
        _passo(r, linha, ["add", "-A", "--"] + ficheiros)
    else:
        _passo(r, linha, ["add", "-A"])
    rc, out = _git(r, ["diff", "--cached", "--quiet"])
    if rc == 0:
        linha("nada para publicar (sem alterações).")
    else:
        if not r.get("autor_nome") or not r.get("autor_email"):
            raise ErroGit("Defina o nome e o email do autor dos commits na configuração do repositório.")
        _passo(r, linha, ["commit", "-m", mensagem])
    st = status(r)
    if st["upstream"]:
        rc, out = _passo(r, linha, ["push", "origin", f"HEAD:{st['branch']}"], falha_ok=True, timeout=600)
    else:
        rc, out = _passo(r, linha, ["push", "-u", "origin", st["branch"]], falha_ok=True, timeout=600)
    if rc != 0:
        if "rejected" in out or "non-fast-forward" in out or "fetch first" in out:
            raise ErroGit("A origem tem commits que não estão aqui: faça Pull primeiro (o commit local fica guardado).")
        _diagnostico_se_acesso(r, linha, out)
        raise ErroGit(_explicar(out) or "push falhou (o commit local fica guardado: tente publicar de novo)")
    _estado(r["id"], fetch_em=store.now(), fetch_erro="")
    linha("publicado.")


def _correr_com_stdin(cmd: list, texto: str, **kw) -> subprocess.CompletedProcess:
    """Como subprocess.run(input=texto), mas o stdin e um pipe com permissao de leitura para os outros: com
    'sudo -u <outro>' o ansible reabre /dev/stdin (--vault-password-file /dev/stdin) e um pipe 0600 do portal da
    'Permission denied'. So o proprio processo (ou root) chega ao pipe por /proc/<pid>/fd."""
    rp, wp = os.pipe()
    try:
        os.fchmod(rp, 0o604)
        dados = texto.encode()
        if len(dados) > 60000:
            raise ErroGit("stdin demasiado grande")
        os.write(wp, dados)
        os.close(wp)
        wp = -1
        return subprocess.run(cmd, stdin=rp, capture_output=True, text=True, **kw)
    finally:
        os.close(rp)
        if wp >= 0:
            os.close(wp)


def op_ansible(r, linha, tipo: str, alvo: str):
    """Verificacoes do Ansible: sintaxe de um playbook, hosts do inventario, tarefas de um playbook."""
    fz = ferramentas()
    if not fz["ansible-playbook"]:
        raise ErroGit("O ansible não está instalado no servidor do portal (ansible-core no requirements.txt: "
                      "./instalar.sh --atualizar <instância>).")
    ctx = _Ctx(r)
    try:
        inv = ["-i", r["inventario"]] if r.get("inventario") else []
        vault = ["--vault-password-file", "/dev/stdin"] if ctx.vault else []
        usr = ["-u", r["ansible_user"]] if r.get("ansible_user") else []
        if tipo == "sintaxe":
            cmd = [fz["ansible-playbook"], "--syntax-check"] + inv + vault + [alvo]
        elif tipo == "tarefas":
            cmd = [fz["ansible-playbook"], "--list-tasks", "--list-tags"] + inv + vault + [alvo]
        elif tipo == "hosts":
            cmd = [fz["ansible-playbook"], "--list-hosts"] + inv + vault + usr + [alvo]
        elif tipo == "lint":
            if not fz["ansible-lint"]:
                raise ErroGit("ansible-lint não está instalado (pip install ansible-lint no venv do portal)")
            cmd = [fz["ansible-lint"], "--nocolor", alvo]
        else:
            raise ErroGit("verificação desconhecida")
        linha("$ " + " ".join(os.path.basename(c) if i == 0 else c for i, c in enumerate(cmd)))
        p = _correr_com_stdin(ctx.cmd(cmd), (ctx.vault + "\n") if ctx.vault else "", env=ctx.env, cwd=r["pasta"], timeout=600)
        linha((p.stdout + p.stderr).rstrip() or "(sem output)")
        if p.returncode != 0:
            raise ErroGit(f"terminou com o código {p.returncode}")
    finally:
        ctx.fechar()


# ============================================================================ diagnostico do acesso (API do GitLab)
NIVEIS = {0: "sem acesso", 5: "Minimal", 10: "Guest", 15: "Planner", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}


def _api_gitlab(r: dict, caminho: str):
    import ssl
    import urllib.error
    import urllib.request
    m = re.match(r"^(https?://[^/]+)/(.+?)(?:\.git)?/?$", r["url"])
    if not m:
        raise ErroGit("o diagnóstico só funciona com endereços https://")
    ctx = ssl.create_default_context()
    if not r.get("tls_verificar", 1):
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    cab = {"Accept": "application/json"}
    if r.get("auth_tipo") == "token" and r.get("token_enc"):
        cab["PRIVATE-TOKEN"] = crypto.decrypt(r["token_enc"])
    req = urllib.request.Request(m.group(1) + "/api/v4/" + caminho.replace("{projeto}", urllib.request.quote(m.group(2), safe="")),
                                 headers=cab)
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as exc:
        try:
            corpo = json.loads(exc.read().decode() or "null")
        except ValueError:
            corpo = None
        return exc.code, corpo


def diagnostico(r: dict) -> list[str]:
    """Quem e o dono do token, que ambitos tem e que papel tem no projeto (API v4 do GitLab)."""
    out = []
    if r.get("auth_tipo") != "token" or not r.get("token_enc"):
        return ["(diagnóstico pela API só com autenticação por token)"]
    try:
        st, tok = _api_gitlab(r, "personal_access_tokens/self")
        if st == 200 and isinstance(tok, dict):
            out.append(f"token: '{tok.get('name')}', âmbitos {', '.join(tok.get('scopes') or []) or '-'}, "
                       f"expira {tok.get('expires_at') or 'nunca'}{'' if tok.get('active', True) else ', INATIVO'}")
            if not {"read_repository", "write_repository", "api"} & set(tok.get("scopes") or []):
                out.append("  -> falta o âmbito read_repository (e write_repository para publicar)")
        elif st == 401:
            return out + ["token recusado pelo GitLab (401): inválido, expirado ou revogado"]
        st, u = _api_gitlab(r, "user")
        if st == 200 and isinstance(u, dict):
            out.append(f"utilizador do token: {u.get('username')}" + (" (bot de projeto/grupo)" if u.get("bot") else ""))
            if r.get("git_user") and u.get("username") and r["git_user"] not in (u["username"], "oauth2"):
                out.append(f"  (o campo 'Utilizador do GitLab' diz {r['git_user']}: com token não importa, conta o dono do token)")
        st, pr = _api_gitlab(r, "projects/{projeto}")
        if st == 200 and isinstance(pr, dict):
            perm = pr.get("permissions") or {}
            nv = max((perm.get("project_access") or {}).get("access_level", 0), (perm.get("group_access") or {}).get("access_level", 0))
            out.append(f"projeto {pr.get('path_with_namespace')}: visibilidade {pr.get('visibility')}, papel do token "
                       f"{NIVEIS.get(nv, nv)} ({nv}); branch por omissão {pr.get('default_branch')}")
            if nv < 20:
                out.append("  -> para clonar é preciso pelo menos Reporter; para publicar, Developer (Maintainer em branches protegidos)")
            elif nv < 30:
                out.append("  -> chega para clonar e pull; para publicar é preciso Developer ou Maintainer")
            if pr.get("repository_access_level") == "private" and nv < 20:
                out.append("  -> o repositório do projeto está restrito a membros")
        elif st == 404:
            out.append("projeto não encontrado com este token (404): o dono do token não é membro do projeto nem do grupo, "
                       "ou o endereço está errado")
        elif st:
            out.append(f"projeto: resposta {st} da API")
    except ErroGit as exc:
        out.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - rede, TLS
        out.append(f"API do GitLab indisponível: {exc}")
    return out


def _diagnostico_se_acesso(r: dict, linha, out: str) -> None:
    o = out.lower()
    if any(x in o for x in ("error: 403", "error: 401", "not allowed to", "authentication failed", "access denied")):
        linha("--- diagnóstico do acesso (API do GitLab) ---")
        for x in diagnostico(r):
            linha(x)


def op_testar(r, linha):
    linha(f"$ git ls-remote {r['url']}")
    rc, out = _git(r, ["ls-remote", "--heads", r["url"]], timeout=60, cwd="/")
    linha(out.rstrip() or "(sem output)")
    linha("--- diagnóstico do acesso (API do GitLab) ---")
    for x in diagnostico(r):
        linha(x)
    if rc != 0:
        raise ErroGit(_explicar(out) or "sem acesso ao repositório")
    linha("acesso de leitura OK.")


def _explicar(out: str) -> str:
    o = out.lower()
    if "cannot change to" in o and "permission denied" in o:
        return ("O utilizador do sistema do repositório não consegue entrar na pasta do clone (permissões/ACL; acontece "
                "durante um ./instalar.sh --atualizar antigo). Ver GitLab → Preparação do servidor.")
    if "cannot exec" in o:
        return "O git não conseguiu executar um programa auxiliar (/tmp com noexec?): " + out.strip().splitlines()[0][:200]
    if "not allowed to download code" in o or "not allowed to push code" in o or "error: 403" in o or "returned error: 403" in o:
        return ("O GitLab aceitou o token mas recusou o acesso ao projeto (403): o dono do token não é membro do projeto/grupo "
                "ou tem só o papel Guest/Minimal (para ler é preciso Reporter; para publicar, Developer ou Maintainer se o "
                "branch for protegido), ou o token não tem o âmbito read_repository/write_repository. Ver o diagnóstico acima.")
    if "authentication failed" in o or "invalid username or password" in o or "http basic: access denied" in o:
        return "Autenticação recusada pelo GitLab: confirme o utilizador e o token (Personal/Project Access Token com read_repository / write_repository)."
    if "could not read username" in o or "terminal prompts disabled" in o:
        return "O GitLab pediu credenciais: configure o token (ou a chave SSH) no repositório."
    if "ssl certificate problem" in o or "unable to get local issuer" in o:
        return "Certificado do GitLab não confiável: instale a CA no servidor do portal ou marque 'não verificar o certificado'."
    if "permission denied (publickey)" in o:
        return "Chave SSH recusada: adicione a chave pública ao GitLab (Deploy key com escrita, ou chave do utilizador)."
    if "remote branch" in o and "not found" in o:
        return "O branch não existe no repositório remoto."
    if "could not resolve host" in o:
        return "O servidor do portal não resolve o nome do GitLab (DNS)."
    if "sudo: a password is required" in o or "sudo: a terminal is required" in o:
        return ("O sudo pediu password: o portal ainda não está autorizado a correr o git/ansible como o utilizador do sistema "
                "do repositório. No servidor: sudo ./instalar.sh --gitlab <instância> on <utilizador> "
                "(ou deixe o 'Utilizador do sistema' vazio para usar o do portal).")
    return ""


# ============================================================================ estado, ficheiros e arvore
def status(r: dict) -> dict:
    rc, out = _git(r, ["status", "--porcelain=v1", "-b", "-uall"], timeout=60)
    if rc != 0:
        raise ErroGit(out.strip() or "git status falhou")
    st = {"branch": "", "upstream": "", "ahead": 0, "behind": 0, "alterados": []}
    for ln in out.splitlines():
        if ln.startswith("## "):
            cab = ln[3:]
            m = re.match(r"(No commits yet on |Initial commit on )?([^.\s]+(?:\.(?!\.)[^.\s]*)*)(?:\.\.\.(\S+))?(?: \[(.*)\])?", cab)
            if m:
                st["branch"], st["upstream"] = m.group(2), m.group(3) or ""
                for parte in (m.group(4) or "").split(","):
                    parte = parte.strip()
                    if parte.startswith("ahead "):
                        st["ahead"] = int(parte[6:])
                    elif parte.startswith("behind "):
                        st["behind"] = int(parte[7:])
            if "HEAD (no branch)" in cab:
                st["branch"] = "HEAD"
        elif len(ln) > 3:
            x, y, cam = ln[0], ln[1], ln[3:]
            antigo = ""
            if " -> " in cam:
                antigo, cam = cam.split(" -> ", 1)
            tipo = "novo" if x == "?" or x == "A" else ("apagado" if "D" in (x, y) else ("renomeado" if x == "R" else "alterado"))
            st["alterados"].append({"caminho": cam.strip('"'), "antigo": antigo.strip('"'), "tipo": tipo, "xy": x + y})
    rc, out = _git(r, ["log", "-1", "--format=%h%x1f%an%x1f%ar%x1f%s%x1f%ci"], timeout=30)
    if rc == 0 and out.strip():
        h, a, quando, s, data = (out.strip().split("\x1f") + [""] * 5)[:5]
        st["ultimo"] = {"hash": h, "autor": a, "quando": quando, "assunto": s, "data": data[:16]}
    return st


def branches(r: dict) -> dict:
    rc, out = _git(r, ["for-each-ref", "--sort=-committerdate", "--format=%(refname)%1f%(objectname:short)%1f%(committerdate:relative)",
                       "refs/heads", "refs/remotes/origin"], timeout=30)
    loc, rem = [], []
    for ln in out.splitlines():
        n, h, q = (ln.split("\x1f") + ["", ""])[:3]
        if n.startswith("refs/heads/"):
            loc.append({"nome": n[11:], "hash": h, "quando": q})
        elif n.startswith("refs/remotes/origin/") and n != "refs/remotes/origin/HEAD":
            rem.append({"nome": n[20:], "hash": h, "quando": q})
    nomes = {b["nome"] for b in loc}
    return {"locais": loc, "remotos": [b for b in rem if b["nome"] not in nomes], "todos_remotos": rem}


def _caminho(r: dict, rel: str, existir: bool = True) -> str:
    rel = (rel or "").strip().lstrip("/")
    if not rel or "\0" in rel:
        raise ErroGit("Caminho inválido.")
    partes = rel.split("/")
    if ".." in partes or partes[0] == ".git":
        raise ErroGit("Caminho fora do repositório.")
    base = os.path.realpath(r["pasta"])
    p = os.path.realpath(os.path.join(base, rel))
    if not p.startswith(base + os.sep):
        raise ErroGit("Caminho fora do repositório.")
    if existir and not os.path.exists(p):
        raise ErroGit("O ficheiro não existe.")
    return p


def arvore(r: dict) -> list[dict]:
    base = r["pasta"]
    out = []
    for raiz, dirs, fichs in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        rel = os.path.relpath(raiz, base)
        rel = "" if rel == "." else rel
        for d in dirs:
            out.append({"p": f"{rel}/{d}" if rel else d, "d": 1})
        for f in sorted(fichs):
            fp = os.path.join(raiz, f)
            try:
                tam = os.lstat(fp).st_size
            except OSError:
                tam = 0
            out.append({"p": f"{rel}/{f}" if rel else f, "s": tam})
        if len(out) > MAX_ARVORE:
            break
    # ordem de arvore: cada pasta seguida do seu conteudo (pastas primeiro, depois ficheiros, por nome)
    out.sort(key=lambda x: [(0, c.lower()) for c in x["p"].split("/")[:-1]] + [(0 if x.get("d") else 1, x["p"].split("/")[-1].lower())])
    if len(out) > MAX_ARVORE:
        out.append({"p": "(…demasiados ficheiros: mostra os primeiros)", "x": 1})
    return out


def _hash(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:20]


def e_vault(b: bytes) -> bool:
    return b.lstrip()[:14] == b"$ANSIBLE_VAULT"


def ler(r: dict, rel: str, desencriptar: bool = False) -> dict:
    p = _caminho(r, rel)
    if os.path.isdir(p):
        raise ErroGit("É uma pasta.")
    if os.path.getsize(p) > MAX_FICH:
        raise ErroGit(f"Ficheiro com mais de {MAX_FICH // 1048576} MB: não abre no editor.")
    with open(p, "rb") as f:
        b = f.read()
    d = {"caminho": rel, "hash": _hash(b), "vault": e_vault(b), "tamanho": len(b), "binario": b"\0" in b[:8000]}
    if d["binario"]:
        d["conteudo"] = ""
        return d
    if d["vault"] and desencriptar:
        d["conteudo"] = vault_decifrar(r, b)
        d["desencriptado"] = True
    elif desencriptar and b"!vault" in b:
        d["conteudo"], d["inline"] = vault_inline_decifrar(r, b.decode("utf-8", errors="replace"))
        d["desencriptado"] = bool(d["inline"])
        d["so_leitura"] = True      # vista com os valores decifrados: nao se grava por cima
    else:
        d["conteudo"] = b.decode("utf-8", errors="replace")
    return d


def _vault_lib(r: dict):
    """VaultLib do ansible-core do venv do portal; None se nao estiver la (ex. ansible-core do apt/dnf)."""
    if not r.get("vault_enc"):
        raise ErroGit("Defina a password do vault na configuração do repositório.")
    try:
        from ansible.parsing.vault import VaultLib, VaultSecret
    except ImportError:
        return None
    return VaultLib([("default", VaultSecret(crypto.decrypt(r["vault_enc"]).encode()))])


def _vault_cli(r: dict, args: list, entrada: bytes = b"") -> bytes:
    """ansible-vault do sistema (apt/dnf), como o utilizador do portal: a password vai num pipe (/dev/fd/N), o texto
    pelo stdin/stdout; sem ficheiros temporarios nem sudo (so le o ficheiro do repositorio, que o portal le)."""
    av = ferramentas()["ansible-vault"]
    if not av:
        raise ErroGit("O ansible não está instalado no servidor do portal: ./instalar.sh --atualizar <instância> "
                      "(ansible-core no venv) ou apt/dnf install ansible-core.")
    rp, wp = os.pipe()
    try:
        os.write(wp, crypto.decrypt(r["vault_enc"]).encode() + b"\n")
        os.close(wp)
        wp = -1
        env = ambiente_ansible()
        p = subprocess.run([av] + args + ["--vault-password-file", f"/dev/fd/{rp}"], input=entrada, capture_output=True,
                           timeout=60, pass_fds=(rp,), env=env, cwd=r["pasta"])
    finally:
        os.close(rp)
        if wp >= 0:
            os.close(wp)
    if p.returncode != 0:
        raise ErroGit("ansible-vault: " + p.stderr.decode(errors="replace").strip()[-400:])
    return p.stdout


def vault_decifrar(r: dict, dados: bytes) -> str:
    try:
        lib = _vault_lib(r)
        if lib is None:
            return _vault_cli(r, ["decrypt", "--output", "-"], dados).decode("utf-8", errors="replace")
        return lib.decrypt(dados).decode("utf-8", errors="replace")
    except ErroGit:
        raise
    except Exception as exc:  # noqa: BLE001 - AnsibleError (password errada, formato)
        raise ErroGit(f"ansible-vault: {exc}") from None


def vault_cifrar(r: dict, texto: str) -> bytes:
    try:
        lib = _vault_lib(r)
        if lib is None:
            return _vault_cli(r, ["encrypt", "--output", "-"], texto.encode("utf-8"))
        return lib.encrypt(texto.encode("utf-8"))
    except ErroGit:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ErroGit(f"ansible-vault: {exc}") from None


def gravar(r: dict, rel: str, conteudo: str, base_hash: str | None, vault: bool = False) -> dict:
    """Guarda (com controlo de concorrencia pelo hash). vault=True: o conteudo vem desencriptado e volta a ser cifrado."""
    p = _caminho(r, rel, existir=False)
    if os.path.isdir(p):
        raise ErroGit("É uma pasta.")
    if os.path.exists(p):
        with open(p, "rb") as f:
            atual = f.read()
        if base_hash and _hash(atual) != base_hash:
            raise ErroGit("O ficheiro mudou desde que o abriu (pull ou outra pessoa): reabra-o antes de guardar.")
    elif base_hash:
        raise ErroGit("O ficheiro foi apagado entretanto.")
    if len(conteudo.encode()) > MAX_FICH:
        raise ErroGit("Conteúdo demasiado grande.")
    dados = conteudo.encode("utf-8")
    if vault:
        dados = vault_cifrar(r, conteudo)
        if not e_vault(dados):
            raise ErroGit("A cifragem do vault falhou: nada foi guardado.")
    _escrever(r, p, dados)
    return {"hash": _hash(dados), "avisos": validar_conteudo(rel, conteudo if not vault else "")}


def _fs(r: dict, cmd: list, local, entrada: bytes | None = None):
    """Operacao no disco: primeiro como o portal; sem permissao e com utilizador do sistema, 'sudo -n -u <u> <cmd>'."""
    try:
        return local()
    except PermissionError:
        u = r.get("utilizador_so")
        if not u:
            raise ErroGit(f"Sem permissão ({' '.join(cmd[:1] + cmd[-1:])}): a pasta tem de ser do utilizador do portal.") from None
        x = subprocess.run(["sudo", "-n", "-u", u] + cmd, input=entrada, capture_output=True, timeout=60)
        if x.returncode != 0:
            erro = x.stderr.decode(errors="replace").strip()
            raise ErroGit((_explicar(erro) or f"sudo -u {u} {cmd[0]}: {erro[-300:]}")) from None


def _escrever(r: dict, p: str, dados: bytes) -> None:
    d = os.path.dirname(p)
    if not os.path.isdir(d):
        _fs(r, ["mkdir", "-p", d], lambda: os.makedirs(d))

    def local():
        modo = stat.S_IMODE(os.stat(p).st_mode) if os.path.exists(p) else 0o644
        tmp = p + ".portal-tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(dados)
            os.chmod(tmp, modo)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    _fs(r, ["tee", p], local, entrada=dados)


def criar(r: dict, rel: str, pasta: bool) -> None:
    p = _caminho(r, rel, existir=False)
    if os.path.exists(p):
        raise ErroGit("Já existe.")
    if pasta:
        _fs(r, ["mkdir", "-p", p], lambda: os.makedirs(p))
        _escrever(r, os.path.join(p, ".gitkeep"), b"")
    else:
        _escrever(r, p, b"---\n" if p.endswith((".yml", ".yaml")) else b"")


def renomear(r: dict, rel: str, novo: str) -> None:
    a, b = _caminho(r, rel), _caminho(r, novo, existir=False)
    if os.path.exists(b):
        raise ErroGit("O destino já existe.")
    d = os.path.dirname(b)
    if not os.path.isdir(d):
        _fs(r, ["mkdir", "-p", d], lambda: os.makedirs(d))
    _fs(r, ["mv", "-n", "--", a, b], lambda: os.rename(a, b))


def _remover(r: dict, p: str) -> None:
    if os.path.isdir(p) and not os.path.islink(p):
        _fs(r, ["rm", "-r", "--", p], lambda: shutil.rmtree(p))
    else:
        _fs(r, ["rm", "--", p], lambda: os.unlink(p))


def apagar_ficheiro(r: dict, rel: str) -> None:
    p = _caminho(r, rel)
    if os.path.isdir(p) and os.listdir(p) and set(os.listdir(p)) != {".gitkeep"}:
        raise ErroGit("A pasta não está vazia.")
    _remover(r, p)


def descartar(r: dict, rel: str) -> None:
    """Volta ao que esta no ultimo commit (ou apaga, se for um ficheiro novo)."""
    _caminho(r, rel, existir=False)
    rc, out = _git(r, ["ls-files", "--error-unmatch", "--", rel])
    if rc == 0:
        git_ok(r, ["checkout", "HEAD", "--", rel])
    else:
        _remover(r, _caminho(r, rel))


def diff(r: dict, rel: str | None = None) -> str:
    args = ["diff", "HEAD", "--no-color", "--stat=200", "-p"] + (["--", rel] if rel else [])
    rc, out = _git(r, args, timeout=60)
    if rel:
        rc2, _ = _git(r, ["ls-files", "--error-unmatch", "--", rel])
        if rc2 != 0:      # ficheiro novo (nao seguido): mostra-o todo como adicionado
            try:
                d = ler(r, rel)
                out = f"novo ficheiro: {rel}\n" + "".join("+" + ln + "\n" for ln in d["conteudo"].splitlines())
            except ErroGit as exc:
                out = str(exc)
    return out


def checkout(r: dict, branch: str, novo: bool = False) -> str:
    if not BRANCH_RE.match(branch):
        raise ErroGit("Nome de branch inválido.")
    st = status(r)
    if st["alterados"] and not novo:
        raise ErroGit("Há alterações por publicar: publique-as ou desfaça-as antes de mudar de branch.")
    if novo:
        return git_ok(r, ["checkout", "-b", branch])
    b = branches(r)
    if any(x["nome"] == branch for x in b["locais"]):
        return git_ok(r, ["checkout", branch])
    if any(x["nome"] == branch for x in b["todos_remotos"]):
        return git_ok(r, ["checkout", "-b", branch, "--track", f"origin/{branch}"])
    raise ErroGit("O branch não existe (faça Fetch para ver os novos branches da origem).")


# ============================================================================ Ansible: o que ha no repositorio
class _CarregadorYaml:
    """yaml.safe_load que aceita as tags do Ansible (!vault, !unsafe, ...)."""
    _cls = None

    @classmethod
    def carregar(cls, texto: str):
        import yaml
        if cls._cls is None:
            class L(yaml.SafeLoader):
                pass
            L.add_multi_constructor("!", lambda loader, sufixo, no: None)
            cls._cls = L
        return list(yaml.load_all(texto, Loader=cls._cls))


def validar_conteudo(rel: str, texto: str) -> list[dict]:
    """Avisos de sintaxe (YAML / Jinja) para mostrar no editor; [] se estiver bem ou nao se puder verificar."""
    if not texto:
        return []
    av = []
    if rel.endswith((".yml", ".yaml")) and not texto.lstrip().startswith("$ANSIBLE_VAULT"):
        try:
            _CarregadorYaml.carregar(texto)
        except ImportError:
            return []
        except Exception as exc:  # noqa: BLE001 - yaml.YAMLError
            m = getattr(exc, "problem_mark", None)
            av.append({"linha": (m.line + 1) if m else 0, "coluna": (m.column + 1) if m else 0,
                       "msg": f"YAML: {getattr(exc, 'problem', None) or exc}"})
    if rel.endswith((".j2", ".jinja", ".jinja2")):
        try:
            import jinja2
            jinja2.Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"]).parse(texto)
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001 - TemplateSyntaxError
            av.append({"linha": getattr(exc, "lineno", 0) or 0, "coluna": 0, "msg": f"Jinja: {getattr(exc, 'message', exc)}"})
    return av


def ansible(r: dict) -> dict:
    """Playbooks, roles, inventarios, vars e ficheiros vault do repositorio."""
    base = r["pasta"]
    out = {"playbooks": [], "roles": [], "inventarios": [], "vars": [], "vault": [], "cfg": ""}
    if os.path.exists(os.path.join(base, "ansible.cfg")):
        out["cfg"] = "ansible.cfg"
    for raiz, dirs, fichs in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "collections")]
        rel = os.path.relpath(raiz, base)
        rel = "" if rel == "." else rel
        partes = rel.split("/") if rel else []
        if partes and partes[-1] == "roles":
            for d in sorted(dirs):
                rp = os.path.join(raiz, d)
                sub = {s: len([x for x in os.listdir(os.path.join(rp, s)) if not x.startswith(".")])
                       for s in ("tasks", "handlers", "templates", "files", "defaults", "vars", "meta")
                       if os.path.isdir(os.path.join(rp, s))}
                if sub:
                    out["roles"].append({"nome": d, "caminho": f"{rel}/{d}", "partes": sub,
                                         "principal": f"{rel}/{d}/tasks/main.yml" if os.path.exists(os.path.join(rp, "tasks", "main.yml")) else ""})
        if "roles" in partes:
            continue
        for f in fichs:
            cam = f"{rel}/{f}" if rel else f
            fp = os.path.join(raiz, f)
            try:
                if os.path.getsize(fp) > 512 * 1024:
                    continue
                with open(fp, "rb") as fh:
                    cab = fh.read(64)
            except OSError:
                continue
            if e_vault(cab):
                out["vault"].append(cam)
                continue
            if any(x in ("group_vars", "host_vars") for x in partes):
                out["vars"].append(cam)
                continue
            if any(x in ("inventory", "inventories", "inventario") for x in partes) or f in ("hosts", "hosts.ini", "hosts.yml", "inventory", "inventory.ini", "inventory.yml"):
                out["inventarios"].append(cam)
                continue
            if f.endswith((".yml", ".yaml")) and len(partes) <= 2:
                try:
                    with open(fp, encoding="utf-8", errors="replace") as fh:
                        docs = _CarregadorYaml.carregar(fh.read())
                except Exception:  # noqa: BLE001
                    continue
                for d in docs:
                    if isinstance(d, list) and d and isinstance(d[0], dict) and \
                            any(k in d[0] for k in ("hosts", "import_playbook", "ansible.builtin.import_playbook")):
                        hosts = ", ".join(str(x.get("hosts")) for x in d if isinstance(x, dict) and x.get("hosts"))
                        out["playbooks"].append({"caminho": cam, "hosts": hosts[:120],
                                                 "nome": next((str(x.get("name")) for x in d if isinstance(x, dict) and x.get("name")), "")})
                        break
        if len(out["playbooks"]) > 500:
            break
    if r.get("inventario") and r["inventario"] not in out["inventarios"]:
        out["inventarios"].insert(0, r["inventario"])
    for k in ("inventarios", "vars", "vault"):
        out[k].sort()
    out["playbooks"].sort(key=lambda x: x["caminho"])
    return out


# ============================================================================ mensagem sugerida para o commit
def sugerir_mensagem(alterados: list[dict]) -> str:
    if not alterados:
        return ""
    verbos = {"novo": "Adiciona", "apagado": "Remove", "alterado": "Atualiza", "renomeado": "Renomeia"}
    grupos: dict = {}
    for a in alterados:
        grupos.setdefault(a["tipo"], []).append(a["caminho"])

    def rot(c: str) -> str:
        p = c.split("/")
        if "roles" in p and p.index("roles") + 1 < len(p):
            i = p.index("roles")
            return f"role {p[i + 1]} ({'/'.join(p[i + 2:])})"
        return c
    if len(alterados) == 1:
        a = alterados[0]
        return f"{verbos[a['tipo']]} {rot(a['caminho'])}"
    roles = {c.split("/")[c.split("/").index("roles") + 1] for a in alterados for c in [a["caminho"]]
             if "roles" in c.split("/") and c.split("/").index("roles") + 1 < len(c.split("/"))}
    if len(roles) == 1 and all("roles/" in a["caminho"] for a in alterados):
        return f"Atualiza a role {roles.pop()} ({len(alterados)} ficheiros)"
    partes = []
    for t in ("alterado", "novo", "apagado", "renomeado"):
        if t in grupos:
            fs = grupos[t]
            partes.append(f"{verbos[t].lower()} {rot(fs[0])}" + (f" e mais {len(fs) - 1}" if len(fs) > 1 else ""))
    m = "; ".join(partes)
    return m[0].upper() + m[1:]


# ============================================================================ fetch automatico (indicador "por puxar")
FETCH_AUTO_S = 300


def fetch_auto(rid: int) -> bool:
    """Fetch silencioso (sem registo em git_ops) se o ultimo tiver mais de FETCH_AUTO_S; devolve True se lancou."""
    r = obter(rid)
    if not r or not r["clonado"] or op_em_curso(rid):
        return False
    ult = max(r["estado"].get("fetch_em") or "", r["estado"].get("fetch_lancado") or "")
    # depois de um erro tenta de novo ao fim de 1 minuto (ex. erro transitorio durante um --atualizar)
    if ult and ult > store.ago(seconds=60 if r["estado"].get("fetch_erro") else FETCH_AUTO_S):
        return False
    trava = _trava(rid)
    if not trava.acquire(blocking=False):
        return False

    def corre():
        try:
            rs = obter(rid, segredos=True)
            rc, out = _git(rs, ["fetch", "--prune", "origin"], timeout=120)
            erro = ""
            if rc != 0:
                erro = _explicar(out) or out.strip()[-300:]
                if "cannot change to" in out.lower():
                    erro += " Permissões: " + " | ".join(_permissoes(rs["pasta"])[-3:])
            _estado(rid, fetch_em=store.now(), fetch_erro=erro)
        finally:
            trava.release()
    _estado(rid, fetch_lancado=store.now())     # evita lancar outro enquanto este corre (fetch_em = hora do resultado)
    threading.Thread(target=corre, daemon=True, name=f"git-fetch-auto-{rid}").start()
    return True


# ============================================================================ preparacao do servidor (o que falta e como resolver)
def preparacao() -> dict:
    """Verifica o que o modulo precisa no servidor do portal e devolve os comandos (root/sudo) para o que falta."""
    import getpass
    import pwd
    from . import sistema_info
    inst = sistema_info.instancia() or "<instância>"
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    docker = os.path.exists("/.dockerenv")
    pkg = "apt" if shutil.which("apt-get") else ("dnf" if shutil.which("dnf") else ("yum" if shutil.which("yum") else "apt"))
    inst_pkg = (lambda *p: f"sudo {pkg} install -y " + " ".join(p))
    ssh_pkg = "openssh-client" if pkg == "apt" else "openssh-clients"
    instalar = f"cd {raiz} && sudo ./instalar.sh"
    atualizar = ("no anfitrião: sudo ./portal-docker.sh -d <pasta>   # reconstrói a imagem com o requirements.txt"
                 if docker else f"{instalar} --atualizar {inst}")
    fz = ferramentas()
    itens, cmds = [], []

    def item(nome, ok, detalhe="", cmd="", aviso=False):
        itens.append({"nome": nome, "ok": ok, "aviso": aviso and not ok, "detalhe": detalhe, "cmd": cmd if not ok else ""})
        if not ok and cmd and cmd not in cmds:
            cmds.append(cmd)

    item("git", bool(fz["git"]), fz["git_versao"] or "não encontrado", inst_pkg("git"))
    item("cliente SSH (repositórios por SSH)", bool(shutil.which("ssh")), shutil.which("ssh") or "não encontrado",
         inst_pkg(ssh_pkg), aviso=True)
    ans = fz["ansible-playbook"]
    item("ansible-core (ansible-playbook, ansible-vault, ansible-inventory)", bool(ans and fz["ansible-vault"] and fz["ansible_versao"]),
         (fz["ansible_versao"] + f" — {os.path.dirname(ans)}") if ans and fz["ansible_versao"] else
         (f"{ans} não arranca: {fz['ansible_erro']}" if ans else "não encontrado (venv do portal nem PATH)"),
         atualizar if docker else f"{atualizar}   # ou: " + inst_pkg("ansible-core"))
    try:
        import yaml  # noqa: F401
        item("PyYAML (validação do YAML no editor)", True, "ok")
    except ImportError:
        item("PyYAML (validação do YAML no editor)", False, "não instalado no venv do portal", atualizar, aviso=True)
    base = base_pasta()
    try:
        os.makedirs(base, exist_ok=True)
        ok_base = os.access(base, os.W_OK | os.X_OK)
    except OSError:
        ok_base = False
    item(f"pasta dos clones {base}", ok_base, "o portal escreve" if ok_base else "o portal não consegue escrever",
         f"sudo install -d -o {getpass.getuser()} -m 0755 {base}")

    # utilizadores do sistema usados pelos repositorios
    with store.tx() as t:
        usados = t.all("SELECT nome, pasta, utilizador_so FROM git_repos WHERE utilizador_so IS NOT NULL AND utilizador_so <> ''")
    por_user: dict = {}
    for x in usados:
        por_user.setdefault(x["utilizador_so"], []).append(x)
    for u, repos in sorted(por_user.items()):
        nomes = ", ".join(x["nome"] for x in repos)
        try:
            pwd.getpwnam(u)
        except KeyError:
            item(f"utilizador {u} ({nomes})", False, "não existe neste servidor", f"sudo useradd -m {u}")
            continue
        cmd_on = f"{instalar} --gitlab {inst} on {u}"
        if docker:
            item(f"utilizador {u} ({nomes})", False, "no Docker o git e o ansible correm como o utilizador do portal: deixe "
                 "'Utilizador do sistema' vazio")
            continue
        x = subprocess.run(["sudo", "-n", "-u", u, fz["git"] or "git", "--version"], capture_output=True, text=True, timeout=20)
        item(f"sudo -u {u} sem password ({nomes})", x.returncode == 0,
             "ok" if x.returncode == 0 else (x.stderr.strip().splitlines() or ["recusado"])[0][:160], cmd_on)
        if x.returncode != 0:
            continue
        if ans:
            y = subprocess.run(["sudo", "-n", "-l", "-u", u, ans], capture_output=True, text=True, timeout=20)
            item(f"sudo -u {u} {os.path.basename(ans)}", y.returncode == 0,
                 ans if y.returncode == 0 else f"{ans} não está na regra do sudoers (ansible instalado depois?)", cmd_on)
        for x in repos:      # o clone e do utilizador do sistema e ele consegue usa-lo?
            if not os.path.isdir(os.path.join(x["pasta"], ".git")):
                continue
            g = subprocess.run(["sudo", "-n", "-u", u, fz["git"] or "git", "-c", f"safe.directory={x['pasta']}", "-C", x["pasta"],
                                "rev-parse", "--git-dir"], capture_output=True, text=True, timeout=20)
            det = "ok"
            if g.returncode != 0:
                det = (g.stderr.strip().splitlines() or ["git falhou"])[-1][:160]
            else:       # consegue escrever no .git (fetch, commit)? O dono pode ser outro: a ACL da acesso aos dois
                teste = os.path.join(x["pasta"], ".git", f".portal-teste-{os.getpid()}")
                w = subprocess.run(["sudo", "-n", "-u", u, "mkdir", "-p", teste], capture_output=True, text=True, timeout=20)
                if w.returncode == 0:
                    subprocess.run(["sudo", "-n", "-u", u, "rm", "-r", "--", teste], capture_output=True, timeout=20)
                else:
                    det = "não escreve no .git: " + (w.stderr.strip().splitlines() or [""])[-1][:140]
            item(f"clone {x['nome']} ({x['pasta']}) usável por {u}", det == "ok", det, cmd_on)
        for pasta in sorted({os.path.dirname(x["pasta"]) for x in repos}):
            teste = os.path.join(pasta, f".portal-teste-{os.getpid()}")
            z = subprocess.run(["sudo", "-n", "-u", u, "mkdir", "-p", teste], capture_output=True, text=True, timeout=20)
            if z.returncode == 0:
                subprocess.run(["sudo", "-n", "-u", u, "rm", "-r", "--", teste], capture_output=True, timeout=20)
            alt = (f"{cmd_on}   # ou uma pasta do {u}: sudo install -d -o {u} -g {u} -m 0755 /srv/ansible"
                   if pasta.startswith(base) else f"sudo install -d -o {u} -g {u} -m 0755 {pasta}")
            item(f"{u} escreve em {pasta}", z.returncode == 0,
                 "ok" if z.returncode == 0 else (z.stderr.strip().splitlines() or ["sem permissão"])[-1][:200], alt)
    falta = [i for i in itens if not i["ok"] and not i["aviso"]]
    return {"itens": itens, "comandos": cmds, "ok": not falta, "instancia": inst, "docker": docker, "pkg": pkg,
            "utilizador": getpass.getuser()}


# ============================================================================ inventario (vista avancada: so administradores)
SENSIVEL_RE = re.compile(r"(pass|senha|secret|token|key|chave|hash|cred|private|vault)", re.I)


def _inventario_cmd(r: dict, args: list) -> dict | list:
    fz = ferramentas()
    if not fz["ansible-inventory"]:
        raise ErroGit("ansible-inventory não encontrado (ver Preparação do servidor).")
    if not r.get("inventario"):
        raise ErroGit("Defina o inventário na configuração do repositório.")
    ctx = _Ctx(r)
    try:
        vault = ["--vault-password-file", "/dev/stdin"] if ctx.vault else []
        cmd = [fz["ansible-inventory"], "-i", r["inventario"]] + vault + args
        p = _correr_com_stdin(ctx.cmd(cmd), (ctx.vault + "\n") if ctx.vault else "", env=ctx.env, cwd=r["pasta"], timeout=180)
    finally:
        ctx.fechar()
    if p.returncode != 0:
        raise ErroGit("ansible-inventory: " + (p.stderr or p.stdout).strip()[-600:])
    try:
        return json.loads(p.stdout or "{}")
    except ValueError:
        raise ErroGit("ansible-inventory: resposta inválida") from None


def inventario_grupos(r: dict) -> dict:
    """Grupos e hosts do inventario, SEM variaveis (o --list traz as hostvars: ficam no servidor)."""
    d = _inventario_cmd(r, ["--list"])
    grupos = {}
    for g, v in d.items():
        if g == "_meta" or not isinstance(v, dict):
            continue
        grupos[g] = {"hosts": sorted(v.get("hosts") or []), "filhos": sorted(v.get("children") or [])}
    hosts = sorted(set((d.get("_meta") or {}).get("hostvars", {}).keys()) | {h for g in grupos.values() for h in g["hosts"]})
    return {"grupos": grupos, "hosts": hosts}


def _mascarar(v, chave: str = ""):
    if isinstance(v, dict):
        return {k: _mascarar(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [_mascarar(x, chave) for x in v]
    if SENSIVEL_RE.search(chave or "") and v not in (None, "", True, False):
        return "••••••••"
    return v


def inventario_host(r: dict, host: str, mostrar: bool = False) -> dict:
    """Variaveis de UM host (ansible-inventory --host); valores sensiveis escondidos, salvo mostrar=True."""
    if not re.match(r"^[A-Za-z0-9_.:\[\]-]{1,255}$", host or ""):
        raise ErroGit("Host inválido.")
    v = _inventario_cmd(r, ["--host", host])
    sens = sorted(k for k in v if SENSIVEL_RE.search(k))
    return {"host": host, "vars": v if mostrar else _mascarar(v), "sensiveis": sens}


def limpar_registos_inventario() -> int:
    """Apaga do registo as saidas antigas do 'Inventario' (ansible-inventory --graph --vars mostrava os segredos)."""
    with store.tx() as t:
        return t.run("DELETE FROM git_ops WHERE op = 'ansible' AND (descricao LIKE 'Ansible inventario%' OR output LIKE '%--graph --vars%')")


# ============================================================================ ficheiros com ansible-vault
INLINE_RE = re.compile(r"^(?P<ind>[ \t]*)(?P<pre>(?:-[ \t]+)?[^\n#]*?:?[ \t]*)!vault[ \t]*\|[-+]?[ \t]*\n"
                       r"(?P<corpo>(?:(?P=ind)[ \t]+\S[^\n]*\n?)+)", re.M)


def vault_ficheiros(r: dict) -> list[dict]:
    """Todos os ficheiros com ansible-vault: cifrados por inteiro ($ANSIBLE_VAULT) ou com valores '!vault |'."""
    base, out = r["pasta"], []
    for raiz, dirs, fichs in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv")]
        for f in fichs:
            fp = os.path.join(raiz, f)
            cam = os.path.relpath(fp, base)
            try:
                if os.path.getsize(fp) > 1024 * 1024:
                    continue
                with open(fp, "rb") as fh:
                    b = fh.read()
            except OSError:
                continue
            if e_vault(b):
                out.append({"caminho": cam, "tipo": "ficheiro", "n": 1})
            elif b"!vault" in b and f.endswith((".yml", ".yaml", ".j2", "")) and b"\0" not in b[:4000]:
                n = len(INLINE_RE.findall(b.decode("utf-8", errors="replace")))
                if n:
                    out.append({"caminho": cam, "tipo": "inline", "n": n})
        if len(out) > 2000:
            break
    return sorted(out, key=lambda x: x["caminho"])


def vault_inline_decifrar(r: dict, texto: str) -> tuple[str, int]:
    """Substitui cada valor '!vault |' pelo texto decifrado (marcado com '# vault'). Devolve (texto, quantos)."""
    n = 0

    def troca(m):
        nonlocal n
        corpo = "\n".join(ln.strip() for ln in m.group("corpo").splitlines() if ln.strip())
        try:
            valor = vault_decifrar(r, corpo.encode())
        except ErroGit as exc:
            return f"{m.group('ind')}{m.group('pre')}\"<não decifrado: {exc}>\"  # vault\n"
        n += 1
        if "\n" in valor.rstrip("\n"):
            ind = m.group("ind") + "  "
            return (f"{m.group('ind')}{m.group('pre')}|  # vault (decifrado)\n"
                    + "".join(f"{ind}{ln}\n" for ln in valor.rstrip("\n").split("\n")))
        return f"{m.group('ind')}{m.group('pre')}{json.dumps(valor.rstrip(chr(10)), ensure_ascii=False)}  # vault (decifrado)\n"
    return INLINE_RE.sub(troca, texto), n
