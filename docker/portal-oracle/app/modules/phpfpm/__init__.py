"""Modulo Migracao PHP-FPM: migra o Apache dos clientes de mod_php para php-fpm atraves do agente cliente,
com o script migrate-php-fpm.sh (analise pre-migracao, simulacao, decisoes por virtualhost em ficheiro env,
migracao, validacao, reload e desativacao do mod_php). Logica em app/phpfpm.py."""
from flask import Blueprint, abort, g

from ... import modulos

bp = Blueprint("phpfpm", __name__, url_prefix="/phpfpm", template_folder="templates")

MODULO = modulos.registar(modulos.Modulo(
    chave="phpfpm",
    grupo="infraestrutura",
    nome="Migração PHP-FPM",
    descricao="Migração do Apache dos clientes de mod_php para php-fpm, pelo agente cliente: análise pré-migração "
              "(dependências, o que é automático, o que precisa de decisão e de intervenção humana), simulação, "
              "decisões por virtualhost (pool, parâmetros, variáveis de ambiente, .htaccess) guardadas num ficheiro "
              "env, migração com output em direto, validação, reload e desativação do mod_php.",
    acoes={
        "phpfpm.analisar": "Analisar, simular e validar (não altera os servidores)",
        "phpfpm.migrar": "Migrar, reload, desativar o mod_php e editar as decisões (env)",
    },
    abas=[("phpfpm.index", "Servidores", None), ("phpfpm.execucoes", "Execuções", None),
          ("phpfpm.ajuda", "Como funciona", None)],
    eventos={
        "phpfpm.execucao": {"nome": "Migração PHP-FPM terminada (migrar, reload, desativar…)",
                            "situacoes": {"sucesso": "Concluída", "erro": "Falhou"}},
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
