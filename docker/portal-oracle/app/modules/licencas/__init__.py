"""Modulo Licencas: licencas de software com datas de validade (licenca e suporte), descricao, quantidades,
servidores (hostname e quantidade em cada um), ligacao opcional a um contrato e avisos de validade.
Logica em app/licencas.py."""
from flask import Blueprint, abort, g

from ... import licencas as lic
from ... import modulos

bp = Blueprint("licencas", __name__, url_prefix="/licencas", template_folder="templates")


def _validade(par):
    return lic.verificar_validade(par)


MODULO = modulos.registar(modulos.Modulo(
    chave="licencas",
    grupo="gestao",
    nome="Licenças",
    descricao="Licenças de software: nome, descrição, fabricante, tipo (perpétua, subscrição, suporte…), métrica e "
              "quantidade, datas de validade da licença e do suporte, servidores (hostname e quantidade em cada um, "
              "com aviso quando passa a quantidade), ligação opcional a um contrato do módulo Contratos e avisos "
              "de validade por notificação e email.",
    acoes={
        "licencas.gerir": "Criar, editar e apagar licenças",
        "licencas.admin": "Administrador do módulo: definições (alertas)",
    },
    abas=[("licencas.lista", "Licenças", None), ("licencas.servidores", "Por servidor", None),
          ("licencas.calendario", "Calendário", None),
          ("licencas.definicoes", "Definições", "licencas.admin")],
    eventos={
        "licencas.validade": {"nome": "Licença (ou suporte) a expirar ou expirada",
                              "situacoes": {"a_expirar": "A expirar", "expirado": "Expirada"}},
    },
    tarefas={
        "licencas.validade": {
            "nome": "Avisos de validade das licenças",
            "descricao": "Avisa (sininho e email) o responsável da licença e os emails de Licenças → Definições nos "
                         "marcos definidos (ex. 90, 60, 30 e 7 dias antes do fim da validade ou do suporte) e quando "
                         "termina. Um aviso por marco. Dá \"aviso\" se houver licenças com mais instalações "
                         "do que a quantidade.",
            "funcao": _validade,
            "padrao": {"ativo": True, "freq": "diario", "hora": "08:30", "notificar": "erro"},
            "parametros": []},
    },
    ativo_por_omissao=False,
))


@bp.before_request
def _guard():
    if MODULO.chave not in modulos.ativos():
        abort(404)
    if g.get("user") and not g.user.can(MODULO.acesso):
        abort(403)


from . import views  # noqa: E402,F401
