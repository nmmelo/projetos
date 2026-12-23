"""Migracao do Apache de mod_php para php-fpm nos clientes (modulo Migracao PHP-FPM).

O trabalho e feito pelo agente cliente (1.10.0+) com o script agente-cliente/migrate-php-fpm.sh (o mesmo de
linux/geral/migrate-php-fpm): o portal cria um comando "phpfpm" com a acao; o agente descarrega o script e o
ficheiro env deste cliente (POST /clientes/agente/api/phpfpm/<cmd>), corre-o sem perguntas (-y) e devolve o output
em direto e o resultado em JSON (resumo das operacoes + relatorio da analise).

Dados por cliente (tabela cliente_dados):
  phpfpm_rel   ultimo relatorio da analise (dependencias, itens auto/decisao/humano, virtualhosts)
  phpfpm_env   ficheiro env (predefinicoes + decisoes por virtualhost), editado no portal
  phpfpm:<id>  resultado de cada execucao (resumo, codigo de saida)
"""
import datetime
import hashlib
import json
import os
import re

from . import clientes, eventos, store

VERSAO_AGENTE = (1, 10, 0)
SCRIPT = os.path.join(clientes.AGENTE_DIR, "migrate-php-fpm.sh")

# acao -> (rotulo, descricao, altera o servidor)
ACOES = {
    "analisar": ("Analisar", "Análise pré-migração: dependências, o que o script faz, o que precisa de decisão e de "
                             "intervenção humana. Não altera nada.", False),
    "simular": ("Simular", "Percorre a migração (AUTO) com o env, mostra as alterações de cada virtualhost e o pool, "
                           "não altera nada e no fim faz a análise. As decisões por defeito voltam para o env.", False),
    "validar": ("Validar", "apache2ctl configtest e php-fpm -t (com a linha do erro).", False),
    "migrar": ("Migrar", "Migração AUTO com o env: backup, diretivas php_* para o pool, SetHandler em 80/443, "
                         ".htaccess → .user.ini, validação (reverte o vhost se falhar) e reload.", True),
    "reload": ("Reload", "Valida e faz reload do php-fpm e do Apache.", True),
    "ini": ("php.ini / extensões", "Compara apache2/php.ini com fpm/php.ini e ativa no fpm as extensões em falta "
                                   "no conf.d (copia o php.ini só com AUTO_COPIAR_INI=s).", True),
    "ini_copiar": ("Copiar php.ini", "Substitui o fpm/php.ini pelo apache2/php.ini, para os sites ficarem com os mesmos "
                                     "valores e extensões. Guarda cópia do atual (php.ini.bak-<data>), valida o php-fpm e "
                                     "repõe a cópia se houver erro. Só fica ativo depois do Reload.", True),
    "delete": ("Marcar não usados", "Marca como .delete os ficheiros do sites-available que não estão no "
                                    "sites-enabled (só com AUTO_MARCAR_DELETE=s).", True),
    "desativar": ("Desativar mod_php", "a2dismod phpX.Y, mpm_prefork → mpm_event (AUTO_MPM_EVENT), valida e restart "
                                       "do Apache. Recusa se ainda houver diretivas php_* ativas.", True),
}

QUEM = {"ok": ("OK", "ok"), "auto": ("Automático", "info"), "decisao": ("Decisão", "warn"), "humano": ("Intervenção humana", "bad")}

# Predefinicoes editaveis no portal (chave, rotulo, tipo, defeito)
GLOBAIS = [
    ("PM", "Modo de criação dos processos (pm)", "txt", "dynamic"),
    ("PM_MAX_CHILDREN", "Máximo de processos por site", "int", "20"),
    ("PM_START_SERVERS", "Processos ao arrancar", "int", "4"),
    ("PM_MIN_SPARE_SERVERS", "Mínimo de processos livres", "int", "2"),
    ("PM_MAX_SPARE_SERVERS", "Máximo de processos livres", "int", "6"),
    ("PM_MAX_REQUESTS", "Pedidos até renovar o processo", "int", "500"),
    ("REQUEST_TERMINATE_TIMEOUT", "Tempo máximo de um pedido (segundos)", "int", "300"),
    ("FPM_USER", "Utilizador", "txt", "www-data"),
    ("FPM_GROUP", "Grupo", "txt", "www-data"),
    ("CONVERTER_PARA_ADMIN", "Valores fixos, que o código não pode mudar (php_value → php_admin_value)", "sn01", "1"),
    ("INCLUDE_PATH_PADRAO", "Acrescentar o include_path padrão", "sn01", "1"),
    ("INCLUDE_PATH_TEMPLATE", "include_path padrão ({BASE} = /var/<pasta> do DocumentRoot)", "txt",
     ".:/usr/share/php:{BASE}/conn:{BASE}/codelib:{BASE}/internet/000-config:{BASE}/internet/999-error"),
    ("BASE_PADRAO", "{BASE} fora de /var/<pasta>", "txt", "/var/www"),
]
AUTOS = [
    ("AUTO_INSTALAR_FPM", "Instalar o php-fpm se faltar", "s"),
    ("AUTO_ATIVAR_MODULOS", "Ativar os módulos do Apache necessários", "s"),
    ("AUTO_CRIAR_POOLDIR", "Criar a pasta dos pools se faltar", "s"),
    ("AUTO_EXTENSOES", "Ativar no php-fpm as extensões do Apache", "s"),
    ("AUTO_COPIAR_INI", "Copiar o php.ini do Apache para o php-fpm", "n"),
    ("AUTO_REVERTER", "Repor o site se a validação falhar", "s"),
    ("AUTO_RELOAD_FINAL", "Aplicar no fim da migração", "s"),
    ("AUTO_DESATIVAR_MODPHP", "Desativar o mod_php logo a seguir à migração", "n"),
    ("AUTO_CONF_FALLBACK", "Passar os sites não migrados para o pool geral", "n"),
    ("AUTO_MPM_EVENT", "Mudar o Apache para o modo event", "s"),
    ("AUTO_RESTART_APACHE", "Reiniciar o Apache no fim", "s"),
    ("AUTO_MARCAR_DELETE", "Marcar os sites não usados", "n"),
]
# Decisoes: as mesmas opcoes agrupadas pelo momento em que contam (titulo, explicacao, chaves)
GRUPOS_AUTO = [
    ("Antes de migrar", "Ação Migrar", ("AUTO_INSTALAR_FPM", "AUTO_ATIVAR_MODULOS", "AUTO_CRIAR_POOLDIR")),
    ("Durante a migração", "Ação Migrar", ("AUTO_REVERTER", "AUTO_RELOAD_FINAL", "AUTO_DESATIVAR_MODPHP")),
    ("php.ini e extensões", "Ação php.ini / extensões", ("AUTO_EXTENSOES", "AUTO_COPIAR_INI")),
    ("Ao desativar o mod_php", "Ação Desativar mod_php", ("AUTO_MPM_EVENT", "AUTO_RESTART_APACHE", "AUTO_CONF_FALLBACK")),
    ("Limpeza", "Ação Marcar não usados", ("AUTO_MARCAR_DELETE",)),
]
GRUPOS_GLOBAIS = [
    ("Processos", "Quantos processos PHP cada site pode ter. Cada um ocupa memória.",
     ("PM", "PM_MAX_CHILDREN", "PM_START_SERVERS", "PM_MIN_SPARE_SERVERS", "PM_MAX_SPARE_SERVERS", "PM_MAX_REQUESTS",
      "REQUEST_TERMINATE_TIMEOUT")),
    ("Utilizador", "Com que utilizador do sistema correm os sites.", ("FPM_USER", "FPM_GROUP")),
    ("Configuração do PHP", "Como passam as diretivas php_* e o include_path.",
     ("CONVERTER_PARA_ADMIN", "INCLUDE_PATH_PADRAO", "INCLUDE_PATH_TEMPLATE", "BASE_PADRAO")),
]
NOTAS_AUTO = {
    "AUTO_INSTALAR_FPM": "O pacote phpX.Y-fpm da mesma versão do PHP do Apache.",
    "AUTO_ATIVAR_MODULOS": "proxy, proxy_fcgi e setenvif.",
    "AUTO_CRIAR_POOLDIR": "A pasta pool.d, onde fica um ficheiro por site.",
    "AUTO_EXTENSOES": "Só as que faltam no conf.d do php-fpm.",
    "AUTO_COPIAR_INI": "Guarda cópia do atual. Para o fazer uma só vez, use a ação Copiar php.ini.",
    "AUTO_REVERTER": "Volta ao ficheiro anterior se o Apache ou o php-fpm derem erro.",
    "AUTO_RELOAD_FINAL": "Faz reload do php-fpm e do Apache.",
    "AUTO_DESATIVAR_MODPHP": "Recomendado só depois de testar os sites.",
    "AUTO_CONF_FALLBACK": "Ativa a conf phpX.Y-fpm: os sites sem pool próprio usam o pool www.",
    "AUTO_MPM_EVENT": "Troca o mpm_prefork pelo mpm_event, que gasta menos memória.",
    "AUTO_RESTART_APACHE": "Sem isto, o mod_php só sai no próximo restart.",
    "AUTO_MARCAR_DELETE": "Muda o nome para .delete aos ficheiros que não estão no sites-enabled.",
}
# acoes do portal que o agente corre com outra acao e uma resposta AUTO_* fixa (nao precisam de um agente novo)
ACOES_AGENTE = {"ini_copiar": ("ini", 'AUTO_COPIAR_INI="s"')}
ACOES_PARAM = ("manter", "remover", "padrao")
CHAVE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _v(x: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", x or "0")[:3])


# ============================================================ script
def script_info() -> dict:
    if not os.path.exists(SCRIPT):
        return {"existe": False, "versao": "", "sha256": ""}
    dados = open(SCRIPT, "rb").read()
    m = re.search(rb'^VERSION="([^"]+)"', dados, re.M)
    return {"existe": True, "versao": m.group(1).decode() if m else "", "sha256": hashlib.sha256(dados).hexdigest(),
            "tamanho": len(dados)}


# ============================================================ dados por cliente
def _ler(cid: int, tipo: str) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT dados, atualizado FROM cliente_dados WHERE cliente_id = ? AND tipo = ? ORDER BY id DESC",
                  (cid, tipo))
    if not r:
        return None
    try:
        d = json.loads(r["dados"] or "{}")
    except ValueError:
        return None
    d["_atualizado"] = r["atualizado"]
    return d


def _gravar(cid: int, tipo: str, dados: dict) -> None:
    with store.tx() as t:
        t.run("DELETE FROM cliente_dados WHERE cliente_id = ? AND tipo = ?", (cid, tipo))
        t.run("INSERT INTO cliente_dados (cliente_id, tipo, atualizado, dados) VALUES (?, ?, ?, ?)",
              (cid, tipo, store.now(), json.dumps(dados)[:4_000_000]))


def relatorio(cid: int) -> dict | None:
    return _ler(cid, "phpfpm_rel")


def env_dados(cid: int) -> dict:
    return _ler(cid, "phpfpm_env") or {"texto": "", "por": "", "_atualizado": ""}


def resultado(cid: int, cmd_id: int) -> dict | None:
    return _ler(cid, f"phpfpm:{cmd_id}")


def guardar_env(cid: int, texto: str, por: str, origem: str = "portal") -> None:
    texto = (texto or "").replace("\r\n", "\n")
    if len(texto) > 500_000:
        raise ValueError("ficheiro env demasiado grande")
    for n, l in enumerate(texto.splitlines(), 1):
        s = l.strip()
        if s and not s.startswith("#") and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", s):
            raise ValueError(f"linha {n} inválida (esperado CHAVE=\"valor\" ou # comentário): {s[:80]}")
    _gravar(cid, "phpfpm_env", {"texto": texto, "por": por, "origem": origem})


def apagar_env(cid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM cliente_dados WHERE cliente_id = ? AND tipo = 'phpfpm_env'", (cid,))


# ---------------------------------------------------------------- formato do env (CHAVE="valor")
def env_parse(texto: str) -> dict:
    out = {}
    for l in (texto or "").splitlines():
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$", l)
        if not m:
            continue
        v = m.group(2)
        if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        out[m.group(1)] = v
    return out


def env_render(valores: dict, rel: dict | None = None) -> str:
    """Escreve o env no formato do script: globais primeiro, depois um bloco por virtualhost."""
    nomes = {x["chave"]: x for x in ((rel or {}).get("vhosts") or []) if x.get("chave")}
    linhas = [f"# migrate-php-fpm env — gravado no portal em {datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
              "# Valores das ações dos parâmetros: manter | remover | padrao | valor:<novo valor>", "", "# ---- globais"]
    glob = [k for k in valores if not k.startswith("VH_")]
    ordem = [g[0] for g in GLOBAIS] + [a[0] for a in AUTOS]
    for k in sorted(glob, key=lambda x: (ordem.index(x) if x in ordem else 999, x)):
        linhas.append(f'{k}="{valores[k]}"')
    vh = sorted(k for k in valores if k.startswith("VH_"))
    ant = None
    for k in vh:
        pref = k.split("__", 1)[0] + "__"
        if pref != ant:
            v = nomes.get(pref) or {}
            linhas += ["", f"# ---- {v.get('site') or valores.get(pref + 'SITE') or pref}"
                           + (f"  ({v.get('ficheiro')})" if v.get("ficheiro") else "")]
            ant = pref
        linhas.append(f'{k}="{valores[k]}"')
    return "\n".join(linhas) + "\n"


def _sem_decisao(v: dict, val: dict) -> bool:
    """Sites que nao aparecem em Decisoes: ja no php-fpm, ou sem PHP (a nao ser que se tenha pedido para os migrar)."""
    return v.get("estado") == "php-fpm" or (v.get("estado") == "sem DocumentRoot"
                                            and val.get((v.get("chave") or "") + "MIGRAR") != "s")


def decisoes_do_form(cid: int, f) -> str:
    """Formulario Decisoes -> texto do env (mantem as chaves que o formulario nao mostra)."""
    rel = relatorio(cid) or {}
    val = env_parse(env_dados(cid).get("texto") or "")
    for k, _r, tipo, _d in GLOBAIS:
        v = (f.get(k) or "").strip().replace('"', "")
        if tipo == "int" and v and not v.isdigit():
            raise ValueError(f"{k}: tem de ser um número")
        if tipo == "sn01":
            v = "1" if f.get(k) == "1" else "0"
        if v:
            val[k] = v
        else:
            val.pop(k, None)
    for k, _r, _d in AUTOS:
        val[k] = "s" if f.get(k) == "s" else "n"
    for v in (rel.get("vhosts") or []):
        p = v.get("chave") or ""
        if not p or _sem_decisao(v, val):      # nao estao no formulario: ficam como estavam
            continue
        val[p + "SITE"] = v.get("site") or ""
        val[p + "FICHEIRO"] = v.get("ficheiro") or ""
        val[p + "MIGRAR"] = "s" if f.get(p + "MIGRAR") == "s" else "n"
        pool = (f.get(p + "POOL") or "").strip()
        if pool and not re.match(r"^[A-Za-z0-9._-]+$", pool):
            raise ValueError(f"{v.get('site')}: nome do pool inválido ({pool})")
        if pool:
            val[p + "POOL"] = pool
        else:
            val.pop(p + "POOL", None)
        for d in v.get("diretivas") or []:
            ch = d.get("chave") or ""
            a = f.get(ch) or "manter"
            if a == "valor":
                novo = (f.get(ch + "__valor") or "").strip()
                if "\n" in novo:
                    raise ValueError("valor com mudança de linha")
                a = "valor:" + novo
            elif a not in ACOES_PARAM:
                a = "manter"
            val[ch] = a
        for e in v.get("env") or []:
            val[e["chave"]] = "s" if f.get(e["chave"]) == "s" else "n"
        if v.get("htaccess"):
            val[p + "HTACCESS"] = "s" if f.get(p + "HTACCESS") == "s" else "n"
    return env_render(val, rel)


def vista_decisoes(cid: int) -> dict:
    """Valores atuais para o formulario (env do portal, senao o que veio no relatorio, senao os defeitos)."""
    rel = relatorio(cid) or {}
    val = env_parse(env_dados(cid).get("texto") or "")
    glob = [{"chave": k, "rotulo": r, "tipo": t, "valor": val.get(k, d), "defeito": d} for k, r, t, d in GLOBAIS]
    autos = [{"chave": k, "rotulo": r, "valor": val.get(k, d), "defeito": d, "nota": NOTAS_AUTO.get(k, "")} for k, r, d in AUTOS]
    vhs = []
    for v in rel.get("vhosts") or []:
        p = v.get("chave") or ""
        if _sem_decisao(v, val):
            continue
        dirs = []
        for d in v.get("diretivas") or []:
            a = val.get(d["chave"], d.get("acao") or "manter")
            dirs.append({**d, "acao_sel": "valor" if a.startswith("valor:") else a,
                         "novo": a[6:] if a.startswith("valor:") else ""})
        envs = [{**e, "sel": val.get(e["chave"], e.get("defeito") or "n")} for e in v.get("env") or []]
        vhs.append({**v, "migrar_sel": val.get(p + "MIGRAR", v.get("migrar") or "s"),
                    "pool_sel": val.get(p + "POOL", v.get("pool") or ""), "dirs": dirs, "envs": envs,
                    "ht_sel": val.get(p + "HTACCESS", "s")})
    def agrupar(grupos, itens):
        por = {x["chave"]: x for x in itens}
        return [{"titulo": t, "nota": n, "itens": [por[k] for k in ks]} for t, n, ks in grupos]
    return {"globais": agrupar(GRUPOS_GLOBAIS, glob), "autos": agrupar(GRUPOS_AUTO, autos), "vhosts": vhs}


def vista_vhosts(rel: dict | None) -> dict:
    """VirtualHosts para o portal: grupo (fpm/migrar/outros), itens por resolver e quantos sites partilham o pool."""
    sites, usos = [], {}
    por_site = agrupar_itens(rel)["por_site"]
    for v in (rel or {}).get("vhosts") or []:
        grupo = "fpm" if v.get("estado") == "php-fpm" else ("migrar" if v.get("estado") == "mod_php" else "outros")
        its = [i for i in por_site.get(v.get("site") or "", []) if i.get("quem") != "ok"]
        if grupo == "fpm" and v.get("pool"):
            usos.setdefault((v.get("pool_php"), v["pool"]), []).append(v.get("site"))
        sites.append({**v, "grupo": grupo, "itens": its,
                      "resolver": [i for i in its if i.get("quem") in ("decisao", "humano")]})
    for s in sites:
        s["partilhado"] = [x for x in usos.get((s.get("pool_php"), s.get("pool")), []) if x != s.get("site")] if s["grupo"] == "fpm" else []
    return {"sites": sites, "n": {g: sum(1 for s in sites if s["grupo"] == g) for g in ("fpm", "migrar", "outros")},
            "avisos": sum(1 for s in sites if s["resolver"])}


# ============================================================ servidores
def servidores() -> list[dict]:
    """Clientes com Apache (o agente 1.10.0+ diz-o) ou que ja tem dados de migracao."""
    out = []
    for c in clientes.listar():
        info = c.get("info") or {}
        pf = info.get("phpfpm") if isinstance(info.get("phpfpm"), dict) else {}
        rel = relatorio(c["id"])
        if not pf.get("apache") and not rel:
            continue
        ult = ultimo_comando(c["id"])
        out.append({"c": c, "pf": pf, "rel": rel, "ult": ult, "env": bool(env_dados(c["id"]).get("texto")),
                    "agente_ok": _v(c.get("versao") or "0") >= VERSAO_AGENTE})
    return out


def candidatos() -> list[dict]:
    """Clientes que ainda nao aparecem (agente antigo, sem informacao de Apache): para analisar mesmo assim."""
    ja = {s["c"]["id"] for s in servidores()}
    return [c for c in clientes.listar() if c["id"] not in ja and (c.get("familia") or (c.get("info") or {}).get("familia")) != "redhat"]


def ultimo_comando(cid: int) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT * FROM cliente_comandos WHERE cliente_id = ? AND tipo = 'phpfpm' ORDER BY id DESC", (cid,))
    if r:
        r["acao"] = _acao(r)
    return r


def acao_de(args: dict) -> str:
    """Acao do portal a partir dos argumentos do pedido (a que o agente corre pode ser outra: ACOES_AGENTE)."""
    return str(args.get("acao_portal") or args.get("acao") or "")


def _acao(r: dict) -> str:
    try:
        return acao_de(json.loads(r.get("args") or "{}") or {})
    except ValueError:
        return ""


def comandos(cid: int | None = None, limite: int = 200) -> list[dict]:
    rs = clientes.todos_comandos(cid, tipo="phpfpm", limite=limite)
    for r in rs:
        r["acao"] = _acao(r)
        r["altera"] = ACOES.get(r["acao"], ("", "", False))[2]
    return rs


# ============================================================ pedidos ao agente
def pedir(cid: int, acao: str, por: str = "") -> int:
    if acao not in ACOES:
        raise ValueError("ação desconhecida")
    c = clientes.obter(cid) or {}
    if not c:
        raise ValueError("cliente não encontrado")
    if not os.path.exists(SCRIPT):
        raise ValueError(f"falta o script no portal: {SCRIPT}")
    with store.tx() as t:
        ativo = t.one("SELECT id FROM cliente_comandos WHERE cliente_id = ? AND tipo = 'phpfpm' "
                      "AND estado IN ('PENDENTE', 'EM CURSO')", (cid,))
    if ativo:
        raise ValueError(f"já há uma operação a decorrer neste servidor (#{ativo['id']})")
    args = {"acao": ACOES_AGENTE[acao][0], "acao_portal": acao} if acao in ACOES_AGENTE else {"acao": acao}
    cmd = clientes.criar_comando(cid, "phpfpm", json.dumps(args), por)
    rot, desc, altera = ACOES[acao]
    clientes.comando_linha(cmd, f"pedido por {por or 'portal'}: {rot} — {desc}")
    tem_env = bool(env_dados(cid).get("texto"))
    clientes.comando_linha(cmd, "env: " + ("o do portal (Decisões)" if tem_env else "nenhum — valores por defeito do script"))
    if _v(c.get("versao") or "0") < VERSAO_AGENTE:
        clientes.comando_linha(cmd, f"o agente {c.get('versao') or '(sem versão)'} não faz a migração PHP-FPM "
                                    f"(a partir da {'.'.join(map(str, VERSAO_AGENTE))}): atualize-o em Clientes → Agentes")
        clientes.comando_estado(cmd, "ERRO")
    elif altera and not ((c.get("info") or {}).get("phpfpm") or {}).get("gerir"):
        clientes.comando_linha(cmd, "o agente não permite alterações ao Apache/PHP pelo portal: no servidor, "
                                    "sudo agente-portal configurar --gerir-phpfpm")
        clientes.comando_estado(cmd, "ERRO")
    return cmd


def entregar(c: dict, cmd_id: int) -> dict:
    """Pedido do agente: o script e o env deste cliente."""
    r = clientes.comando(cmd_id)
    if not r or r["cliente_id"] != c["id"] or r["tipo"] != "phpfpm":
        raise LookupError("comando não encontrado")
    txt = open(SCRIPT, encoding="utf-8").read()
    clientes.comando_linha(cmd_id, f"o agente descarregou o script ({script_info()['versao']}) e o env")
    env = env_dados(c["id"]).get("texto") or ""
    if _acao(r) in ACOES_AGENTE:       # so para esta execucao: no script vale a ultima linha de cada chave
        env = (env.rstrip("\n") + "\n" if env.strip() else "") + ACOES_AGENTE[_acao(r)][1] + "\n"
    return {"script": txt, "sha256": hashlib.sha256(txt.encode()).hexdigest(), "env": env}


def guardar_resultado(cid: int, cmd_id: int, dados: dict) -> None:
    """Resultado enviado pelo agente no fim: relatorio, resumo e (na simulacao) o env com as decisoes por defeito."""
    res = dados.get("resultado") if isinstance(dados.get("resultado"), dict) else {}
    acao = str(dados.get("acao") or "")
    rel = res.get("relatorio") if isinstance(res.get("relatorio"), dict) else None
    if rel:
        _gravar(cid, "phpfpm_rel", {**rel, "_cmd": cmd_id, "_acao": acao})
    if acao == "simular" and isinstance(dados.get("env"), str) and dados["env"].strip():
        atual = env_dados(cid)
        if atual.get("origem") != "portal" or not atual.get("texto"):
            _gravar(cid, "phpfpm_env", {"texto": dados["env"], "por": "simulação", "origem": "simulacao"})
        else:      # o utilizador ja editou: so acrescenta as chaves que faltam
            val = env_parse(atual["texto"])
            novo = env_parse(dados["env"])
            for k, v in novo.items():
                val.setdefault(k, v)
            _gravar(cid, "phpfpm_env", {"texto": env_render(val, rel or relatorio(cid)), "por": atual.get("por"),
                                        "origem": "portal"})
    _gravar(cid, f"phpfpm:{cmd_id}", {"acao": acao, "rc": dados.get("rc"), "resumo": res.get("resumo") or [],
                                      "dry_run": res.get("dry_run"), "log": dados.get("log") or "",
                                      "tem_relatorio": bool(rel)})
    with store.tx() as t:      # guarda so os ultimos 50 resultados
        velhos = t.all("SELECT id FROM cliente_dados WHERE cliente_id = ? AND tipo LIKE 'phpfpm:%' ORDER BY id DESC", (cid,))[50:]
        for v in velhos:
            t.run("DELETE FROM cliente_dados WHERE id = ?", (v["id"],))


def terminou(cmd_id: int, estado: str) -> None:
    """Evento no fim das operacoes que alteram o servidor."""
    r = clientes.comando(cmd_id) or {}
    acao = _acao(r)
    if not ACOES.get(acao, ("", "", False))[2]:
        return
    c = clientes.obter(r.get("cliente_id")) or {}
    try:
        from flask import url_for
        link = url_for("phpfpm.execucao", cmd_id=cmd_id)
    except Exception:  # noqa: BLE001 - fora de um pedido
        link = ""
    res = resultado(r.get("cliente_id"), cmd_id) or {}
    linhas = [f"{x.get('site') or x.get('ficheiro')}: {x.get('estado')}" for x in res.get("resumo") or []]
    eventos.emitir("phpfpm.execucao", "sucesso" if estado == "OK" else "erro",
                   f"{c.get('nome', '?')}: {ACOES[acao][0]} (PHP-FPM) {'concluído' if estado == 'OK' else 'falhou'} (#{cmd_id})",
                   "\n".join(linhas[:30]), link, dados={"cliente": c.get("nome", "")})


# ============================================================ apresentacao do relatorio
def agrupar_itens(rel: dict | None) -> dict:
    """Itens por quem (auto/decisao/humano/ok) e os do servidor separados dos dos sites."""
    out = {"servidor": [], "auto": [], "decisao": [], "humano": [], "por_site": {}}
    for i in (rel or {}).get("itens") or []:
        if i.get("area") != "vhost":
            out["servidor"].append(i)
        else:
            out["por_site"].setdefault(i.get("site") or "", []).append(i)
        if i.get("quem") in ("auto", "decisao", "humano"):
            out[i["quem"]].append(i)
    return out
