"""Modulo GitLab: repositorios Git (Ansible) clonados no servidor do portal - ver playbooks, roles, inventarios e
vault, editar YAML/Jinja num editor, publicar (commit + push), pull, branches e verificacoes do Ansible.
Logica em app/gitrepo.py."""
from flask import Blueprint, abort, g

from ... import modulos

bp = Blueprint("gitlab", __name__, url_prefix="/gitlab", template_folder="templates")

MODULO = modulos.registar(modulos.Modulo(
    chave="gitlab",
    grupo="infraestrutura",
    nome="GitLab",
    descricao="Repositórios Git (GitLab) com Ansible, clonados no servidor do portal: playbooks, roles, inventários "
              "e vault, editor de YAML/Jinja, publicar (commit + push) com comentário, pull quando a origem tem "
              "novidades, branches e verificações do Ansible (sintaxe, hosts, inventário).",
    acoes={
        "gitlab.editar": "Editar, criar, renomear e apagar ficheiros nos repositórios",
        "gitlab.publicar": "Publicar (commit + push), pull, fetch e mudar/criar branches",
        "gitlab.ansible": "Correr as verificações do Ansible (sintaxe, hosts, tarefas, inventário) e ver ficheiros do vault",
        "gitlab.gerir": "Adicionar, configurar e apagar repositórios (endereço, credenciais, pasta, vault, inventário)",
    },
    abas=[("gitlab.index", "Repositórios", None)],
    ativo_por_omissao=False,
))


@bp.before_request
def _guard():
    if MODULO.chave not in modulos.ativos():
        abort(404)
    if g.get("user") and not g.user.can(MODULO.acesso):
        abort(403)


from . import views  # noqa: E402,F401
