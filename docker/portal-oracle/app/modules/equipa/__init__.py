"""Modulo Tarefas de equipa: equipas, tarefas (responsavel, participantes, prioridade, workflow, % feito, fases),
dashboard com calendario, graficos, resumo diario por email e aviso de atribuicao. Logica em app/equipa.py."""
from flask import Blueprint, abort, g

from ... import equipa as eq
from ... import modulos

bp = Blueprint("equipa", __name__, url_prefix="/equipa", template_folder="templates")


def _resumo(par):
    return eq.resumo_diario(par)


MODULO = modulos.registar(modulos.Modulo(
    chave="equipa",
    grupo="gestao",
    nome="Tarefas",
    descricao="Tarefas de equipa: equipas com utilizadores locais ou do AD, tarefas com responsável, participantes "
              "(ou a equipa inteira), tarefa relacionada, prioridade, workflow, % feito, prazo, meta e fases; dashboard "
              "com calendário, gráficos, resumo diário por email e aviso quando uma tarefa é atribuída.",
    acoes={
        "equipa.tarefas": "Criar e editar tarefas nas equipas de que é membro",
        "equipa.todas": "Ver e gerir as tarefas de todas as equipas",
        "equipa.equipas": "Criar, editar e apagar equipas e os seus elementos",
        "equipa.definicoes": "Definições: graus de prioridade, estados do workflow e emails",
    },
    abas=[("equipa.dashboard", "Dashboard", None), ("equipa.tarefas", "Tarefas", None),
          ("equipa.graficos", "Gráficos", None), ("equipa.equipas", "Equipas", None),
          ("equipa.definicoes", "Definições", "equipa.definicoes")],
    tarefas={"equipa.resumo": {
        "nome": "Resumo diário das tarefas de equipa",
        "descricao": "Envia por email (SMTP) a cada elemento das equipas as suas tarefas em aberto e as da equipa "
                     "(com prazos e atrasos). Equipas com o resumo desligado ficam de fora.",
        "funcao": _resumo,
        "padrao": {"ativo": True, "freq": "diario", "hora": "08:00", "notificar": "erro"},
        "parametros": [{"chave": "dias_uteis", "rotulo": "Só em dias úteis (1 = sim, 0 = todos os dias)", "tipo": "int",
                        "padrao": 1, "min": 0, "max": 1}]}},
    ativo_por_omissao=False,
))


@bp.before_request
def _guard():
    if MODULO.chave not in modulos.ativos():
        abort(404)
    if g.get("user") and not g.user.can(MODULO.acesso):
        abort(403)


from . import views  # noqa: E402,F401
