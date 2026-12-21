"""Modulo Contratos: contratos e renovacoes (anuais, plurianuais), empresas e parceiros, organizacao (reparticao,
seccao, equipas), fluxos de renovacao configuraveis pelo CCP, parametros com historico, calendario anual, dashboard,
alertas e legislacao. Logica em app/contratos.py."""
from flask import Blueprint, abort, g

from ... import contratos as ct
from ... import modulos

bp = Blueprint("contratos", __name__, url_prefix="/contratos", template_folder="templates")


def _alertas(par):
    return ct.verificar_alertas(par)


def _legislacao(par):
    return ct.verificar_fontes(par)


MODULO = modulos.registar(modulos.Modulo(
    chave="contratos",
    grupo="gestao",
    nome="Contratos",
    descricao="Gestão de contratos e renovações (anuais, 3 anos, pagos no 1.º ano ou plurianuais): empresas e parceiros, "
              "valores com IVA automático, NPD, procedimento sugerido pelo valor (CCP), fluxos de renovação configuráveis "
              "com condições (parecer da ARTE, jurista, contrato escrito...), parâmetros com histórico, repartições e "
              "secções, calendário anual, dashboard, alertas por notificação e email e novidades da legislação.",
    acoes={
        "contratos.gerir": "Criar e editar contratos, renovações e empresas (das suas unidades)",
        "contratos.admin": "Administrador do módulo: ver e gerir todos os contratos e as definições "
                           "(parâmetros, fluxos, organização, alertas, legislação)",
    },
    abas=[("contratos.home", "Home", None), ("contratos.lista", "Contratos", None),
          ("contratos.renovacoes", "Renovações", None), ("contratos.calendario", "Calendário", None),
          ("contratos.empresas", "Empresas", None), ("contratos.legislacao", "Legislação", None),
          ("contratos.definicoes", "Definições", "contratos.admin")],
    eventos={
        "contratos.alerta": {"nome": "Contrato a expirar, expirado ou passo atrasado",
                             "situacoes": {"a_expirar": "A expirar", "expirado": "Expirado sem renovação",
                                           "atrasado": "Passo com prazo ultrapassado"}},
        "contratos.legislacao": {"nome": "Novidade na legislação (fontes vigiadas)",
                                 "situacoes": {"novidade": "Novidade"}},
    },
    tarefas={
        "contratos.alertas": {
            "nome": "Avisos dos contratos",
            "descricao": "Avisa (sininho e email) o responsável, o gestor do contrato e quem estiver em Contratos → "
                         "Definições → Alertas, nos marcos definidos (ex. 180, 90, 60 e 30 dias antes do fim da validade), "
                         "quando expira sem renovação concluída e quando um passo passa o prazo. Um aviso por marco.",
            "funcao": _alertas,
            "padrao": {"ativo": True, "freq": "diario", "hora": "08:15", "notificar": "erro"},
            "parametros": []},
        "contratos.legislacao": {
            "nome": "Novidades da legislação (contratação pública)",
            "descricao": "Lê as fontes de Contratos → Legislação (RSS/Atom ou páginas) e regista as novidades "
                         "filtradas pelas palavras-chave (evento \"Novidade na legislação\").",
            "funcao": _legislacao,
            "padrao": {"ativo": True, "freq": "diario", "hora": "09:00", "notificar": "erro"},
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


@bp.app_template_filter("eur")
def _eur(v, casas=2):
    return ct.eur(v, casas)


from . import views  # noqa: E402,F401
