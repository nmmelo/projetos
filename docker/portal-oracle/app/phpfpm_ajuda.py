"""Explicacoes dos avisos da analise (modulo Migracao PHP-FPM): o que significa, porque importa e como resolver.

Os comandos usam os valores do relatorio do servidor (versao do PHP, ficheiros, pools, pasta do Oracle); so quando a
analise nao os conhece ficam por preencher, em MAIUSCULAS. O portal so os mostra: quem os corre e o administrador.
"""
import re
import shlex

ORACLE = "LD_LIBRARY_PATH (Oracle/oci8)"


def _q(x) -> str:
    return shlex.quote(str(x or ""))


def _linha_de(detalhe: str) -> tuple:
    """'<ficheiro> linha <n>: ...' -> (ficheiro, n)"""
    m = re.match(r"^(/\S+) linha (\d+):", detalhe or "")
    return (m.group(1), m.group(2)) if m else ("", "")


def _oracle(rel: dict, svc: str, fpm: str) -> dict:
    o = rel.get("oracle") if isinstance(rel.get("oracle"), dict) else {}
    pasta, sit = o.get("pasta") or "", o.get("situacao") or ""
    conf = [c for c in o.get("conf") or [] if isinstance(c, dict)]
    maus = [c for c in conf if c.get("ficheiro") and c.get("pasta") and not c.get("tem")]
    outros = [c for c in conf if c.get("ficheiro") and c.get("tem") and pasta and c.get("pasta") != pasta]
    passos = []
    if sit == "sem_cliente" or not pasta:
        passos.append(("Procurar a pasta que tem o ficheiro libclntsh.so. Se não aparecer nada, falta instalar o Oracle Instant Client.",
                       'sudo find / -name "libclntsh.so*" 2>/dev/null'))
    alvo = pasta or "/PASTA/DO/ORACLE"
    if sit == "dependencias":
        falta = o.get("falta") or ""
        passos.append((f"Instalar os pacotes que têm as bibliotecas em falta: {falta}."
                       + (" A libaio.so.1 vem no pacote libaio1 (libaio1t64 a partir do Ubuntu 24.04, onde o ficheiro se chama "
                          "libaio.so.1t64 e pode ser preciso criar uma ligação com o nome antigo)." if "libaio" in falta else ""),
                       "apt-cache search libaio" if "libaio" in falta else None))
    elif sit != "sem_ldconfig":
        trocar = maus + (outros if sit == "outra_versao" else [])
        vistos = set()
        for c in trocar:
            f, d = c["ficheiro"], c["pasta"]
            if (f, d) in vistos:
                continue
            vistos.add((f, d))
            esc = re.sub(r"([\\.*^$\[\]|])", r"\\\1", d)
            expr = f"s|^[[:space:]]*{esc}/*[[:space:]]*$|{alvo}|"
            passos.append((f"Trocar {d} por {alvo} em {f} (a cópia do ficheiro fica em {f}.bak)."
                           + (" Confirme antes que nenhum outro programa deste servidor precisa do cliente antigo." if c.get("tem") else ""),
                           f"sudo sed -i.bak {_q(expr)} {_q(f)}\ncat {_q(f)}"))
        if not trocar:
            passos.append((f"Registar a pasta {alvo} no sistema.",
                           f"echo {_q(alvo)} | sudo tee -a /etc/ld.so.conf.d/oracle.conf"))
    passos += [("Aplicar e confirmar: o resultado deve mostrar " + (f"a pasta {alvo}." if pasta else "a pasta certa."),
                "sudo ldconfig\nldconfig -p | grep libclntsh"),
               ("Reiniciar o php-fpm e confirmar que carrega o oci8, sem o LD_LIBRARY_PATH da sessão (que esconderia o problema).",
                f"sudo systemctl restart {svc}\nsudo env -u LD_LIBRARY_PATH {fpm} -m | grep -i oci8"),
               ("Se o último comando não mostrar oci8, a extensão não está ativa no php-fpm: ver os avisos php.ini e Extensões. "
                "Se mostrar, volte a fazer Analisar.", None)]
    return {"significa": "O oci8 (ligação do PHP ao Oracle) precisa das bibliotecas do cliente Oracle. O Apache encontra-as pelo "
                         "LD_LIBRARY_PATH do envvars, mas o php-fpm é outro serviço e não lê esse ficheiro. O env[] do pool também não "
                         "serve, porque só é aplicado depois de o oci8 ser carregado.",
            "importa": "Sem estas bibliotecas o oci8 não carrega e os sites que usam Oracle deixam de ligar à base de dados. "
                       "Com o cliente de outra versão, o oci8 pode falhar.",
            "passos": passos}


def _pools_max(detalhe: str) -> str:
    m = re.search(r"pior caso (\d+) MB \(pm\.max_children=(\d+).* para (\d+) MB", detalhe or "")
    if not m or not int(m.group(1)):
        return ""
    n = max(1, int(m.group(2)) * int(m.group(3)) * 8 // 10 // int(m.group(1)))
    return f" Com os valores deste servidor, {n} por pool já cabe em 80% da RAM."


def explicar(item: dict, rel: dict | None) -> dict | None:
    """Ajuda de um item da analise: {significa, importa, passos: [(texto, comando ou None)]}; None = sem ajuda."""
    rel = rel or {}
    if item.get("quem") not in ("auto", "decisao", "humano"):
        return None
    nome, det, site = item.get("item") or "", item.get("detalhe") or "", item.get("site") or ""
    php = rel.get("php") or {}
    ver = php.get("versao") or "X.Y"
    svc = php.get("servico") or f"php{ver}-fpm"
    fpm, etc = f"php-fpm{ver}", f"/etc/php/{ver}"
    pools = php.get("pool_dir") or f"{etc}/fpm/pool.d"
    vh = next((v for v in rel.get("vhosts") or [] if v.get("site") == site), {}) if site else {}
    ficheiro, docroot = vh.get("ficheiro") or "FICHEIRO_DO_VHOST", vh.get("docroot") or "/PASTA/DO/SITE"
    pool = f"{pools}/{vh.get('pool') or 'NOME_DO_POOL'}.conf"
    testar = "sudo apache2ctl configtest && sudo systemctl reload apache2"
    ini = [d for d in rel.get("php_ini") or [] if d.get("diretiva") not in ("extension", "zend_extension")]

    def r(significa, importa="", *passos):
        return {"significa": significa, "importa": importa, "passos": list(passos)}

    if nome == ORACLE:
        return _oracle(rel, svc, fpm)
    if nome == "php.ini":
        if "só existe depois" in det:
            return r("O php-fpm tem um php.ini próprio, que ainda não existe porque o php-fpm não está instalado.",
                     "Um php.ini novo vem com os valores de origem, sem os ajustes feitos no do Apache.",
                     ("Instalar o php-fpm antes de migrar.", f"sudo apt-get install {svc}"),
                     ("No portal: Analisar, para comparar os dois ficheiros, e Copiar php.ini se houver diferenças.", None))
        return r("O mod_php usa o apache2/php.ini e o php-fpm usa o fpm/php.ini. Os dois têm valores diferentes.",
                 "Depois de migrados, os sites passam a usar o fpm/php.ini: podem mudar limites de memória e de upload, o fuso horário, "
                 "a codificação ou as extensões carregadas.",
                 ("Ver a lista das diferenças neste aviso.", None),
                 ("Para os sites ficarem como estão hoje: Copiar php.ini e depois Reload (guarda cópia do atual).", None),
                 (("Se preferir manter o ficheiro do php-fpm, altere só as diretivas de que os sites precisam"
                   + (f" (ex. {', '.join(d['diretiva'] for d in ini[:3])})" if ini else "") + " e faça Reload."),
                  f"sudo nano {etc}/fpm/php.ini"))
    if nome == "Extensões do php.ini":
        return r("Estas extensões são carregadas por linhas extension= do apache2/php.ini, que o php-fpm não lê.",
                 "Os sites que usam estas extensões dão erro de função ou classe inexistente depois de migrados.",
                 ("No portal: Copiar php.ini e depois Reload.", None),
                 ("Confirmar as extensões carregadas pelo php-fpm.", f"sudo {fpm} -m"))
    if nome == "Extensões":
        return r("Estas extensões estão ativas para o Apache mas não para o php-fpm (pastas conf.d diferentes).",
                 "A ação Migrar não as ativa: os sites que precisam delas falham.",
                 ("No portal, antes de Migrar: php.ini / extensões e depois Reload.", None),
                 ("Confirmar.", f"sudo {fpm} -m"))
    if nome == "Sistema":
        return r("O script usa apt, a2enmod e a estrutura /etc/apache2 do Ubuntu e do Debian.",
                 "Noutra distribuição os comandos e as pastas são diferentes.",
                 ("Não use Migrar neste servidor: faça a migração à mão.", None))
    if nome == "Apache":
        return r("O comando do Apache não foi encontrado.", "Sem Apache não há virtualhosts para migrar.",
                 ("Confirmar se o Apache está instalado.", "dpkg -l apache2"))
    if nome == "PHP da linha de comando":
        return r("O comando php e o PHP do Apache são de versões diferentes.",
                 "Não impede a migração: os sites ficam na versão do Apache e os scripts do cron na da linha de comando.",
                 ("Só se quiser a mesma versão nos dois, escolha-a (afeta os scripts do cron).", "sudo update-alternatives --config php"))
    if nome == "Versão do php-fpm":
        return r("O php-fpm instalado não é da mesma versão do PHP do Apache.", "O código dos sites pode não ser compatível com outra versão.",
                 ("Ver a que pacote pertence o comando.", f"{fpm} -v\ndpkg -S \"$(readlink -f \"$(command -v {fpm})\")\""),
                 ("Reinstalar o pacote da versão certa.", f"sudo apt-get install --reinstall php{ver}-fpm"))
    if nome.startswith("php-fpm "):
        if item.get("quem") == "auto":
            return r("O php-fpm ainda não está instalado.", "A ação Migrar instala-o. Fica com um php.ini de origem, diferente do que o Apache usa.",
                     ("Recomendado: instalar antes, para poder comparar e copiar o php.ini antes de migrar.", f"sudo apt-get install php{ver}-fpm"),
                     ("No portal: Analisar outra vez.", None))
        return r("O php-fpm não está instalado e o apt não encontra o pacote desta versão.",
                 "Sem o php-fpm da mesma versão não é possível migrar.",
                 ("Ver de que repositório veio o PHP atual.", f"apt-cache policy php{ver}-cli libapache2-mod-php{ver}"),
                 ("Voltar a ativar esse repositório. No Ubuntu, as versões que não são as de origem costumam vir deste.",
                  "sudo add-apt-repository ppa:ondrej/php\nsudo apt-get update"),
                 ("Instalar.", f"sudo apt-get install php{ver}-fpm"))
    if nome == "Módulos do Apache":
        return r("O Apache precisa destes módulos para passar os pedidos PHP ao php-fpm.", "Não é preciso fazer nada: a ação Migrar ativa-os.")
    if nome == "MPM":
        return r("O mod_php obriga ao modo prefork, em que cada ligação ocupa um processo inteiro do Apache.",
                 "Não é preciso fazer nada agora: ao Desativar mod_php, o Apache passa para o modo event, que gasta menos memória.")
    if nome == "Pasta dos pools":
        if item.get("quem") == "auto":
            return r("A pasta dos pools ainda não existe.", "Não é preciso fazer nada: é criada pelo script ou pela instalação do php-fpm.")
        return r("A configuração do php-fpm não lê a pasta onde o script cria os pools.",
                 "Os pools dos sites não arrancam e os sites dão erro 503.",
                 ("Ver a linha include atual.", f"grep -n include {etc}/fpm/php-fpm.conf"),
                 (f"Corrigi-la para include={pools}/*.conf e validar.", f"sudo nano {etc}/fpm/php-fpm.conf\nsudo {fpm} -t"))
    if nome == "Variáveis do envvars":
        return r("O Apache define estas variáveis no envvars e o php-fpm não o lê.",
                 "Não é preciso fazer nada: o script passa-as para cada pool. Pode escolher quais na aba Decisões.")
    if nome == "Diretiva PHP global":
        f, n = _linha_de(det)
        return r("Há uma diretiva php_* fora dos virtualhosts, que o script não altera.",
                 "Com o php-fpm deixa de ter efeito, e ao desativar o mod_php o Apache não arranca se a linha não estiver dentro de um <IfModule>.",
                 ("Pôr o valor no php.ini do php-fpm (todos os sites) ou no pool de cada site.", f"sudo nano {etc}/fpm/php.ini"),
                 ("Comentar a linha antes de Desativar mod_php e validar. Até lá os sites ainda no mod_php precisam dela.",
                  (f"sudo sed -i.bak {_q(n + 's/^/#/')} {_q(f)}\n" if f else "") + testar))
    if nome == "PHP noutras extensões":
        f, n = _linha_de(det)
        return r("O Apache está configurado para correr como PHP ficheiros com outra extensão (ex. .inc ou .html).",
                 "O php-fpm só recebe .php, .phar e .phtml: os outros ficheiros podem ser mostrados como texto, com o código à vista.",
                 ("Se a extensão não for usada, basta comentar a linha.", f"sudo nano {('+' + n + ' ' + _q(f)) if f else _q(ficheiro)}"),
                 ("Se for usada, acrescente-a depois de migrar ao <FilesMatch> do virtualhost e ao security.limit_extensions do pool "
                  "(ex. security.limit_extensions = .php .phar .phtml .inc).", f"sudo {fpm} -t && sudo systemctl reload {svc}\n{testar}"))
    if nome == "Não usados":
        return r("São ficheiros de sites que não estão ativos no Apache.", "Não afetam a migração.",
                 ("Se já não forem precisos: ligar Marcar os sites não usados em Decisões e usar Marcar não usados. "
                  "Só lhes muda o nome para .delete.", None))
    if nome == "Memória dos pools":
        return r("É a memória gasta se todos os processos de todos os sites chegassem ao limite ao mesmo tempo. É raro, mas possível.",
                 "Se acontecer, o servidor usa swap ou mata processos.",
                 ("Baixar o pm.max_children em Decisões → Predefinições do pool." + _pools_max(det), None),
                 ("Depois de migrar, ver a memória que cada processo gasta de facto (RSS, em KB).", f"ps -o rss,args --sort=-rss -C {fpm}"))
    if nome == "memory_limit -1":
        return r("Há sites sem limite de memória por pedido.", "Um único pedido pode gastar a memória toda do servidor.",
                 ("Em Decisões, dar outro valor ao memory_limit desses sites (ex. 512M).", None))
    if nome == "Link quebrado":
        return r("O sites-enabled tem uma ligação para um ficheiro que não existe.", "O site não está a funcionar e o script ignora-o.",
                 ("Se já não for preciso, retirar a ligação e validar.", f"sudo rm {_q((rel.get('apache') or {}).get('sites_enabled', '/etc/apache2/sites-enabled') + '/' + site)}\n{testar}"),
                 ("Se for preciso, repor o ficheiro que falta.", None))
    if nome == "Fora do sites-available":
        return r("O site ativo aponta para um ficheiro fora da pasta sites-available.",
                 "Sem perguntas, o script não altera esse ficheiro: o site é ignorado e fica no mod_php.",
                 ("Mover o ficheiro para o sites-available, ativá-lo com a2ensite e voltar a Analisar.", None))
    if nome == "Não migrar":
        return r("Foi decidido não migrar este site.", "Deixa de funcionar quando o mod_php for desativado.",
                 ("Para o migrar, marcar Migrar este virtualhost em Decisões.", None))
    if nome == "Pool do site":
        if vh.get("pool_situacao") == "parado":
            v = vh.get("pool_php") or ver
            return r("O pool deste site está configurado, mas o php-fpm não o tem a correr.", "O site dá erro 503 nas páginas PHP.",
                     ("Validar a configuração e recarregar.", f"sudo php-fpm{v} -t && sudo systemctl reload-or-restart php{v}-fpm"),
                     ("Ver o estado e os últimos erros.", f"systemctl status php{v}-fpm --no-pager\nsudo journalctl -u php{v}-fpm -n 30 --no-pager"))
        return r("O virtualhost aponta para um socket ou porta que não está em nenhum ficheiro da pasta dos pools.",
                 "O site dá erro 503 nas páginas PHP, a não ser que outro serviço atenda aí.",
                 ("Ver o que o virtualhost usa e o que os pools têm.",
                  f"grep -nEi 'proxy:|fcgi:' {_q(ficheiro)}\ngrep -nE '^[[:space:]]*(\\[|listen[[:space:]]*=)' {_q(pools)}/*.conf"),
                 ("Corrigir o SetHandler para o socket do pool certo, ou criar o pool em falta, e validar.",
                  f"sudo {fpm} -t && sudo systemctl reload {svc}\n{testar}"))
    if nome == "Nome do pool":
        return r("O nome proposto para o pool já existe.", "Dois pools com o mesmo nome impedem o php-fpm de arrancar, por isso o script usa outro.",
                 ("Para escolher o nome, preencher Nome do pool em Decisões.", None),
                 ("Ver os pools que existem.", f"ls {_q(pools)}"))
    if nome == "Pool":
        return r("Cada site fica com o seu próprio pool (processos e configuração separados).", "Não é preciso fazer nada: a ação Migrar cria-o e guarda cópia do virtualhost.")
    if nome == "Diretivas php_*":
        return r("As diretivas php_* do virtualhost só funcionam com o mod_php.", "Não é preciso fazer nada: a ação Migrar passa-as para o pool. Pode alterar cada uma em Decisões.")
    if nome == "include_path":
        if item.get("quem") == "auto":
            return r("O site não define include_path.", "O script põe o padrão. Para o mudar ou desligar: Decisões → Predefinições do pool.")
        return r("O include_path do site não é igual ao padrão.", "É onde o PHP procura os ficheiros incluídos: com o valor errado o site dá erro. Por defeito fica o do site.",
                 ("Normalmente deixar como está. Para usar o padrão, escolher Usar o include_path padrão em Decisões.", None))
    if nome.startswith("ini_set("):
        return r("O código do site muda este valor enquanto corre, e o script passa-o para o pool como fixo (php_admin_value).",
                 "Um valor fixo não pode ser mudado pelo código: o ini_set() deixa de ter efeito.",
                 ("Se o código precisar de o mudar: Decisões → Predefinições do pool → php_value → php_admin_value: Não.", None),
                 ("Ou, em Decisões, dar à diretiva um valor que chegue para todos os casos.", None))
    if nome == "Funções do mod_php":
        return r("O código usa funções que só existem quando o PHP corre dentro do Apache.", "Dão erro fatal no php-fpm, nas páginas que as usam.",
                 ("Encontrar todas as utilizações.", "grep -rnE --include='*.php' --include='*.inc' '(apache_(note|setenv|getenv|get_modules|get_version|lookup_uri|reset_timeout)|virtual)[[:space:]]*\\(' " + _q(docroot)),
                 ("Alterar o código: apache_getenv() por getenv() ou $_SERVER, virtual() por include. As outras podem ser protegidas com function_exists().", None))
    if nome == "Autenticação HTTP":
        return r("O código lê o utilizador e a password da autenticação HTTP, que o Apache não passa ao php-fpm por omissão.", "O login desses sites deixa de funcionar.",
                 (f"Acrescentar CGIPassAuth On dentro do <Directory {docroot}> do virtualhost.", f"sudo nano {_q(ficheiro)}"), ("Validar e aplicar.", testar))
    if nome == "DocumentRoot":
        return r("A pasta do site não existe neste servidor.", "O site não funciona, e o script não consegue verificar o código nem os .htaccess.",
                 ("Confirmar a pasta e se falta montar algum disco.", f"ls -ld {_q(docroot)}\nfindmnt"),
                 ("Se o site já não for usado, desativá-lo.", f"sudo a2dissite {_q(ficheiro.rsplit('/', 1)[-1].removesuffix('.conf'))}\n{testar}"))
    if nome == ".htaccess":
        return r("O php-fpm não lê as diretivas php_* dos .htaccess.", "Não é preciso fazer nada: a ação Migrar passa-as para um .user.ini na mesma pasta, com cópia. Pode desligar em Decisões.")
    if nome == ".htaccess com php_admin_*":
        return r("Há diretivas php_admin_* num .htaccess, onde não são permitidas.", "Não têm efeito num .user.ini e o Apache pode dar erro 500 nessa pasta.",
                 ("Ver as linhas.", f"grep -rnEi --include=.htaccess '^[[:space:]]*php_admin_' {_q(docroot)}"),
                 (f"Depois de migrar, passar os valores para {pool}, no formato php_admin_value[nome] = valor, e apagar as linhas do .htaccess.",
                  f"sudo {fpm} -t && sudo systemctl reload {svc}"))
    if nome == "Include no vhost":
        return r("O virtualhost inclui outros ficheiros, que o script não analisa.", "Se tiverem diretivas php_*, deixam de ter efeito no php-fpm e impedem o Apache de arrancar sem o mod_php.",
                 ("Ver que ficheiros são incluídos.", f"grep -nEi '^[[:space:]]*Include' {_q(ficheiro)}"),
                 ("Procurar diretivas php_* na configuração do Apache.", "grep -rnEi '^[[:space:]]*php_(admin_)?(value|flag)' /etc/apache2/"),
                 ("Se houver, passá-las para o pool do site e comentar as linhas depois de migrar.", None))
    return None
