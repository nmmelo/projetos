"""Modulo Certificados: guardar e exportar certificados (PEM completo, CRT+KEY, PFX, CER, P7B), validade com avisos,
servidores verificados pela rede e ferramentas SSL. Logica em app/certs.py."""
from flask import Blueprint, abort, g

from ... import certs, modulos

bp = Blueprint("certificados", __name__, url_prefix="/certificados", template_folder="templates")


def _verificar(par):
    return certs.verificar_tudo(par)


MODULO = modulos.registar(modulos.Modulo(
    chave="certificados",
    grupo="infraestrutura",
    nome="Certificados",
    descricao="Certificados SSL/TLS: guardar a chave privada (cifrada), o certificado, a subCA e a CA; exportar em PEM "
              "completo (chave + certificado + subCA + CA) para Apache/nginx, CRT + KEY, PFX/P12, CER e P7B; validade com "
              "avisos; servidores (Apache, nginx, Tomcat, IIS) verificados pela rede; ferramentas (SSL Checker, CSR e "
              "Certificate Decoder, Key Matcher, SSL Converter).",
    acoes={
        "certificados.gerir": "Importar, editar e apagar certificados",
        "certificados.chave": "Exportar com a chave privada (PEM completo, KEY, PFX)",
        "certificados.servidores": "Adicionar, editar, apagar e verificar servidores",
    },
    abas=[("certificados.lista", "Certificados", None), ("certificados.servidores", "Servidores", None),
          ("certificados.ferramentas", "Ferramentas", None)],
    eventos={"certificados.validade": {"nome": "Certificado a expirar ou expirado (verificação agendada)",
                                       "situacoes": {"a_expirar": "A expirar", "expirado": "Expirado",
                                                     "erro": "Servidor sem resposta / erro TLS"}}},
    tarefas={"certificados.verificar": {
        "nome": "Verificar certificados e servidores",
        "descricao": "Lê o certificado de cada servidor (DNS:porta) e avisa (notificação/email, conforme as regras do "
                     "evento) dos certificados a expirar dentro do prazo de aviso ou já expirados. Um aviso por dia.",
        "funcao": _verificar,
        "padrao": {"ativo": True, "freq": "diario", "hora": "07:30", "notificar": "erro"},
        "parametros": []}},
    ativo_por_omissao=False,
))


@bp.before_request
def _guard():
    if MODULO.chave not in modulos.ativos():
        abort(404)
    if g.get("user") and not g.user.can(MODULO.acesso):
        abort(403)


from . import views  # noqa: E402,F401
