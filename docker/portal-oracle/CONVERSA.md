# Conversa: portal Oracle em Python (Docker)

Chat de 5 a 6 de novembro de 2026. As perguntas estão como foram escritas; as respostas
estão resumidas, mas mantêm os comandos e as conclusões. Os ficheiros finais estão nesta pasta.
O script de shrink que o portal executa está em [`oracledb/query/shrink_tablespace`](../../oracledb/query/shrink_tablespace).

---

## 1. Portal em Python para o shrink

**Pergunta:**
> é possível colocar neste script e colocar num portal desenvolvido em python , que permita escolher a base de dados, tendo para isso uma zona de configuração de base de dados, onde colocamos o host, porta, SID, ServiceName, PDB, user, password (encriptada) e se é user normal ou sysdba, devendo usar para isso algum driver em python que permita fazer a ligação da base de dados

**Resposta:**

| Componente | Escolha |
|---|---|
| Web | Flask + Gunicorn + Nginx |
| Driver Oracle | `python-oracledb` em modo *thin* (sem Oracle Instant Client) |
| Passwords | Cifradas com Fernet (`data/fernet.key`) |
| Execução | Em segundo plano; passo atual lido de `V$SESSION.ACTION`; log e cancelamento (`KILL SESSION`) |

---

## 2. Primeiros problemas com o docker-compose v1

| Erro | Causa e solução |
|---|---|
| `yaml.parser.ParserError` | Indentação: `volumes:` com 2 espaços em vez de 4 |
| `Utilizador ou password invalidos` | O `docker-compose` **v1** não converte `$$` em `$` no `.env`. O `manage.py hash-password` passou a mostrar as duas versões, e o portal aceita ambas |

---

## 3. Utilizadores, perfis, backups e contentor único

**Pergunta (resumo):**
> permitir criar utilizadores, perfil ... escolher que base de dados podemos ver e o que fazer ... apenas um container com o pyhton e o nginx, tambem deve ter o openssh ... vscode ... mariadb ou postgres ... git ... ping, ip, vim, nano, cron ... minha area ... O admin é o único utilizador local, ficheiro ... backup ... Home page, onde temos o numero de base de dados.

**Resposta:**

| Pedido | Implementação |
|---|---|
| Home | Nº de bases de dados, execuções em curso e nas últimas 24 h, último backup |
| Perfis | Bases de dados visíveis + permissões (`tablespaces.ver`, `shrink.analise`, `shrink.executar`, `config.bds`, `config.portal`). Para novas funcionalidades basta registar a ação em `app/auth.py` |
| Admin | Único utilizador local, em `data/admin.json` (`manage.py set-admin-password`) |
| Configuração | Abas **Bases de dados** e **Portal** (Geral, Armazenamento, Utilizadores, Perfis, Backups) |
| Armazenamento | SQLite, MariaDB ou PostgreSQL, local ou remoto, com cópia dos dados |
| Backups | Criar, importar (juntar/substituir), descarregar, remover ficheiro e registo; `manage.py backup --prune` no cron |
| Contentor | Nginx + Gunicorn + OpenSSH + cron + git, geridos pelo supervisord |

---

## 4. SSH com utilizadores pessoais

**Pergunta:**
> quero incluir as chaves publica de dois utilizadores, o <utilizador1> e o <utilizador2> no container, com sudoers.

**Resposta:** um ficheiro `data/ssh/users/<utilizador>.pub` por pessoa. No arranque, o contentor cria a conta
(UID fixo em `.uid`), dá-lhe sudo `NOPASSWD` e adiciona-a aos grupos `sshusers` e `portal`.

Problema encontrado no NAS Synology (`/volume1`): `Could not open user '<utilizador>' authorized keys ...: Permission denied`.
O `sshd` lê as chaves com a identidade do utilizador e a ACL da partilha impedia a leitura. As chaves passaram
para `/etc/ssh/authorized_keys/<utilizador>`, dentro do contentor (`AuthorizedKeysFile`). Também foram
corrigidos os fins de linha Windows (CRLF) e as permissões das homes.

---

## 5. Tudo no mount do anfitrião

**Pergunta:**
> quero que app seja um mount e não seja copiado para a vm, porque a ideia é puder atualizar, se o container for destruído, pelo menos essa informação é guardada.

**Resposta:** a imagem só tem o sistema. O código (`app/`), as configurações (`docker/*.conf` e
`entrypoint.sh`, através de ligações simbólicas), os dados e as homes vêm todos da pasta do anfitrião.
Alterações ao `requirements.txt` são instaladas no arranque. O `.dockerignore` evita enviar `data/` para o build.

```yaml
volumes:
  - ./:/srv/portal          # código + data/
  - ./data/home:/home       # homes dos utilizadores
```

---

## 6. Ubuntu 26.04 e instalação sem Docker

**Perguntas:**
> e debian a distribuição, eu quero ubuntu 26.04
> pode ter no readme.md, o procedimento para instalar e configurar num servidor e não num container ...

**Resposta:**

| No Ubuntu 26.04 | Adaptação |
|---|---|
| Utilizador `ubuntu` com o UID 1000 na imagem | Removido |
| Python 3.14 + PEP 668 | venv em `/opt/venv` |
| sudo-rs por omissão | Instalado o `sudo` clássico, para o `sudoers.d` |

O README passou a ter a instalação num servidor: pacotes, utilizador `portal`, venv, `.env`, password do
admin, serviço systemd (`deploy/oracle-portal.service`), Nginx (`deploy/nginx-oracle-portal.conf`), HTTPS,
firewall e cron.

---

## 7. MariaDB como armazenamento

**Erro:**
> Erro: (1142, "SELECT command denied to user 'portal_oracle'@'172.17.0.1' for table `portal-oracle`.`settings`")

**Resposta:** a ligação funcionava, mas faltava o `GRANT` para o host de onde o contentor liga, com o nome da
base de dados entre backticks por causa do hífen:

```sql
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP
   ON `portal-oracle`.* TO 'portal_oracle'@'172.%';
```

---

## 8. Script de instalação num servidor (sem Docker)

Chat de 19 de novembro de 2026.

**Pergunta:**
> no projeto portal-oracle, pode por vezes ser necessário ter outro nome, por exemplo nome-portal, nesse sentido na opção de instalação num servidor (não docker), podemos ter um script que faça a instalação e configuração inicial, para não ser necessário alterar todas as referencias nos ficheiros, na qual diz logo qual a base de dados, se é local ou remote, se for remote, por exemplo dá os scripts ou indica onde está o sql para correr no postgres ou mysql para criar tudo o que for necessário, no caso do postgres o pg_hba.conf para permitir acesso remoto, qual o nginx se queremos SSL, na qual indicamos onde está o certificado, podemos manter os passos todos no README.MD na mesma para acrescentar a parte de ativar o SSL e o que é preciso de fazer, pode ser uma opção, para quem não percebe. [...] Podemos também aproveitar o projeto do extrair uma pasta do git, para não estar a fazer o download inteiro do repositorio projeto.

**Resposta:**

| Ficheiro | O que faz |
|---|---|
| `instalar.sh` | Instalação interativa: nome da instância (pasta, utilizador, serviço, site do Nginx e cron derivados do nome), código local ou só a pasta do portal no Git (sparse-checkout), base de dados SQLite/MariaDB/PostgreSQL local ou remota, Nginx com HTTP, certificado próprio ou Let's Encrypt, systemd, administrador, cron e firewall. Reconfigurar e `--desinstalar` |
| `deploy/*.tpl` | Templates do serviço systemd e do Nginx (HTTP e HTTPS) com marcadores `@NOME@`, `@DIR@`, ... (substituem os ficheiros com o nome fixo) |
| `deploy/bd/preparar-postgresql.sh` | No servidor PostgreSQL: utilizador e base de dados, linha no `pg_hba.conf`, `listen_addresses`, reload/restart e firewall só para o IP do portal |
| `deploy/bd/preparar-mariadb.sh` | No servidor MariaDB: base de dados, utilizador `'<util>'@'<IP>'` com GRANT, `bind-address` e firewall |
| `deploy/bd/*.sql` | SQL para quem prefere fazer à mão, com os passos de rede em comentário |
| `manage.py set-storage` / `show-storage` | Definir e testar a base de dados do portal pela linha de comandos |

Outras decisões:

- O código instalado passa a ser do `root` (só leitura para o utilizador de serviço), porque o root volta a correr o `instalar.sh` e os templates; `data/` e `.venv` ficam do utilizador de serviço.
- O `extrair_pasta_git.sh` passou a aceitar argumentos (`-r -b -p -d`), e a mesma lógica está embutida no `instalar.sh`, que pode ser descarregado sozinho.
- O README mantém o passo a passo manual, agora com variáveis (`NOME`, `DIR`, ...) e com o HTTPS explicado (validar certificado e chave, juntar a cadeia, template HTTPS, cookies seguros, testes).

---

## 9. Aparência configurável: título, rodapé, ícone e tema

Chat de 19 de novembro de 2026.

**Pergunta:**
> quero que seja possivel alterar o nome que aparece no login ou no portal, neste momento é Oracle · Gestão de espaço, ter na configuração uma zona portal, onde podemos alterar o titulo, rodape, faicon, o tema, podemos ter 2 ou 3 temas diferentes.

**Resposta:** nova aba **Configuração → Portal → Aparência** (o título saiu da aba Geral):

| O quê | Como ficou |
|---|---|
| Título, texto no login, rodapé | Campos de texto; `{ano}` no rodapé é trocado pelo ano atual |
| Favicon | Upload PNG/ICO/SVG até 32 KB, guardado na tabela `settings` (entra nos backups), servido em `/favicon.ico`. Tipo verificado pelo conteúdo; SVG com scripts recusado e servido com CSP. Ícone por omissão na cor do tema |
| Temas | Claro, Escuro e Oracle. O CSS passou a ter todas as cores em variáveis; cada tema é um bloco `html[data-tema="..."]` |
| Repor | Botão "Repor por omissão" |

Ficheiros: `app/aparencia.py` (temas e validações), `app/templates/config/appearance.html`, `app/static/favicon.svg`, `app/static/style.css`, rota `/favicon.ico` em `app/views/main.py`. Capturas em `docs/`.

---

## 10. Erro "Control server error: Permission denied" no Gunicorn

Chat de 19 de novembro de 2026.

**Pergunta:**
> [ERROR] Control server error: [Errno 13] Permission denied: '/opt/dba-portal/.gunicorn/guni

**Resposta:** o Gunicorn 25.1 passou a criar um control socket (`gunicornc`) em `$XDG_RUNTIME_DIR/gunicorn.ctl` ou em `$HOME/.gunicorn/`. Na instalação sem Docker o HOME do utilizador de serviço é a pasta do código, que o `instalar.sh` deixa só de leitura para o serviço. Correção no `deploy/portal.service.tpl`: `RuntimeDirectory=<nome>` e `Environment=XDG_RUNTIME_DIR=/run/<nome>`. Para instalações existentes: voltar a correr o `instalar.sh` ou `systemctl edit <nome>` com essas linhas (ver README, "Problemas conhecidos"). No Docker não acontece (HOME gravável).

---

## 11. instalar.sh: configuração guardada, menu e ajuda

Chat de 19 de novembro de 2026.

**Pergunta:**
> mas ao voltar fazer instalar.sh, devia mostrar as configurações já feitas, ou seja devem ser guardadas, podemos também incluir ajuda tipo instalar.sh --help [...]

**Resposta:**

| Antes | Agora |
|---|---|
| Respostas em `/opt/<nome>/.instalacao`, só lidas se se escrevesse o mesmo nome | Registo em `/etc/portal-oracle/<nome>.conf`; o script lista as instâncias e propõe a que corresponde à pasta onde corre |
| Gravadas só no fim (perdiam-se se a instalação falhasse) | Gravadas logo após a confirmação, marcadas como incompleta até ao fim |
| Não mostrava nada | Mostra a configuração guardada e um menu: rever, reaplicar sem perguntas, atualizar pelo Git, desinstalar, sair |
| `--ajuda` com o cabeçalho do ficheiro | `--help` completo; novas opções `NOME`, `--lista`, `--mostrar`, `--reaplicar`, `--atualizar` |

O ficheiro antigo `.instalacao` é lido e migrado.

---

## 12. Módulos, manutenção e sincronização sem indisponibilidade

Chat de 19 de novembro de 2026.

**Pergunta:**
> o problema, é que cada vez que faço sincronização do portal, depois o portal fica indisponivel, deve ser os ficheiros que vem do repositorio, também como é uma instalação no servidor, tudo o que seja docker, durante o processo de instalação, pode ser removido para garantir que não fica lixo. Também ter a opção nas configurações, a opção de colocar o portal em manutenção, tendo um editor html. Podemos também colocar tudo num modulo de oracle, ou seja o portal vai servir para mais coisas, a ideia é ter vários modulos, podemos fazer parecido ao projeto de portal no repositorio workspace, onde temos diversos modulos, podemos ativar ou desativar, cada modulo ativo ativa os menus, por exemplo oracle, deve aparecer uma aba oracle e depois diversas abas, com as funções, por exemplo definições, onde temos as configurações de base de dados. como vamos ter modulos, os perfis podem estar associados aos modulos.

**Resposta:**

| Tema | O que mudou |
|---|---|
| Portal indisponível depois de sincronizar | Causas: cópia como root muda o dono de `data/`; o Gunicorn continua com o código antigo; ficheiros antigos ficam. O serviço corrige as permissões ao arrancar (`ExecStartPre=+chown`), o `instalar.sh` substitui o código em vez de copiar por cima, e há `--verificar` (diagnóstico) e `--reaplicar` |
| Ficheiros do Docker no servidor | `Dockerfile`, `docker-compose.yml`, `.dockerignore` e `docker/` são removidos na instalação e na atualização |
| Reinício | O Nginx mostra "O portal está a reiniciar" (`app/static/indisponivel.html`) em vez de 502 |
| Manutenção | Configuração → Manutenção: ativar/desativar, editor HTML com pré-visualização, HTML filtrado, 503 para quem não gere o portal, aviso no login; `manage.py maintenance` e `instalar.sh --manutencao` |
| Módulos | `app/modulos.py` (registo) e `app/modules/oracle/` (Blueprint `/oracle`). Configuração → Módulos ativa/desativa; menu Oracle com abas Tablespaces, Shrink, Execuções e Definições (bases de dados) |
| Perfis por módulo | Permissão de acesso `modulo.oracle` e ações `oracle.*`; formulário agrupado por módulo, com as bases de dados dentro do Oracle. Perfis e backups antigos são convertidos; URLs antigos redirecionam |

Modelo seguido: o portal do repositório workspace (tabela de módulos ativáveis, menus por módulo, manutenção com editor HTML onde só os administradores entram, e script de linha de comandos).

---

## 13. Shrink em direto: barra "ORACLE", passos e output linha a linha

Chat de 19 de novembro de 2026.

**Pergunta:**
> fiz um analise de shrink, contudo não dá nada, devia ser mais dinamico, por exemplo como no projeto portal, onde temos a barra tesla a carregar e aparece em baixo o ouput dinamico, neste caso podia ser a barra oracle.

**Resposta:** o bloco PL/SQL corria de uma vez e o `DBMS_OUTPUT` só era lido no fim, por isso, durante a execução, a página só mostrava o passo atual (ex. "2 calculo HWM (db file sequential read)").

| O quê | Como |
|---|---|
| Percentagem | O bloco regista o avanço de cada passo em `V$SESSION_LONGOPS` (`SET_SESSION_LONGOPS`, permilagem; em TODOS, uma fatia por tablespace) |
| Output em direto | Cada `p()` também envia a linha por `DBMS_PIPE` (chamada dinâmica: sem o privilégio, o bloco compila e só o output em direto fica desligado) |
| Monitor | A segunda ligação lê a cada 2 s o passo, a percentagem e as linhas do pipe e grava-os na execução (nova coluna `progress`). O output final continua a vir do `DBMS_OUTPUT` |
| Página | Painel ao estilo do "TESLA a carregar…": ORACLE animado, barra com percentagem, passos, tempo decorrido; output com cores e "Acompanhar o fim" |

Privilégio opcional para as linhas em direto: `GRANT EXECUTE ON SYS.DBMS_PIPE TO <utilizador>`.

---

## 14. Execuções com filtros, agente do portal e módulo Sistema

Chat de 19 de novembro de 2026.

**Pergunta:**
> temos as execuções antigas, deviamos poder ter uma opção de ver a execução, ou seja o output depois de ter acabo, ou apagar por exemplo os que falharam, podemos também fazer filtro por sucesso, falhado, erro, aviso, por tablespace ou palavra, devendo estar numa tabela dinamica e ao clicar num registo, abrir uma janela e mostrar onde falhou. Como este processo pode demorar, gostava de saber se fizer refresh ao browser a execução para, ou continua, senão podemos criar um agente, serviço que faça isso e vá dado informação ao portal, para não para isso. Podemos ter um modulo com o nome de sistema, basicamente vai dar informação sobre o servidor onde está o portal a correr, com o CPU, RAM, DISCO, parecido a imagem em questão, podendo aparecer os serviços como o nginx, o dba-portal, o novo agente que vai ser criado, mostrado os serviços, podendo fazer stop, restart ou start. sendo que o refresh deve ser feito de forma dinamica quase realista. pode ser feito pelo agente, por exemlo o agente do portal que fica responsavel por isso. Podemos organizar os cartões do componentes de sistema.

**Resposta:**

- **Refresh do browser:** não para a execução. O que a parava era reiniciar o portal; com o agente, já não.
- **Execuções:** tabela dinâmica (pesquisa no servidor, também no output; filtros por resultado com contagens, tablespace, BD e modo; ordenação; páginas), janela com o output, navegação pelas linhas de erro/aviso, apagar uma, as selecionadas ou as falhadas (`oracle.execucoes.apagar`). Novas colunas `runner`, `n_erros`, `n_avisos`.
- **Agente** (`app/agente.py`, serviço `<nome>-agente`, ou programa `agente` no supervisord): fila de execuções (PENDENTE), sinal de vida, métricas a cada 2 s, ações sobre serviços (`sudo -n systemctl`, com `/etc/sudoers.d/<nome>-agente` limitado aos serviços escolhidos no `instalar.sh`). Testado: o portal foi reiniciado a meio de uma execução e ela terminou no agente.
- **Módulo Sistema:** cartões ao estilo da imagem (recursos com barras e gráfico, servidor, agente, um por serviço com Start/Restart/Stop, discos, últimas ações), atualizados a cada 2 s, arrastáveis e minimizáveis (disposição guardada no browser). Definições: serviços a mostrar.

## 15. HWM mais rápido, erro 500 nas Execuções, módulo SMTP e sininho

Chat de 19 de novembro de 2026.

**Pergunta:**
> a execução está a demorar muito, podemos HWM, podemos aplicar as melhorias feitas noutro projeto, neste repositorio, que faz o mesmo, contudo é feito atraves de script e não de portal, [...] oracledb, query, shrink tablespace. eu sai do menu execuções e depois quando volto dá a pagina, Internal Server Error [...] Criar também o modulo de smtp, neste caso será para usar o interno, será com tls, podes ver o projeto do rman no repositorio, onde definimos tudo, se é com TLS, se validamos, com autenticação ou não, neste caso será para avisar por exemplo quando uma execução acabar. [...] no geral o botão teste, com uma barra enviar, e o output do envio a acabar com sucesso. no smtp, ter uma aba geral, notificações, logs e também será responsavel o agente do portal [...] outra aba com regras [...] também ter o simbolo de notificação, que fica no portal, quando houver notificação fica com o numero de notificações ao clicar no icon, abre e mostra as notificações [...]

**Resposta:**

- **HWM:** com ligação Normal o bloco usava `DBA_EXTENTS` (lento). Agora usa, por esta ordem, `X$KTFBUE` (SYSDBA), a vista `SYS.X_$KTFBUE` (como no script) ou uma estimativa por `DBA_FREE_SPACE`, com recurso a `DBA_EXTENTS` só se o resize der ORA-03297. O *Testar ligação* mostra o método e o SQL do grant.
- **Internal Server Error:** acontecia em Execuções com uma execução em curso (versão anterior à tabela dinâmica). Corrigido; os erros 500 passam a ter página própria e referência no log.
- **Módulo SMTP** (ativar em Configuração → Módulos): abas Geral (Nenhuma/STARTTLS/SSL, validar certificado, autenticação opcional, teste com barra e diálogo SMTP), Regras (email), Notificações (sininho) e Logs (reenviar). Eventos: execução Oracle, serviço, disco acima do limiar, ligação SMTP. O agente envia a fila e valida a ligação.
- **Sininho** no topo, com o número de notificações por ler e a lista ao clicar.

## 16. Filtros das Execuções, painel do Sistema e Home com cartões editáveis

Chat de 19 de novembro de 2026.

**Pergunta:**
> como podemos ver pelas imagens, a parte de filtragem pode ser melhorada no que toca a layout e no sistemas, está um pouco confuso, não se se é o layout, tem que ser melhorado, como na imagem gerada. No home também tem que ser refresh de e em x segundos. Também podemos organizar os cartões, tendo um botão de editar com um icon, podemos adicionar ou remover como na imagem

**Resposta:**

- **Causa do aspeto "sem formatação":** o browser usava o `style.css` antigo (o Nginx guarda `/static/` em cache 1 h). O CSS e o JS passam a ter `?v=<versão>`, que muda em cada atualização.
- **Execuções:** filtros num só bloco (pesquisa com ícone, listas com rótulo, Limpar filtros) e os resultados num seletor com cor e contagem, com as ações de apagar à direita.
- **Sistema:** cartões ao estilo pedido (mosaicos com barra, estado Saudável/Atenção, serviços numa lista com ▶ ⟳ ■), intervalo de atualização escolhido (pausa a 30 s).
- **Home:** painel de cartões dos módulos (Oracle, Sistema, SMTP, Notificações, Portal), atualização automática (manual, 10 s, 30 s, 1 min, 5 min) e botão **Editar** (lápis) para esconder, adicionar e arrastar cartões; disposição guardada por utilizador. O mesmo editor no Sistema.

## 17. Instalar e atualizar em Docker numa pasta

Chat de 19 de novembro de 2026.

**Perguntas:**
> como posso fazer o deploy por docker, como consigo fazer o download da ultima versão

> mas queria fazer para uma pasta

> sim podes por

**Resposta:** novo script `portal-docker.sh`. Descarrega só a pasta `docker/portal-oracle` (sparse checkout, `--depth 1`) para uma pasta temporária e copia-a para a pasta de destino, sem tocar em `data/` nem no `.env`. Na 1.ª vez (`-d PASTA -r URL`) cria o `.env`, arranca o contentor e pede a password do `admin`; depois basta `-d PASTA` (a origem fica em `.origem` e a versão em `.versao`). O `instalar.sh` remove-o nas instalações sem Docker.

## 18. Portas HTTP e SSH no Docker

Chat de 19 de novembro de 2026.

**Pergunta:**
> este script não me permite alterar a porta de http e ssh no docker-compose, eu altero mas depois quando corro o portal-docker.sh, altera sempre para 2222 e 8080

**Resposta:** o `docker-compose.yml` vem do repositório e é substituído em cada atualização. As portas passaram para o `.env` (`PORTAL_HTTP_PORT`, `PORTAL_SSH_PORT`), que o script nunca altera; também se mudam com `portal-docker.sh -H <http> -S <ssh>`. Na 1.ª atualização, as portas alteradas à mão num `docker-compose.yml` antigo passam sozinhas para o `.env`. Outras alterações locais vão para um `docker-compose.override.yml`, que o script também preserva.

## 19. Erro das portas no Docker Compose e README

Chat de 19 de novembro de 2026.

**Perguntas:**
> como posso colocar as chaves no caso do docker, por exemplo as chaves publicas e privada

> ERROR: The Compose file './docker-compose.yml' is invalid because: services.portal.ports contains an invalid type, it should be a number, or an object

> alterar o readme.me para ter estas alterações. retirar qualquer referencia a [...]

**Resposta:**

- **Erro do Compose:** uma porta no `.env` não era só um número (texto do exemplo, aspas, espaços, comentário ou CRLF). O `portal-docker.sh` passa a limpar e validar `PORTAL_HTTP_PORT`/`PORTAL_SSH_PORT` e corre `config -q` antes de arrancar.
- **Chaves:** públicas em `data/ssh/users/<utilizador>.pub` (ou `data/ssh/authorized_keys` para o `portal`); privada de preferência por *agent forwarding*, ou em `data/home/<utilizador>/.ssh/` com `700`/`600`.
- **README:** obter o script na 1.ª vez, portas no `.env`, validações, chaves no Docker e os dois erros na tabela de problemas.

## 20. 403 Forbidden no Docker

**Pergunta:**
> está no ar , mas dá 403 Forbidden

**Resposta:** com uma `umask` restrita no servidor (027/077), o `git clone` do `portal-docker.sh` criava o código só legível pelo root; dentro do contentor, o Nginx (www-data) e o Gunicorn (portal) não o liam. O script passa a usar `umask 022` e a corrigir as permissões do código em cada execução (sem mexer em `data/` nem no `.env`).

## 21. "No container found for portal_1"

**Pergunta:**
> docker-compose exec -u portal portal python manage.py set-admin-password — ERROR: No container found for portal_1

**Resposta:** o contentor não estava a correr (parou no arranque, ou não foi criado porque já existia outro contentor `oracle-portal`). O nome passou a ser configurável (`PORTAL_CONTAINER` no `.env`), e o `portal-docker.sh` deteta um contentor com o mesmo nome de outra pasta e espera que o contentor fique a correr, mostrando o log se não ficar.

## 22. Firewalld no Sistema, língua, agendamento e edição de módulos

Chat de 20 de novembro de 2026.

**Pergunta:**
> permitir por exemplo no caso do firewalld, iniciar , parar e restart, tendo também ao pé do icon notificação, a opção de mudar de lingua, neste caso deve ter portuges, ingles pode ser paracido ao projeto portal no repositorio workspace, onde temos com icon. Nas configuração, podemos ter ouma aba com agendamento, onde temos se está ativo, temos lá os modulos que tem backup, outros modulos que possam aparecer, para isso na parte dos modulos podemos ter editar e lá podemos alterar o nome, ver quem tem acesso (um ou mais perfis), o agendamento, ou seja ativo, notificação. Na aparencia temos sub abas, uma com geral, outra com linguagem, onde temos as linguas, podendo ver a tradução , podendo alterar se quisermos, podemos também export em xml e alterar lá e voltar a importar o xml, fazendo primeiro uma validação.

**Resposta:**

- **Firewalld:** `instalar.sh --servicos <nome> +firewalld` atualiza o sudoers do agente (validado com `visudo`); Sistema → Definições sugere os serviços instalados e mostra se cada um está autorizado; no painel, 🔒 em vez dos botões quando não está.
- **Língua:** bandeiras (português, inglês) ao lado do sininho, por utilizador e na página de entrada; tradução no browser a partir de `app/i18n/en.xml` (cerca de 1000 textos).
- **Aparência:** sub-abas Geral e Linguagem (línguas, língua por omissão, acrescentar línguas, ver/alterar traduções, exportar XML, importar com validação e revisão das diferenças antes de aplicar).
- **Agendamento:** nova aba, executado pelo agente: backup do portal, limpeza do histórico, verificação de tablespaces (Oracle) e validação SMTP; frequência, notificação (evento "Tarefa agendada terminada"), parâmetros, executar agora e histórico.
- **Módulos → Editar:** nome, perfis com acesso, agendamentos e regras de notificação do módulo.

## 23. Autenticação LDAP/AD, Oracle → Bases de dados, Firewall e agente cliente

Chat de 20 de novembro de 2026. Pedido grande, feito por fases (cada uma com o seu commit).

**Pergunta (resumo das partes):**
> depois quero outro modulo, autenticação, onde podemos ter AD ou OPENLDAP, onde podemos configurar o acesso dos utilizadores, [...] o administrador, é sempre local [...] na configuração, podemos ter uma aba a dizer autenticação, onde aparece local com o nº de utilizadores com isso, LDAP a mesma coisa, sendo que ao clicar no LDAP, abre uma janela onde temos que configurar o metodo com todos os parametros e também podemos ter a opção de testar [...] pode ser necessário colocar o certificado do servidor LDAP ou podemos ignorar a validação.

> Também no aba oracle, quero outra subaba a dizer base de dados [...] versão, [...] SID, Servicename, se tem DataGuard ativo, qual o estado dela online/mount/close [...] ao clicar na base de dados [...] o espaço livre no ASM [...] os jobs, o recycle bin [...] Os backup por expdb e também os backup de rman [...] criar um utilizador dboperator [...] quais os grants necessários [...] os schemas [...] os criados pelo portal ficam com uma cor diferente [...]

> [...] agente cliente, ou seja poder instalar o agente como um serviço no cliente, do genero zabbix [...] token [...] SSH [...] know_hosts [...] .env com toda a informação sensivel encriptada [...] uma tag ou regra que colocamos um nome, ele gera um id [...] o agente vai buscar a ultima linha ou log [...] nada de referencias ao [...]

> [...] nos serviços do portal tenha o serviço firewall, ou pode ser um modulo, onde vamos poder criar as regras e ver regras e ipsets [...] logs [...] geral com o estado geral da firewalld ou ufw [...] definições [...]

**Resposta — fase 1, módulo Autenticação:** tipo de autenticação por utilizador (Local ou LDAP; o administrador é sempre local), Configuração → Autenticação com os cartões Local e LDAP (número de utilizadores) e a janela de configuração (driver OpenLDAP ou Active Directory, STARTTLS/LDAPS, certificado da CA ou sem validação, conta de serviço, filtro, grupo obrigatório, criação no primeiro login) com **Testar ligação** passo a passo; registo de acessos.

**Resposta — fase 2, Oracle → Bases de dados:** tabela com estado (verde aberta, laranja MOUNT/a mudar, vermelho fechada/sem ligação, com o texto ao passar o rato), versão, SID, service name, Data Guard e log mode; janela por BD com Geral, ASM, Data Guard, Jobs, Recyclebin (por schema, com detalhe), Schemas (criados pelo portal a roxo, com filtro), Backups RMAN e Data Pump. Utilizador dedicado `DBOPERATOR`: privilégios com o motivo, SQL para PDB e CDB$ROOT e botão **Criar** pela ligação guardada (e passar a usá-lo).

**Resposta — fase 3, módulo Firewall:** firewalld ou ufw (deteção automática), abas Geral (estado, zonas ativas, recarregar, histórico de alterações), Regras (serviços, portas, origens, regras ricas por zona; regras numeradas no ufw), IPsets (criar, apagar, entradas), Logs (serviço e pacotes recusados) e Definições (versão, LogDenied, modo pânico). Permissões com `instalar.sh --firewall <nome> on`.

**Resposta — fase 4, agente cliente (módulo Clientes):** clientes em Configuração → Clientes (nome, IP/DNS, VM, Debian ou Red Hat, utilizador SSH) com token, comandos de instalação por distribuição e **Testar** (DNS, porta SSH, SSH com a chave do portal e known_hosts próprio, último contacto). Agente em `/opt/agente-portal/` (Python 3 sem dependências) com `.env` cifrado, serviço systemd, socket local e fila; `setup.sh` verifica o utilizador SSH (`authorized_keys`, permissões) e acrescenta a chave do portal. Regras de notificação com id gerado e log opcional (última linha); `agente-portal notificar <ID> ...` para os scripts (rman, shrink, montagens). O intervalo de sincronização vê-se no portal e muda-se só no cliente. Traduções em inglês dos textos novos.

## 24. IPsets em tabela, largura da página e agente no --lista

**Pergunta:**
> melhorar o aspecto o ipsets, pode ser uma tabela e depois ao clicar vai para a ipsets concreta. Agora nem aparece o dba-portal-agente. Podemos também melhorar o aspecto da janela centra, pode ser dinamico [...]

**Resposta:** IPsets em tabela (tipo, entradas, onde são usados) com página por ipset; botão de largura da página (automática, toda a largura, normal); no `instalar.sh --lista` o agente aparece na coluna AGENTE da instância.

## 25. SMTP e Autenticação dentro de Configuração

**Pergunta:**
> o smtp tem que ficar quando ativo dentro do configuração, e não no menu principal. e aautenticação também dentro de configuração

**Resposta:** SMTP e Autenticação saem do menu principal e passam a abas de Configuração, com as sub-abas de cada um (SMTP: Geral, Regras, Notificações, Logs; Autenticação: Utilizadores e métodos, LDAP, Acessos).

## 26. Firewall mais rápida, alarmes nos clientes e preparação para o Zabbix

**Pergunta:**
> o modulo de firewall está um pouco lento a carregar as rules, ipsets, melhorar mais. nos clientes podemos criar alarmisticas, por exemplo se tiver com o disco A ou B a 90% avisar por notificação e/ou por email, isso podemos definir na criação da regra de alarmistica. No futuro pode integrar com a plataforma zabbix., podemos deixar tudo mais ou menos preparado.

**Resposta:** Firewall: `firewall-cmd` em paralelo, todas as zonas numa chamada, um `--info-ipset` por ipset (já traz as entradas), cache de 15 s limpa a cada alteração e botão Atualizar; várias entradas de ipset de uma vez. Clientes → Alarmes: disco (pontos de montagem com `*`), CPU, memória, carga e sem contacto, com limiar, ciclos, severidade e canais próprios (portal e/ou email). Zabbix: API só de leitura com token (descoberta LLD, métricas com chaves Zabbix, alarmes como triggers), host Zabbix por cliente, endereço/token da API guardados e `agente-portal valor <chave>`.

## 27. Cache das bases de dados e tarefas em segundo plano

**Pergunta:**
> no dba portal, quando seleciono uma base de dados aparece sempre a fazer ligação a base de dados, pode ser uma barra a dizer oracle a carregar, é um processo demorado, podemos fazer cache para o portal [...] pode ficar uma barra em baixo [...] podemos sair e isso continua, até podemos ter mais de que uma tarefa a realizar. depois de feito atualiza a cache ou se tivermos na janela da base de dados faz um auto refresh dos dados..

**Resposta:** Cache no portal (`cache_dados`) para o estado das BDs, a janela de cada BD, Tablespaces e a lista do Shrink: mostra logo a cache e atualiza em segundo plano; "Oracle a carregar…" quando não há dados; barra em baixo com as tarefas em curso (várias, continua noutras páginas); a vista aberta atualiza-se sozinha quando a tarefa acaba; ↻ Atualizar força a leitura.

## 28. Shrink em segundo plano, agendado e cancelamento com ORA-00031

**Pergunta:**
> cancelar o shrink de um tablespace, Não foi possível cancelar: DPY-4011 [...] ORA-00031: session marked for kill [...] podemos colocar a fazer e depois podemos acompanhar na aba execuções [...] na home um cartão com tarefas a fazer ou agendadas, também podemos agendar o shrink por exemplo para ser feito de noite, quando houver menos carga.

**Resposta:** ORA-00031 passa a ser tratado como cancelamento aceite (sessão marcada para terminar). Shrink com "Quando": agora em segundo plano (volta a Execuções com a execução destacada) ou agendado (data/hora, atalhos para a noite; estado AGENDADO corrido pelo agente; filtro Agendadas; cancelável). Cartão Tarefas na Home: em curso, na fila, agendadas e próximas tarefas do Agendamento.

## 29. Limpar notificações e perfil de administrador

**Pergunta:**
> não consigo limpar as notificações, como podemos ver na imagem, no perfil deviamos ter a opção administrador, ou seja esse perfil com a opção administradores conseguem ter acesso total.

**Resposta:** Sininho com "Limpar todas" e ✕ em cada notificação (o "Marcar como lidas" só tirava o destaque). Perfil com a opção "Administrador — acesso total" (todas as permissões, módulos e bases de dados, Armazenamento); só um administrador a pode dar ou retirar.

## 30. Campos do utilizador e correspondência de atributos LDAP/AD

**Pergunta:**
> quero que no utilizador tenha os seguintes campos e com o match para no caso da AD, Atributo utilizador * Atributo nome próprio Atributo último nome Atributo e-mail

**Resposta:** Utilizador com Nome próprio, Último nome e E-mail; na configuração LDAP, "Correspondência de atributos": Atributo utilizador (obrigatório; AD sAMAccountName), nome próprio (givenName), último nome (sn) e e-mail (mail), mais um filtro de objetos opcional. Preenchidos no login, na criação automática e com o botão "Preencher a partir do LDAP / AD".

## 31. Erro TLS (SMTP)

**Pergunta:**
> ERRO: ValueError: server_hostname cannot be an empty string or start with a leading dot.

**Resposta:** O TLS (STARTTLS/LDAPS) passa a receber o nome do servidor (SNI) de cada host; os servidores aceitam `ldaps://host:porta`, `[IPv6]:porta` e separação por vírgulas, ponto e vírgula ou espaços; nomes inválidos dão uma mensagem clara.

**Pergunta:**
> isto era no smtp

**Resposta:** No SMTP a ligação era criada sem o nome do servidor (smtplib usa-o no STARTTLS/SSL): passa a ser indicado antes de ligar; o campo Servidor aceita `smtp://host:porta` (fica só o nome). A alteração no LDAP mantém-se (também indica o nome ao TLS).

## 32. Módulos ativos/inativos, agente Oracle, Sistema → Agentes e Análise, Configuração → Setup

**Pergunta:**
> na configuração e modulo, quero que tenha uma aba com os ativos e outra com inativos, podemos também a parte do ativar ou desativar, ser como no projeto workspace portal. O processo de shrink demora muito, cerca de 20 minutos em alguns casos, podemos melhorar o agente-portal, ou criar um agente-oracle que fica responsavel pelos serviços oracle, podemos também criar uma aba em configuração, Agentes, onde podemos ver os agentes cada um por aba, onde podemos alterar alguns parametros como aumentar os recursos deles, podemos também os processos associados a cada agente, os recuros que estão a usar, e ver o grafico, de 1 hora, 5 horas, 24 horas, 1 semana, 1 mês, melhor a aba Agentes , pode ficar em sistema numa aba Agentes, depois podemos ter uma Aba com analise, onde temos os recursos, processos que estão a ser usados pelo portal, agentes. Podemos no configuração, ter uma aba setup, como no projeto portal. Na aba analise e Agentes podemos ter associados graficos de performance, recursos usados, podendo escolher uma data ou 24 horas atras, 1 semana.

**Resposta:** Configuração → Módulos com abas Ativos/Inativos, vista Cartões (2/3/4 colunas) ou Lista e interruptor que muda sem recarregar. Novo serviço `<nome>-agente-oracle` só para as execuções Oracle (concorrência configurável) e campo **Paralelismo do MOVE/REBUILD** no Shrink (`PARALLEL n`, grau original reposto no fim) — o tempo do shrink está na BD, não no agente. Sistema → **Agentes** (uma aba por agente: estado, parâmetros, recursos do serviço com o comando `--agente-recursos`, processos, gráficos 1 h/5 h/24 h/1 semana/1 mês ou a partir de uma data) e → **Análise** (CPU e memória por componente e do servidor, processos). Métricas recolhidas pelo agente do portal (`psutil`, 35 dias). Configuração → **Setup**: identidade, armazenamento, ficheiros/chaves com dono, modo e comando de correção, serviços, sudoers, runtime, configuração do instalador e comandos úteis.

**Pergunta:**
> `--lista` mostra AG.ORACLE "-" e `--agente-recursos dba-portal agente-oracle ...` dá "o servico dba-portal-agente-oracle nao existe".

**Resposta:** O `--atualizar` substitui o `instalar.sh` no disco, mas o bash continuava a correr a versão antiga (em memória), que ainda não criava o agente Oracle. Corrigir já: `sudo /opt/dba-portal/instalar.sh --reaplicar dba-portal`. Daqui em diante, se o `--atualizar` trouxer um `instalar.sh` diferente, o script continua automaticamente com a versão nova (`--reaplicar`).

## 33. Atualização automática nos Agentes

**Pergunta:**
> quero que nos agentes os dados e informação tenha um refresh, que podemos indicar ou alterar como no home

**Resposta:** Sistema → Agentes e → Análise têm, como a Home, o seletor "Atualizar: manual / 5 s / 10 s / 30 s / 1 min / 5 min" (por omissão 10 s, guardado no browser), a hora da última atualização e o botão ↻. Atualiza estado, recursos, execuções em curso, processos e gráficos (períodos relativos); o formulário de parâmetros não é tocado.

## 34. Pedidos às bases de dados pelo agente cliente

**Pergunta:**
> se calhar a melhor opção será instalar o agente cliente no cliente e ser esse agente a fazer todos os pedidos, ou seja por exemplo se eu for a uma base de dados e se esse servidor tem o agente cliente instalado e a correr, todos os pedidos podem ser feito ao agente, sendo que neste caso o portal fica aguardar pela reposta, tira mais carga ao portal, por exemplo no shrink, também pode ser igual ele manda para o agente-cliente e fica aguardar, sendo que o ouput pode continuar na mesma. podes preparar tudo e depois podemos instalar o agenten num servidor e fazer o primeiro teste, se os dados estiverem a ser feitos pelo agente cliente, deve indicar no servidor ou base de dados essa informação, se não é o portal que está a tratar do processo.

**Resposta:** Agente cliente 1.2.0 com serviço Oracle opcional (`setup.sh --oracle`: venv com python-oracledb, HTTPS na porta 8795, certificado próprio confirmado pela impressão digital, pedidos assinados com o token, hora e nonce). Cada base de dados pode ser associada a um agente (Automático ou Obrigatório): o portal envia os pedidos (estado, inspeção, tablespaces, teste, cancelar) e espera a resposta; o shrink corre no agente, com progresso e output em direto, e continua se o portal reiniciar. "Pedidos feitos por" nas Bases de dados e nas Definições, "Executado por" em cada execução, cartão "Serviço Oracle" no cliente. Sem agente disponível (modo Automático), o portal trata do pedido e mostra o motivo. Corrigido também: a coluna `jobs.runner` era curta para `agente_oracle` em PostgreSQL/MariaDB, e o `setup.sh` perdia o `--id` ao ler o `/etc/os-release`.

## 35. Clientes → Ferramentas, comando agente-portal e authorized_keys

**Pergunta:**
> devia ser possivel ter o setup para download, em clientes, ferramentas ou em configuração, ferramentas., agente-portal estado — bash: agente-portal: command not found — e a chave do portal no <utilizador> no autorized_key ficou na mesma linha do ulltimo, não fez quebra de linha.

**Resposta:** Nova aba Clientes → Ferramentas (download do setup.sh, agente-portal.py e chave.pub, com versão e SHA-256, e comandos prontos a copiar). O setup.sh cria o comando `agente-portal` em /usr/local/bin e /usr/bin (o sudo do RHEL não procura em /usr/local/bin) e usa o Python do venv quando existe. Ao acrescentar a chave, garante a quebra de linha e separa chaves coladas na mesma linha (cópia `.antes-setup`). Sem acesso ao portal, usa o agente-portal.py que estiver ao lado do setup.sh.

## 36. Cliente com abas, atualização automática, bases de dados e Zabbix

**Pergunta:**
> quando estamos no cliente devia ter um refresh como no home, também podiamos associar o cliente a uma base de dados, que é o caso de alguns clientes, mostrado para isso no clientes a informação da base de dados. Também podiamos ter no cliente uma aba com processos, logs, informação sobre o sistema, outra aba com atualizações pendentes, se tiver o zabbix ativo nesse cliente para ir buscar os dados.

**Resposta:** Página do cliente com atualização automática (como a Home) e abas Resumo, Processos, Sistema, Logs, Atualizações, Bases de dados e Zabbix. Agente 1.3.0 envia processos (cada sincronização), sistema (1 h), logs de avisos/erros (5 min) e atualizações pendentes com segurança e reinício (6 h, em segundo plano); botão "Pedir dados agora". Bases de dados: estado do módulo Oracle e associar/desassociar no próprio cliente; a lista de clientes mostra as BDs e as atualizações pendentes. Zabbix: com a API configurada, anfitrião, problemas e itens principais.

## 37. Atualizar o agente pelo portal, ficheiros de log por cliente, Ferramentas recolhíveis

**Pergunta:**
> podiamos conseguir fazer o upgrade do agente pelo portal atraves do agente. Nos logs, podemos ter uma opção de scan, em que ele vai buscar todos os logs do /var/log e nos depois podemos escolher qual queremos que sejam colocados, também podemos colocar os logs de forma manual, colocado o path, nome do ficheiro, descrição e uma tag para identificar, no ferramentas as opção estar minizamizada para não ocupar tanto a janela no browser.

**Resposta:** Agente 1.4.0: atualiza-se pelo portal (botão no cliente ou "Atualizar todos" em Ferramentas): descarrega o agente do portal, confirma o SHA-256 indicado pelo portal, guarda a versão anterior, substitui-se e reinicia (adia com shrink a correr). Logs: coluna com as fontes por tag; ficheiros seguidos adicionados à mão (pasta, ficheiro com * e ?, descrição, tag, linhas) ou por scan de /var/log com escolha dos ficheiros; o agente envia as últimas linhas a cada 5 min e só lê dentro de LOGS_PASTAS. Ferramentas com secções recolhíveis (estado guardado no browser) e a lista de versões dos agentes.

## 38. Aba Agente, atualização com output em direto, Agendamento → Eventos

**Pergunta:**
> mas devia dar para selecionar o cliente que queremos, no cliente tb pode ter uma aba com o nome de Agente, qual a versão e se existe uma atualização. Quer pelo cliente ou pela aba ferramenta devia dar o output do que está a fazer. No agendamento em configuração, devemos ter a aba geral com o normal e depois outra aba com eventos, onde podemos ver os eventos. Ao clicar em atualizar devia ser instantaneo e mostrar o output.

**Resposta:** Agente 1.5.0 consulta o portal a cada 5 s (sem portas abertas no servidor): atualizar e pedir dados passam a ser imediatos. Comandos com output guardado e mostrado em direto (descarregar, SHA-256, sintaxe, versão anterior guardada, substituição, reinício, "agente a correr"). Aba Agente no cliente (versões, botão, histórico de comandos com output); Ferramentas com seleção dos clientes e output de cada um. Configuração → Agendamento com abas Geral e Eventos (filtros por tarefa, estado, período e texto; duração e mensagem completa).

## 39. Atualização "pedida" que nunca termina

**Pergunta:**
> ainda está a correr o atualziar, pedida 11-24 10:31

**Resposta:** O pedido da versão anterior do portal era só uma marca, sem prazo: com um agente anterior à 1.4.0 (que não conhece o pedido) ficava "pedida" para sempre. Agora: pedidos sem resposta passam a erro ao fim de 15 min com o motivo; agentes anteriores à 1.4.0 recebem logo a explicação (atualizar uma vez com o setup.sh); botão para cancelar (aba Agente e Ferramentas, com "ver" o output); as marcas antigas sem comando são limpas automaticamente.

## 40. Clientes → Pedidos (todos os pedidos aos agentes, com estado e output)

**Pergunta:**
> nas interaccções com o cliente, diz que fica agendado no proximo contato, contudo não tenho como ver , no clientes, deve haver uma aba com o nome sujetivo onde ficam todos os pedidos, o pedido devia ser feito de forma automatica e logo, podemos depois nessa aba ver o estado do pedido e ao clicar no pedido ver o output.

**Resposta:** Nova aba Clientes → Pedidos: cada interação (pedir dados, scan de /var/log, ficheiro de log novo, atualizar o agente) é um pedido com estado e output, filtros e atualização automática; clicar mostra o output em direto. No cliente, o pedido é enviado logo e o output aparece na página; fecha quando os dados chegam. Agente 1.5.1: o pedido de logs também envia já as linhas de um ficheiro acabado de adicionar. Testado: atualizar 10 s, processos 4 s, atualizações 9 s, scan 4 s, ficheiro novo 4 s.

## 41. Fechar o output, editar/apagar logs, pastas, visualizador de logs, filtros nas atualizações

**Pergunta:**
> já corre, mas quando vejo depois o output de ter feito, não consigo fechar o output, devia ter uma cruz ou algum para voltar a fechar o output. Nos logs devia dar para editar os logs ou mesmo apagar. Sendo que podemos também colocar uma pasta com ficheiros de log e depois abrir um ficheiro, nesse sentido ao abrir, quero que tenha uma interface boa, tipo um editor onde vemos as linhas, e o texto todo formatado, podendo detetar o tipo de log. Podemos também fazer o download. A aba atualizar diz que vai fazer daqui a 6 horas novamente pelo agente, onde isso é configurado e podemos ter filtro por tipo de atualização, Repositório e fazer no maximo 20 por pagina

**Resposta:** ✕ nos painéis de output. Logs: editar e apagar; seguir pastas (o agente lista os ficheiros). Visualizador tipo editor: números de linha, tipo de log detetado (Oracle alert, listener, journald, syslog, Apache/Nginx, auditd, dnf, JSON…), realce, níveis com filtros, pesquisa com navegação, ir para a linha, quebra de linha e download (até 10 MB). Atualizações: filtros por tipo (segurança/correção/melhoria, do dnf updateinfo) e repositório, 20 por página. Os intervalos (as 6 h) configuram-se em Gerir clientes → Recolha de dados. Agente 1.6.0 (ler ficheiros, pastas, intervalos, tipo de atualização).

## 42. Shrink: "Portal (sem ligação a <servidor>:8795 ([Errno 113] No route to host))"

**Pergunta:**
> no shrink está a dar este aviso, Portal sem ligação a <servidor>:8795 ([Errno 113] No route to host) · agente Oracle

**Resposta:** A base de dados está associada ao agente (modo Automático) mas a firewall do servidor da BD rejeita a porta 8795; o shrink foi feito pelo portal (como antes). Abrir a porta só para o IP do portal (firewall-cmd rich-rule ou setup.sh --oracle --abrir-firewall --origens) ou desligar o agente nessa BD. A mensagem passa a indicar a causa provável (113 firewall, 111 serviço parado, timeout rede).

**Pergunta:**
> bash setup-agente.sh --oracle --origens <IP do portal> e isto bash setup-agente.sh --abrir-firewall e nada

**Resposta:** O --abrir-firewall só atuava no mesmo comando que o --oracle. Agora também funciona sozinho (usa a porta e as origens já guardadas no agente), abre a regra em todas as zonas ativas do firewalld (não só na predefinida) e confirma-a, mostrando a regra.

**Pergunta:**
> está a mandar para a zone=public, mas é outra zona — mas eu quero um ipset com vários ips

**Resposta:** setup.sh --abrir-firewall passa a criar (ou usar, com --ipset NOME) o ipset "agente-portal" (hash:net) com as --origens (vários IPs ou redes) e abre a porta 8795 só para o ipset em todas as zonas ativas. O agente 1.6.1 aceita redes CIDR em RPC_ORIGENS. Comandos manuais na resposta.

## 43. Firewall no cliente (firewalld ou ufw) e comandos em Clientes → Ferramentas

**Pergunta:**
> podemos colocar isso no clientes, ferramentas e criar uma nova area de configurar o firewalld no cliente ou ufw caso seja esse o serviço, de forma organizada.

**Resposta:** Nova secção **Firewall (serviço Oracle do agente)** em Clientes → Ferramentas com os comandos do ipset (criar, juntar origens, regra rica em cada zona ativa, ver, retirar) e do ufw. Nova aba **Firewall** em cada cliente (agente 1.7.0): firewalld — zonas ativas e de omissão com serviços, portas, origens e regras ricas (acrescentar/retirar, construtor de regra rica), ipsets e entradas (criar, apagar); ufw — regras numeradas (acrescentar/apagar). Botão "Serviço Oracle do agente" cria o ipset, junta as origens e abre a porta 8795 em todas as zonas ativas. Cada alteração é um pedido com output em direto e o estado é relido no fim. Alterar exige a permissão `clientes.firewall` e `FIREWALL_GERIR=1` no agente (`agente-portal configurar --gerir-firewall` ou `setup.sh --gerir-firewall`). Testado com firewalld (2 zonas ativas, ipsets, regras) e ufw: 3–5 s por alteração.

## 44. Caixa de confirmação moderna

**Pergunta:**
> (imagem da janela "<servidor> says — Atualizar o agente? Ele descarrega a versão do portal e reinicia.") melhorar o aspeto da caixa que está na imagem, pode ser com html5 e css, tornar mais moderna

**Resposta:** Nova caixa de confirmação/aviso (HTML5 `<dialog>` + CSS, `app/static/dialogo.js`) para todo o portal: título com a pergunta e texto por baixo, ícone, fundo desfocado, animação, temas claro/escuro/Oracle, botões Voltar/Confirmar (vermelho e foco em Voltar nas ações destrutivas), Esc/clicar fora cancela. Substitui todos os confirm()/alert() existentes sem os alterar (ao confirmar, repete a submissão ou o clique). Deixa de aparecer o endereço do servidor na caixa.

## 45. Caixa de processos no canto inferior direito

**Pergunta:**
> (imagem da barra "✓ Oracle <servidor> · lista de tablespaces — atualizado · 0,2 s") quero que os pedidos como na imagem fiquei no canto direito em baixo, sendo que deve ser apenas uma caixa com todos, deve indicar o numero de pedidos ou processos em execução, ao clicar na caixa ele extende para o lado para vermos o que está a correr.

**Resposta:** A barra ao centro passa a ser uma única caixa no canto inferior direito com o número em execução. Ao clicar estende-se com a lista agrupada: atualização de dados, execuções Oracle (shrink em curso/na fila, passo e %) e pedidos aos agentes, com tempo, quem pediu e barra de progresso; cada item abre a execução ou o pedido. Mostra ✓/✕ ao acabar, lembra se estava aberta, respeita o acesso aos módulos, `Esc` recolhe.

## 46. Executar o shrink a partir da análise e espaço libertado

**Pergunta:**
> depois de executar o shrink de um tablespace em modo analise, devia no output ou na aba execução, ter a possbilidade de fazer o shrink em modo executar, para não ter que de fazer tudo de novo, e na executção deve indicar o espaço que ficou livre.

**Resposta:** Na página de uma análise terminada aparece o cartão **Ganho estimado** com **▶ Executar agora** (mesmos parâmetros, com confirmação), **Agendar…** e **Ajustar parâmetros** (formulário já preenchido em EXECUTAR); na janela do output em Execuções, **▶ Executar com estes parâmetros…**. Na execução, o cartão **Espaço libertado** (antes → depois, %) com ligação à análise; a análise lista as execuções feitas a partir dela. Nova coluna **Ganho** em Execuções e o ganho na notificação de fim. Os valores vêm do RESUMO GLOBAL do output (execuções antigas são preenchidas automaticamente).

## 47. instalar.sh: avisos "getcwd" e certificado wildcard

**Pergunta:**
> (output do `instalar.sh --atualizar` com várias linhas `job-working-directory: error retrieving current directory: getcwd: cannot access parent directories: No such file or directory` e `AVISO o nome '<servidor>.<dominio>' nao aparece nos nomes do certificado.` com um certificado `*.<dominio>`)

**Resposta:** Os avisos getcwd vinham de o terminal estar numa pasta da instalação que o --atualizar apaga e recria (só aviso, a atualização continua). O script passa para `/` se a pasta atual não existir e antes de copiar o código. O aviso do certificado era falso: a verificação não percebia nomes wildcard; agora `*.dominio` cobre `nome.dominio` (um nível, como nos browsers).

## 48. Oracle → Recyclebin (espaço por schema e purge)

**Pergunta:**
> nas base de dados, quero ter uma nova aba com recyclebin , onde ele verifica todos os recyclebin dos schemas, o espaço por schema e o total, podendo executar para limpar uma recyclebin , duas ou mais recyclebin. parecido ao shrink

**Resposta:** Nova aba Oracle → **Recyclebin**: totais (espaço, objetos, schemas, mais antigo), tabela por schema (objetos, tabelas, espaço com barra, tablespaces, datas, lista de objetos) e total. Seleção de um, vários ou todos os schemas, modo ANÁLISE/EXECUTAR, agora ou agendado. Corre como o shrink (bloco PL/SQL `recyclebin_block.sql`, output em direto, histórico em Execuções, notificação), com ganho estimado/espaço libertado por schema e "🗑 Limpar agora" a partir da análise. PURGE TABLESPACE … USER por tablespace e, o que ficar, PURGE TABLE/INDEX. Permissões `oracle.recyclebin` e `oracle.recyclebin.limpar`.

## 49. Botão para voltar às Execuções

**Pergunta:**
> na janela de uma execução não tem o botão de voltar a pagina de execuções principal.

**Resposta:** Botão **← Execuções** ao lado do título de cada execução (volta à lista) e, nas limpezas da recyclebin, também **♻ Recyclebin** (volta à aba com a mesma base de dados).

## 50. Gráficos de fatias nos tablespaces

**Pergunta:**
> nos tablespace mostrar os garficos de tablespace que ocupam mais, por exempo grafico de fatias

**Resposta:** Oracle → Tablespaces passa a ter dois gráficos de fatias por cima da tabela: espaço usado por tablespace e espaço livre (candidatos a shrink). Top 8 + "Outros", legenda com valor e %, realce ao passar o rato (% no centro) e, no do livre, clique abre o Shrink com o tablespace. SVG próprio, sem bibliotecas.

## 51. Retomar execuções interrompidas e repetir pedidos que falharam

**Pergunta:**
> os pedidos que são interrupitos ou falham podemos a partir desse retormar o mesmo.

**Resposta:** Oracle → Execuções: **↻ Retomar** numa execução interrompida, cancelada ou com erro (página e janela do output) cria outra com os mesmos parâmetros e modo; no shrink EXECUTAR continua o que falta. Ligações "Retoma da execução #N" / "Retomada em #M". Clientes → Pedidos: **↻ Repetir** nos pedidos que falharam (tabela e output), com o output do novo pedido logo a seguir. Mesmas permissões que o pedido original.

## 52. python-oracledb em clientes sem internet

**Pergunta:**
> WARNING: Retrying (Retry(total=4, ...)) after connection broken by 'NewConnectionError(... [Errno 101] Network is unreachable')': /simple/oracledb/

**Resposta:** O setup.sh --oracle passa a instalar o python-oracledb com wheels guardados no portal (escolhe os do Python/arquitetura do cliente, pip --no-index); só depois tenta a internet (1 tentativa) e, sem rede, explica o que fazer. Nova secção Clientes → Ferramentas → **Serviço Oracle sem internet**: obter os wheels no portal (pip download para Python 3.8–3.13, x86_64/aarch64), carregar à mão, listar e apagar. O instalar.sh tenta obtê-los na primeira instalação.

## 53. Firewall: restart do serviço, nome do ipset e regra com family

**Pergunta:**
> falta fazer uma coisa, depois de aplicar a regra na firewall, deve fazer restart ao serviço no cliente, as regras de ipset o ficheiro deve ter a sintaxe, ipset-agente-portal.xml e a rich rule deve ser rule family="ipv4" source ipset="ipset-agente-portal" port port="8975" protocol="tcp" accept

**Resposta:** Agente 1.7.1 e setup.sh: depois das alterações, `firewall-cmd --reload` + `systemctl restart firewalld` (espera que volte a "running"; no ufw `ufw reload`). O ipset por omissão passa a `ipset-agente-portal` (ficheiro `/etc/firewalld/ipsets/ipset-agente-portal.xml`) e a regra rica a `rule family="ipv4" source ipset="ipset-agente-portal" port port="<porta RPC>" protocol="tcp" accept` (aba Firewall, setup.sh --abrir-firewall, comandos em Ferramentas e construtor de regras).

## 54. Percentagem diferente na caixa de processos

**Pergunta:**
> as duas barras de progressão não estão iguais a de cima vai em 5% e a outra das notificações vai em 50%, alguma coisa não está correto

**Resposta:** A caixa de processos mostrava o progresso guardado em permilagem (0–1000) como se fosse percentagem: 50 ‰ aparecia como 50 %. Agora converte (5 %), igual à página da execução. Na mesma imagem, "HTTP 401 hora do pedido invalida" vem dos relógios do portal e do cliente diferirem mais de 5 min: o agente 1.7.2 indica a diferença em segundos e como ativar o NTP.

## 55. Errno 113 no teste do cliente com a regra certa

**Pergunta:**
> a regra está bem no firewalld, [Errno 113] No route to host (firewall do cliente ou do caminho?) no teste

**Resposta:** O teste do cliente testava só a porta SSH (22), não a do serviço Oracle (8795): o 113 era o SSH bloqueado, que não é preciso para o agente. O teste passa a ter: **IP do portal** (o IP de origem que o portal usa para esse cliente — é esse que tem de estar no ipset), **Serviço Oracle do agente (8795/tcp)** com ligação TLS e pedido assinado, verificação de que esse IP está no ipset (com o estado da aba Firewall) e nas `--origens` do agente, causa provável por erro (113 firewall do cliente, 111 serviço parado, timeout caminho) e o `tcpdump` para saber se os pacotes chegam ao cliente. A porta SSH passa a aviso quando o agente está online. O erro 113 nas bases de dados também indica o IP de origem do portal. Agente 1.7.3 envia as origens configuradas.

## 56. IP do portal nos ipsets de SSH e TNS do cliente

**Pergunta:**
> temos que garantir que o cliente se tiver firewalld ou ufw, por exemplo tem que ser colocado o ip do portal <IP do portal> em dois ipset, ipset-ssh.xml,ipset-tns.xml um é do ssh e outro do tns, dai estar a dar problemas

**Resposta:** Aba Firewall do cliente → **Acessos do portal**: para SSH, TNS (portas das BDs do servidor) e serviço Oracle do agente mostra por onde a firewall deixa passar (ipsets das regras ricas/zonas, endereços, aberto a todos, regras ufw) e se o IP de origem do portal lá está; um botão põe o IP nos ipsets em falta (ex. ipset-ssh, ipset-tns) com reload + restart do firewalld (no ufw cria as regras). O `setup.sh --abrir-firewall` também junta as `--origens` aos ipsets que já dão acesso a SSH/TNS (`--portas-tns`, `--ipsets-extra`).

## 57. Firewall do cliente em sub-abas e resumo como painel

**Pergunta:**
> no cliente, firewall, cada uma dos cartões , deve ir para uma sub aba, o estado da firewall pode ser geral, depois a possibilidade de editar as ipset ou rich rules, para alterar ou criar novas no cliente, permitir também fazer o restart do firewall. O resumo do cliente pode ser parecido ao sistema painel, onde podemos adicionar serviços para serem monitorizados, editar os cartões e alterar a posição.

**Resposta:** Firewall do cliente com sub-abas Geral (estado, ler, ↻ reiniciar a firewall, resumo), Acessos do portal, Serviço Oracle, Zonas e regras (✎ editar cada regra rica, criar, remover) e ipsets (✎ editar as entradas numa caixa de texto, criar, apagar) ou Regras ufw. Resumo do cliente como o painel do Sistema: cartões que se reordenam/escondem (por utilizador) e novo cartão Serviços monitorizados (lista por cliente, estado enviado pelo agente). Agente 1.7.4 (reiniciar a firewall a pedido e estado dos serviços).

## 58. Upgrade do sistema dos clientes pelo portal e aba Execuções

**Pergunta:**
> quero que nos clientes, na parte de updates, permita atraves do portal fazer o upgrade, pode ir para a a nova aba nos clientes de execução, onde podemos ver o estado , ao clicar abrir e ver o estado , om output, basicamente deve ser igual ao execução do oracle, caso falhe, que mostre o erro ou erros e posso afzer retomar o processo depois de resolver.

**Resposta:** Aba Atualizações do cliente: Atualizar tudo, Só segurança ou os pacotes selecionados (permissão `clientes.atualizar`, agente 1.8.0). Nova aba Clientes → **Execuções** com os upgrades; cada um abre uma página como a execução do Oracle (painel, tempo, output em direto, caixa de erros, aviso de reinício) e, se falhar, **↻ Retomar** (acaba o que ficou a meio e repete). Evento de fim para notificações.

## 59. "Serviço Oracle do agente parado: sem detalhe" com a porta aberta

**Pergunta:**
> Serviço Oracle do agente (8795/tcp)porta aberta; serviço Oracle do agente <servidor> parado: sem detalhe.

**Resposta:** O `agente-portal testar` (também corrido no fim do setup.sh) é outro processo, sem o serviço Oracle, e enviava ao portal o estado "parado" sem erro, que ficava até à sincronização seguinte do serviço. Agente 1.8.1: o testar verifica se a porta local está a escutar e o portal mantém o estado enviado pelo serviço (só atualiza ativo/erro com essa verificação); se o Oracle foi ativado no .env sem reiniciar o serviço, a mensagem diz para fazer `systemctl restart agente-portal`. O teste do cliente explica o caso para agentes antigos.

## 60. Clientes → Agentes (atualizar e reiniciar)

**Pergunta:**
> no cliente, uma nova aba com o nome de agente, onde mostra todos os clientes e a versão do agente, podemos selecionar o que queremos para fazer update se houver, fazer restart ou podemos fazer update de todos os agentes que precisam de update.

**Resposta:** Nova aba Clientes → **Agentes**: todos os clientes com contacto, versão do agente (desatualizado ou não), serviço Oracle, Python, sistema, última atualização e pedido em curso. Ações: atualizar ou reiniciar os selecionados (ou por linha) e atualizar todos os desatualizados; estado de cada pedido na linha e output ao clicar. Agente 1.8.2 reinicia a pedido.

## 61. Docker: porta 2222 já ocupada

**Pergunta:**
> estou a fazer a preparar o docker, contudo já tinha a porta 2222, ERROR: for oracle-portal  Cannot start service portal: driver failed programming external connectivity on endpoint oracle-portal (...): Bind for 0.0.0.0:2222 failed: port is already allocated

**Resposta:** A porta SSH do contentor (2222 no anfitrião) já estava em uso. Já se podia mudar com `-S <porta>` (fica no `.env`, `PORTAL_SSH_PORT`); agora o `portal-docker.sh` verifica as portas HTTP e SSH antes de arrancar, diz quem as usa, propõe a próxima livre e grava-a no `.env`.

## 62. SSH ao contentor: "No supported authentication methods available (server sent: publickey)"

**Pergunta:**
> No supported authentication methods available (server sent: publickey)

**Resposta:** O SSH do contentor só aceita chave pública e o PuTTY não tinha nenhuma chave configurada. Passos: chave no PC (ssh-keygen ou PuTTYgen), pública em `data/ssh/users/<utilizador>.pub`, `docker compose restart`, e no PuTTY a chave `.ppk` em Connection → SSH → Auth → Credentials. O arranque do contentor passa a aceitar também o formato do PuTTYgen ("---- BEGIN SSH2 PUBLIC KEY ----"), convertendo-o para OpenSSH.

## 63. manage.py no contentor: No module named 'werkzeug'

**Pergunta:**
> python3 manage.py set-admin-password ... ModuleNotFoundError: No module named 'werkzeug'

**Resposta:** Numa sessão SSH o `python3` é o do sistema; os pacotes do portal estão no venv `/opt/venv` (o ENV da imagem não passa para o SSH). O `manage.py` passa a voltar a correr com o Python do venv (`/opt/venv` ou `.venv`) e a imagem põe o venv no PATH das sessões SSH (`/etc/profile.d/portal-venv.sh`). Entretanto: `/opt/venv/bin/python manage.py set-admin-password` ou, no anfitrião, `docker compose exec -u portal portal python manage.py set-admin-password`.

## 64. Contentor: "attempt to write a readonly database" e portal sempre a reiniciar

**Pergunta:**
> coloquei a password de admin no login e depois está sempre a dizer que está a fazer restart ao portal, no log do container, ... sqlite3.OperationalError: attempt to write a readonly database ... agente-oracle entered FATAL state

**Resposta:** O `manage.py` foi corrido como root e deixou ficheiros da BD SQLite (`-wal`/`-shm`) do root em `data/`; o portal e os agentes (utilizador `portal`) deixaram de conseguir escrever. Correção imediata: chown dos ficheiros de `data/` para `portal` e `docker compose restart`. Prevenção: o entrypoint acerta os donos de tudo em `data/` (exceto `ssh/` e `home/`) em cada arranque, e o `manage.py` corrido como root passa para o dono da pasta de dados.

## 65. Módulo Segurança: auditoria, acesso por IP, dois fatores, fator humano, registo com validação e aspeto do login

**Pergunta:**
> quero que tenha um novo modulo, segurança, no qual permite ter auditoria, barramento por ip, ou seja posso colocar uma pool de ip que podem aceder ao portal (...) se escolher o barramento por firewalld e se tiver o serviço ativo, podemos criar uma rich rule e um ipset com o ip, ou ips ou uma mascara por exemplo 10.10.101.0/23 (...) na aparencia, ter a opção de login (...) com uma caixa com um botão e ao carregar entrar no login. (...) Autenticação de Dois Fatores, fator humano no login, e também permitir o registo de utilizador (...) vai validar se existe na AD se tiver ativo e vai ficar no estado por validar (...) o utilizador recebe um email a informar que o acesso foi autorizado. Os administrador ou grupo de administradores, recebem o email de notificação (...) função de gestor do portal e criar um perfil para isso, ou seja o gestor portal.

**Resposta:** Novo módulo **Segurança** com quatro abas: **Auditoria** (visitas, logins, segundo fator, fator humano, bloqueios, registos e configuração, por IP), **Acesso por IP** (lista de IPs/redes; no portal com página "Sem acesso ao portal" ou no firewalld com `ipset-portal-acesso` + regra rica por porta, reposto ao desligar), **Autenticação** (dois fatores TOTP com QR e códigos de recuperação, fator humano "Não sou um robô" por prova de trabalho, bloqueio por tentativas) e **Registo** (login do diretório cria pedido por validar, email aos administradores/gestores, aprovação com perfil e email "acesso autorizado"). Perfil **Gestor do portal** criado. Aparência → Página de login: Clássico, Vidro ou Boas-vindas. Consola: `manage.py seguranca-ip off` e `manage.py 2fa-repor`.

## 66. Cliente → Zabbix: anfitrião indisponível, ver o histórico de CPU e RAM como no Zabbix

**Pergunta:**
> tenho um cliente com o zabbix, mas diz que está indiponivel, Anfitrião (...) Interfaces <IP do cliente> Disponibilidade indisponível, POR ISSO devia permitir ver o historico, o consumo de CPU, RAM de forma com um layout parecido ao do zabbix.

**Resposta:** A aba Zabbix do cliente passa a ter **Gráficos** do histórico lidos da API do Zabbix (history.get até 2 dias, trend.get para períodos maiores): CPU (total, user, system, iowait…), carga, memória (% e bytes), swap, rede e discos, com a tabela último/mín/méd/máx por baixo de cada gráfico e a barra de disponibilidade do agente. Períodos 1 h a 30 dias. Com o agente indisponível mostra o erro do Zabbix (ex. "[113] No route to host"), desde quando e o último dado recebido; sem dados no período escolhido sugere um período maior. Clicar num item numérico abre o gráfico desse item.

## 67. Zabbix: "indisponível" no portal mas sem erros no Zabbix

**Pergunta:**
> mas do lado do zabbix server não dá erros, pdoe ser entre o portal e o zabbix

**Resposta:** A ligação portal → Zabbix estava a funcionar (o portal encontrou o anfitrião e leu os itens); o "indisponível" é o estado da interface **passiva** do agente que a API do Zabbix devolve. Isso acontece quando o agente só envia dados (ServerActive) e o servidor não consegue ligar-se à porta 10050 (Server= no agente ou firewall), mesmo com os dados a chegar. O portal passa a ler a versão do Zabbix, pede a disponibilidade do agente em modo ativo (Zabbix 7) e só mostra "indisponível" se não houver dados nos últimos 15 min; com dados recentes mostra "a receber dados" e explica a interface passiva. Novo bloco **Diagnóstico** (portal → Zabbix e Zabbix → anfitrião: interfaces e erros, itens passivos/ativos, itens não suportados, templates).



## 68. Upgrade do cliente: "needs 23MB more space on the / filesystem", mas o disco tem espaço

**Pergunta:**
> sempre que eu faço atualizar no cliente de SO dá-me Error: Transaction test error: installing package (...) needs 2MB more space on the / filesystem (...) Disk Requirements: At least 23MB more space needed on the / filesystem., mas tem espaço

**Resposta:** O dnf/rpm verifica o espaço da transação inteira: instala os pacotes novos antes de remover os antigos e os pacotes descarregados ficam em `/var/cache/dnf` (no `/`). Por isso o `df` mostra espaço livre e mesmo assim faltam 23 MB. Agente 1.8.3: mostra o espaço em disco antes e depois do upgrade e, se faltar, indica quanto falta por sistema de ficheiros. A execução tem a caixa "Falta de espaço" com **↻ Retomar com opções**: limpar a cache, remover kernels antigos e descarregar os pacotes noutra pasta (`--setopt=cachedir=/u01/cache-pacotes`, sugerida pelos discos do cliente com espaço). As mesmas opções estão nas Atualizações do cliente.

## 69. Atualização do agente para 1.8.3 parada em "a reiniciar o agente"

**Pergunta:**
> [13:49:43] a descarregar https://<portal>/clientes/agente/agente-portal.py (...) /opt/agente-portal/agente-portal.py substituido pela versao 1.8.3 / a reiniciar o agente (PID ...)...

**Resposta:** Erro da 1.8.3: duas anotações de tipo (`list | None`, `list[str]`) só funcionam a partir do Python 3.10/3.9 e o cliente tem 3.9. O `compile()` não as apanha (só falham ao carregar o módulo), por isso o agente novo não arrancou. Corrigido na 1.8.4. A atualização passa também a carregar a versão nova num processo de teste com o mesmo Python antes de substituir o ficheiro; se falhar, mantém a versão atual. No cliente afetado: repor o `.anterior` e reiniciar o serviço, depois atualizar pelo portal.

## 70. "HTTP 401 hora do pedido invalida: o relogio deste servidor esta 654 s adiantado"

**Pergunta:**
> agente <servidor> indisponível há pouco: agente <servidor>: HTTP 401 hora do pedido invalida: o relogio deste servidor esta 654 s adiantado em relacao ao portal (maximo 300 s; ative o NTP ...)

**Resposta:** O relógio do cliente (ou o do portal) está 11 min fora; o serviço Oracle do agente recusa pedidos com mais de 5 min de diferença. O portal passa a compensar: lê a diferença na resposta do agente (funciona já com os agentes atuais), guarda-a por cliente, assina os pedidos seguintes com a hora do agente e repete o pedido. Quando os relógios ficam acertados, a compensação volta a zero sozinha. A página do cliente mostra o aviso com a diferença medida e os comandos do NTP.

## 71. Oracle → Bases de dados: etiqueta "portal" repetida na coluna Ligação

**Pergunta:**
> (imagem: "portal portal portal portal" na coluna Ligação, ao lado de "Pedidos feitos por: Agente <servidor>")

**Resposta:** A etiqueta "portal" (utilizador criado pelo portal) era acrescentada à célula sempre que a linha era atualizada (a cada atualização dos dados ou "↻ Atualizar"). Passa a ser posta uma só vez e a sair se o utilizador deixar de ser do portal.

## 72. Gráficos do Zabbix sempre em "A ler o histórico do Zabbix…"

**Pergunta:**
> quando está a ler os pedidos do zabbix, para fazer os graficos, podemos guardar em cache o anterior para ficar sempre os garficos e depois atualiza quando tem os novos dados. e não A ler o histórico do Zabbix… ou então está sempre a fazer A ler o histórico do Zabbix…

**Resposta:** Os gráficos ficam em cache por cliente e período (como os outros dados do portal). A página mostra logo os últimos e pede os novos em segundo plano; quando chegam, substituem os anteriores. Ao mudar de período, os gráficos anteriores ficam visíveis (esbatidos) até chegarem os novos. Voltar a um período já visto é imediato. Atualização automática a cada 2 min, botão ↻ para ler já. A leitura também ficou mais rápida: um pedido history.get/trend.get por tipo de valor em vez de um por item.

## 73. Compact LOB: nova aba e botão no Shrink para tablespaces de LOBs

**Pergunta:**
> podemos colocar no tablespace shrink quando for um tablespace do tipo lob, TS_NOME_LOB, ou verifica, de ter um botão ao lado do shrink de fazer o que está no repositorio projeto, oracledb, script, `compact_lob`, podemos também colocar isso como uma nova aba ao lado shrink, colocar compact.

**Resposta:** Nova aba **Compact LOB** ao lado do Shrink. Corre o `compact_lob` do repositório como bloco PL/SQL (`sql/compact_lob_block.sql`), como execução do portal. A análise compara o segmento com os dados reais; a execução faz SHRINK SPACE ou MOVE LOB, reconstrói os índices, atualiza as estatísticas e faz o resize opcional. O resultado mostra o ganho por LOB. No Shrink, os tablespaces de LOBs (nome `_LOB` ou mais de metade em LOBs) ficam marcados e têm o botão **📦 Compactar LOBs**. Usa as permissões do shrink.

## 74. Compact LOB: "ORA-00932: inconsistent datatypes: expected - got BLOB" na contagem

**Pergunta:**
> ===== 2. Analise (...) -- ERRO na contagem de <OWNER>.<TABELA>.<COLUNA>: ORA-00932: inconsistent datatypes: expected - got BLOB

**Resposta:** O `COUNT(coluna)` não aceita colunas LOB. A contagem das linhas não nulas passa a `COUNT(CASE WHEN coluna IS NOT NULL THEN 1 END)`, no bloco do portal e no script `compact_lob` (1.0.1), que tinha o mesmo erro.

## 75. setup.sh "precisa de Python 3.8 ou superior com venv" e Clientes → Ferramentas com erro 500

**Pergunta:**
> ERRO     precisa de Python 3.8 ou superior com venv, e agora vou a clientes, ferramentas e dá 500

**Resposta:** Ferramentas (500): o agente, desde a 1.8.2, guarda a hora do último reinício como número (epoch) e a página esperava texto ("'float' object is not subscriptable"). O portal passa a aceitar os dois formatos (filtro `quando` e `clientes.quando_txt`, também na deteção de atualizações falhadas). O agente 1.8.5 volta a guardar a hora em texto. setup.sh com `--oracle`: se o venv do serviço já existir com Python ≥ 3.8, é reutilizado em vez de exigir um python3.8+ no PATH. Um venv estragado (ex. o Python que o criou foi removido por um upgrade) é guardado como `venv.antigo.*` e criado de novo. A procura inclui python3.12/3.11/3.9 e o erro diz quais Pythons encontrou e o que instalar.

## 76. setup-agente.sh --oracle fica pendurado em "Servico Oracle"

**Pergunta:**
> Servico Oracle (pedidos do portal as bases de dados deste servidor), bash setup-agente.sh --oracle no cliente e fica pendurado

**Resposta:** Sem um Python ≥ 3.8 encontrado, o script tentava instalar python3.11/python39 com o dnf; com os repositórios inacessíveis o dnf fica minutos em tentativas, sem mostrar nada. Agora: mostra cada passo ("a procurar um Python…", "a tentar instalar…", "a descarregar…"). O dnf/yum/apt tem limites (timeout 15 s, 1 tentativa, no máximo 3 min) e desiste à primeira vez que não responde. O curl dos wheels, o venv e o pip também têm limites de tempo. Se o venv do serviço já existir com Python ≥ 3.8 (alteração anterior), nem chega a procurar.

## 77. "DPY-3015: password verifier type 0x939 is not supported by python-oracledb in thin mode"

**Pergunta:**
> <BD>: falha na ligação — DPY-3015: password verifier type 0x939 is not supported by python-oracledb in thin mode

**Resposta:** O utilizador da base de dados só tem o verificador de password 10G (0x939), que o modo thin não aceita. Duas soluções: na BD, `SQLNET.ALLOWED_LOGON_VERSION_SERVER=11` (ou 12) no sqlnet.ora e `ALTER USER ... IDENTIFIED BY` com a mesma password (cria os verificadores 11G/12C), confirmado em `DBA_USERS.PASSWORD_VERSIONS`; ou o modo thick no agente do cliente. O agente 1.8.6, ao receber DPY-3015, liga o modo thick com o ORACLE_HOME do servidor (`ORACLE_LIB=auto`, lido do /etc/oratab) e reinicia com o `LD_LIBRARY_PATH` certo (no Linux tem de estar definido antes de o Python arrancar). O portal acrescenta a explicação e a solução ao erro (`bd.ErroLigacao`, `agente_rpc.dica_oracle`).

## 78. DPY-3015 com PASSWORD_VERSIONS "10G 11G 12C"

**Pergunta:**
> DBOPERATOR	10G 11G 12C

**Resposta:** Se o utilizador já tem os verificadores 11G e 12C e a BD continua a usar o 10G, a causa é `SEC_CASE_SENSITIVE_LOGON=FALSE` (passwords sem distinção de maiúsculas): o servidor autentica só com o verificador 10G. Corrige-se com `ALTER SYSTEM SET sec_case_sensitive_logon = TRUE SCOPE = BOTH` (confirmando antes que as aplicações usam as passwords com as maiúsculas certas), ou com o modo thick do agente. A explicação do erro no portal passa a referir este caso.

## 79. DPY-3015 continua (ligação feita pelo portal)

**Pergunta:**
> <BD>: falha na ligação — DPY-3015 (...) — a BD está a autenticar DBOPERATOR com o verificador de password 10G (...)

**Resposta:** A mensagem vem da ligação direta do portal (modo thin; o portal não tem cliente Oracle), não do agente. Para resolver: na BD, `ALTER SYSTEM SET sec_case_sensitive_logon = TRUE SCOPE = BOTH` (dinâmico, sem reinício); ou associar a BD ao cliente (servidor da BD) com os pedidos pelo agente 1.8.6, que passa ao modo thick. O erro passa a dizer se a ligação foi feita pelo portal e porque não foi pelo agente (BD sem cliente associado, ou o motivo do agente indisponível).

## 80. Compact LOB com o DBOPERATOR: "ORA-01031: insufficient privileges" na contagem

**Pergunta:**
> quando tenho fazer um compact lob com o utilizador dboperator, -- ERRO na contagem de <SCHEMA>.<TABELA>.<COLUNA>: ORA-01031: insufficient privileges

**Resposta:** A contagem dos dados reais lê as tabelas dos outros schemas (`SELECT COUNT(*), SUM(DBMS_LOB.GETLENGTH(...))`) e precisa de `SELECT ANY TABLE`. O `SELECT ANY DICTIONARY` do DBOPERATOR só dá as vistas do dicionário. Para executar com estatísticas é preciso também `ANALYZE ANY`. Os dois entram no script do utilizador do portal (Oracle → Definições → utilizador do portal). O Compact LOB passa a verificar os privilégios no início (`SESSION_PRIVS`) e avisa com o `GRANT` a correr; o erro ORA-01031 na contagem diz qual o GRANT em falta.

## 81. Módulo GitLab: editor de repositórios Ansible

**Pergunta:**
> quero criar um novo modulo, de nome gitlab, onde posso colocar um repositorio, com um branch, depois defino onde será feito o upload ou o clone do repositorio no servidor portal, a ideia é ter algum parecido ao semaphore (...) uma especie de red hat tower, onde podemos gerir todo o ansible (...) a ideia é conseguir editar os ficheiros yml ou jinja, fazer save e no final podemos fazer o push(publish) para o repositorio, onde podemos colocar o comentário, o portal pode sugerir, sempre que houver pull, deve indicar que existe. podemos ter mais do que um branch, podemos definir o vault, onde esta o ficheiro de inventário (...) neste momento quero mais um editor

**Resposta:** Novo módulo **GitLab** (`app/gitrepo.py`, `app/modules/gitlab/`, `app/static/editor.js`). Repositórios com endereço, branch, pasta de clone no servidor, token HTTPS ou chave SSH (cifrados), autor dos commits, utilizador do sistema (`sudo -u`), inventário, password do vault e utilizador do Ansible. Página do repositório com árvore de ficheiros, vista Ansible (playbooks, roles, inventários, vars, vault) e editor próprio (sem dependências externas) com realce de YAML/Jinja, validação ao escrever, Ctrl+S. Publicar = commit + push com comentário sugerido; fetch automático com aviso "N commits por puxar" e botão Pull; branches; desencriptar e voltar a cifrar ficheiros vault; syntax-check, list-tasks, list-hosts e inventário. `ansible-core` e `pyyaml` no requirements.txt; cliente SSH no instalar.sh. Agendamento fica para depois.

## 82. GitLab com utilizador do sistema: "sudo: a password is required"

**Pergunta:**
> aviso: não foi possível dar a pasta a <utilizador>: [Errno 1] Operation not permitted: '/opt/<instância>/data/git/ansible'
> $ git clone --branch main https://<servidor>/<grupo>/ansible.git /opt/<instância>/data/git/ansible
> sudo: a password is required

**Resposta:** O portal corre com o utilizador do serviço (não é root): não pode dar a pasta a outro utilizador, e o `sudo -u <utilizador>` precisa de uma regra no sudoers. Novo `sudo ./instalar.sh --gitlab <instância> on <utilizador>` (também `off` e `status`): cria `/etc/sudoers.d/<instância>-gitlab` (git, tee, mkdir, mv, rm e os ansible do venv, validado com visudo) e uma ACL que deixa o utilizador criar e alterar os clones em `data/git` (só atravessa `data/`, sem ler a BD nem as chaves); apaga a pasta vazia da tentativa anterior. No portal deixou de se tentar mudar o dono da pasta: o clone é feito pelo próprio utilizador; criar, renomear, apagar e guardar ficheiros passam por `sudo -u` quando o portal não tem permissão; a password do vault vai por variável de ambiente (script sem segredo) e o `ansible-vault encrypt` lê do stdin, sem ficheiros temporários; com SSH usa as chaves de `~<utilizador>/.ssh`. Alternativa sem sudo: deixar o "Utilizador do sistema" vazio (git e ansible como o utilizador do portal).

## 83. GitLab: "cannot exec '/tmp/portal-git-.../askpass.sh': Permission denied"

**Pergunta:**
> $ git clone --branch main https://<servidor>/<grupo>/ansible.git /opt/<instância>/data/git/ansible
> fatal: cannot exec '/tmp/portal-git-xxxx/askpass.sh': Permission denied
> fatal: could not read Username for 'https://<servidor>': terminal prompts disabled

**Resposta:** O sudo já funciona (o clone corre como o utilizador do sistema), mas o git não conseguiu executar o script de credenciais no `/tmp` (montado com `noexec` no servidor). O token passa a ir por um *credential helper* inline do git (`-c credential.helper='!f() {...}'`, corrido por `sh -c`, com o token só numa variável de ambiente): não há ficheiros executáveis. A password do vault também deixou de usar script: nas verificações vai pelo stdin (`--vault-password-file /dev/stdin`) e desencriptar/cifrar usa a biblioteca do ansible-core no portal. A mensagem de erro deixou de confundir este caso com falta de permissão na pasta.

## 84. GitLab: "could not create leading directories ... Permission denied"

**Pergunta:**
> $ git clone --branch main https://<servidor>/<grupo>/ansible.git /opt/<instância>/data/git/ansible
> fatal: could not create leading directories of '/opt/<instância>/data/git/ansible': Permission denied

**Resposta:** As credenciais já passam; falha o acesso do utilizador do sistema à pasta: não consegue atravessar `data/`. Causa: o `instalar.sh` (instalação e `--atualizar`) faz `chmod 700 data`, o que põe a máscara da ACL a `---` e anula a entrada do utilizador (ou o `setfacl` não existia). Correções: o `instalar.sh` reaplica a ACL do módulo GitLab depois de cada instalação/atualização; o `--gitlab ... on` instala o pacote `acl` se faltar e verifica como o próprio utilizador se consegue escrever em `data/git` (o `status` também), mostrando as permissões do caminho se não; o erro do clone no portal mostra o modo/dono/ACL de cada pasta do caminho e a alternativa sem ACL (pasta do utilizador, ex. `/srv/ansible/<repositório>`).

## 85. instalar.sh --atualizar: "chown: changing ownership of 'data/portal.sqlite3-wal': No such file or directory"

**Pergunta:**
> chown: changing ownership of '/opt/<instância>/data/portal.sqlite3-wal': No such file or directory
> ERRO na linha 1123: chown -R "$UTIL:$UTIL" "$DIR/data" "$DIR/.venv"

**Resposta:** Com o portal a correr, o SQLite apaga o `-wal` entre a listagem e o `chown -R`, e o `set -e` parava a atualização. O `instalar.sh` passa a mudar o dono só dos ficheiros que não são do utilizador de serviço (`find -ignore_readdir_race ... -exec chown`), ignora os que desaparecem a meio e no fim avisa se ficou algum com outro dono. Voltar a correr o `--atualizar` (que também reaplica a ACL do módulo GitLab).

## 86. GitLab: "You are not allowed to download code from this project" (403)

**Pergunta:**
> remote: You are not allowed to download code from this project.
> fatal: unable to access 'https://<servidor>/<grupo>/ansible.git/': The requested URL returned error: 403

**Resposta:** O portal e o sudo já estão bem: o GitLab recebeu o token e recusou. Um 403 (e não 401) quer dizer que o token é válido mas o seu dono não tem acesso ao código: não é membro do projeto/grupo, tem só o papel Guest/Minimal (clonar precisa de Reporter; publicar, de Developer, ou Maintainer em branches protegidos), ou o token não tem o âmbito `read_repository`/`write_repository` (`read_api` não chega). Com token, o "Utilizador do GitLab" não importa: conta o dono do token. Novo **Testar acesso** (repositório por clonar, e 🔑 na barra): `git ls-remote` e a API do GitLab (`personal_access_tokens/self`, `user`, `projects/:id`) mostram o nome e os âmbitos do token, a quem pertence e o papel no projeto; o mesmo diagnóstico aparece sozinho quando um clone, fetch ou publicar falha com 401/403.

## 87. Ansible do sistema: "apt install ansible-core"

**Pergunta:**
> apt install ansible-core

**Resposta:** Serve. O portal procura o `ansible-playbook`/`ansible-vault`/`ansible-inventory` primeiro no venv (requirements.txt) e depois no PATH (`/usr/bin`, do apt). As verificações já funcionavam assim; desencriptar/cifrar ficheiros vault usava só a biblioteca do venv e passa a usar também o `ansible-vault` do sistema (`decrypt`/`encrypt --output -`, texto pelo stdin, password por um pipe `/dev/fd/N`, sem ficheiros temporários nem sudo). O `instalar.sh --gitlab ... on <utilizador>` inclui no sudoers os `ansible-*` do venv e os do sistema: voltar a corrê-lo depois do `apt install`.

## 88. Vault com outro utilizador ("/dev/stdin: Permission denied") e preparação do servidor

**Pergunta:**
> ansible-inventory --graph --vars -i inventory --vault-password-file /dev/stdin
> [ERROR]: Could not read vault password file '/dev/stdin': [Errno 13] Permission denied: '/dev/stdin'
>
> Devia depois de ativar o modulo, dar para fazer a configuração de todo o ambiente para funcionar o modulo, instalar as dependencias, permissões, pelo menos indicar que comandos executar com o utilizador root ou sudo.

**Resposta:** Com `sudo -u <utilizador>` o ansible reabre `/dev/stdin`, que é um pipe do utilizador do portal com modo 0600: o outro utilizador não o pode abrir. O pipe passa a ter leitura para os outros (`fchmod 0604`); só o próprio processo (ou root) lhe chega por `/proc/<pid>/fd`. Nova página **GitLab → 🛠 Preparação do servidor** (e aviso na lista de repositórios enquanto faltar algo): verifica git, cliente SSH, ansible-core, PyYAML, a pasta dos clones e, por utilizador do sistema dos repositórios, se existe, se o `sudo -n -u` funciona para o git e o ansible e se escreve na pasta do clone; mostra os comandos a correr como root/sudo (apt ou dnf conforme o sistema; no Docker, reconstruir a imagem), com botão Copiar.

## 89. Inventário: só ver o ficheiro; vista avançada para administradores

**Pergunta:**
> quando clico em inventario, aparece muita informação, $ ansible-inventory --graph --vars -i inventory --vault-password-file /dev/stdin (...) |--{<variável>_password = ...} (...) eu apenas queria visualizar o ficheiro com o inventory, onde eu indico o nome e onde está o ficheiro, esta informação pode ser mais avançada, sendo que apenas quem pode é quem for administrador, pode ficar ao lado da configuração, podendo ver apenas um host do inventory.

**Resposta:** O botão **Inventário** da árvore passa a abrir no editor o ficheiro definido em "Inventário" na configuração (se for uma pasta, abre-a na árvore com o ficheiro hosts). O `ansible-inventory --graph --vars` foi retirado: mostrava todas as variáveis com o vault desencriptado e a saída ficava guardada no registo das operações; essas saídas antigas são apagadas da BD no arranque. Nova página **🗂 Inventário**, ao lado da Configuração, só com `gitlab.gerir`: árvore de grupos e hosts (`--list`, as variáveis não saem do servidor) e, ao escolher um host, as variáveis desse host (`--host`), com os valores sensíveis (password, token, key, hash, secret…) escondidos e opção para os mostrar; nada é registado. Recomendação: as passwords que apareceram nessa saída devem ser mudadas.

## 90. GitLab: "fatal: cannot change to '/opt/<instância>/data/git/ansible': Permission denied" no fetch

**Pergunta:** (imagem do cartão do repositório: "em dia", mas "origem verificada: ... — fatal: cannot change to '/opt/<instância>/data/git/ansible': Permission denied")

**Resposta:** O status funciona; o erro é de um fetch automático que correu durante um `./instalar.sh --atualizar`: o script fazia `chmod 700 data` (máscara da ACL a `---`, o utilizador do sistema deixa de atravessar `data/`) e só depois reaplicava a ACL; além disso o `chown` de `data/` passava também pelos clones e tirava-os ao utilizador do sistema. Correções no `instalar.sh`: `data/git` fica fora do chown; com o módulo GitLab ativo, o modo 700 de `data/` é posto pela ACL num só passo (`setfacl -m u::rwx,g::---,o::---,m::--x`), sem janela sem acesso. No portal: a lista de repositórios também dispara o fetch automático (de 5 em 5 minutos), o erro antigo desaparece no fetch seguinte bem-sucedido; o erro "cannot change to" tem explicação; a Preparação do servidor verifica se cada clone é do utilizador do sistema e se ele o consegue usar, e dá o comando (`chown -R <utilizador>: <pasta>`).

## 91. O erro do fetch continua no cartão do repositório

**Pergunta:** (imagem: "em dia", mas "origem verificada: <hora> — O utilizador do sistema do repositório não consegue entrar na pasta do clone (...)") continua com este erro

**Resposta:** O "em dia" é lido no momento (o `git status` como o utilizador do sistema funciona); a linha "origem verificada" é o resultado guardado do último fetch automático, que só voltava a correr 5 minutos depois. Depois de um erro, o fetch automático passa a tentar de novo ao fim de 1 minuto (lista e página do repositório). Se o "cannot change to" se repetir, o erro guardado e a saída do botão ⟳ Fetch mostram as permissões (modo, dono, ACL) de cada pasta até ao clone, para se ver onde falha.

## 92. "ansible não instalado", mas está instalado

**Pergunta:**
> diz que o ansible não está instalado, mas está, git version 2.43.0 ansible não instalado 🛠 Preparação do servidor

**Resposta:** O portal encontrava o `ansible-playbook`, mas o `ansible-playbook --version` falhava no serviço e a página dizia "não instalado". Causa provável: o serviço corre sem locale UTF-8 (o ansible-core recusa-se a arrancar: "Ansible requires the locale encoding to be UTF-8") e com um HOME sem escrita (`~/.ansible`). O ansible passa a correr sempre com `LC_ALL=C.UTF-8` e, com o utilizador do portal, com `ANSIBLE_HOME`/`ANSIBLE_LOCAL_TEMP` em `data/ansible`. Se ainda assim falhar, a lista e a Preparação do servidor mostram "ansible com erro: <mensagem do ansible>" em vez de "não instalado".

## 93. Módulo Tarefas de equipa

**Pergunta:**
> quero um novo modulo de tarefas de equipa, onde podemos adicionar tarefas, onde existe um dashboard onde podemos ver as tarefas da equipa, depois de ativar, podemos criar uma equipa, onde podemos colocar os elementos dessa equipa, que podem ser utilizadores locais ou de AD (...) aba dashboard onde temos as tarefas já feitas, as por fazer, temos também o calendário da equipa com as tarefas, depois uma aba de tarefas (...) qual a tarefa, se está relacionada com outra tarefa já criada, quem será o responsavel, quem são os elementos que vão participar na tarefa ou a equipa inteira, descrição, prazo (...) grau de prioridade, observações, meta onde podemos criar dentro de uma tarefa, fases. (...) definições das tarefas, onde podemos criar, editar ou apagar grau de prioridade, todos os dias deve ser enviado um email por smtp com a lista de tarefas (...) quando é atribuida uma tarefa a um utilizador, esse utilizador recebe uma notificação por smtp (...) workflow, onde podemos indicar qual processo da tarefa (...) o grau % da tarefa feito, tipo uma barra (...) zona de graficos onde podemos ver as tarefas feitas, ainda não realizadas.

**Resposta:** Novo módulo **Tarefas** (`app/equipa.py`, `app/modules/equipa/`, tabelas `eq_*`). Abas Dashboard (contadores, por fazer, feitas, calendário mensal da equipa), Tarefas (lista com filtros ou quadro por estado com arrastar), Gráficos, Equipas (elementos do portal ou do AD, gestor/membro, email) e Definições (prioridades e estados do workflow configuráveis, aviso por email). Tarefa com equipa, responsável, participantes ou equipa inteira, relacionada, prioridade, estado, início/prazo, descrição, meta com fases, observações, % feito (barra; pelas fases quando as há), histórico e comentários. Email (SMTP) e sininho a quem é atribuído; resumo diário por email como tarefa agendada (08:00, dias úteis). Permissões `equipa.tarefas`, `equipa.todas`, `equipa.equipas`, `equipa.definicoes`.

## 94. Módulo Certificados

**Pergunta:**
> quero criar um modulo para criar e guardar os certificados, por exemplo coloco o private key, a ca, subca e o certificado e gera o wildcard.pem com a cadeia completa para colocar nos apache ou nginx (...) a ordem é chave privada, o certificado, depois subca e ca (...) -----BEGIN RSA PRIVATE KEY----- (...) posso tirar no formato crt sem o private key, em que o private fica no .key, (...) indicar a validade do certificado e quando tiver a 1 mês ou como estiver definido, avisar por notificação (...) formato pfx, cer (...) indicar o dns do servidor e ele deve checkar o certificado no apache, nginx, tomcat, iis e guardar essa informação da validade (...) Certificate Decoder, openssl x509 -in certificate.crt -text -noout (...) ferramentas (SSL Checker, CSR Decoder, Certificate Decoder, Certificate Key Matcher, SSL Converter) (...) gerir os certificados instalados.

**Resposta:** Novo módulo **Certificados** (`app/certs.py`, `app/modules/certificados/`, tabelas `cert_certificados` e `cert_endpoints`), com a biblioteca `cryptography`. Importar colando ou por ficheiros (PEM, CRT, CER, KEY, PFX, P7B, ZIP): confirma chave ↔ certificado e ordena a cadeia; chave cifrada na BD. Exportar: PEM completo (chave RSA PKCS#1 + certificado + subCA + CA), .key, PFX com password, CRT com cadeia, só certificado, ca-bundle, CER e P7B. Servidores DNS:porta (Apache/nginx/Tomcat/IIS) lidos pela rede, com validade, nome, cadeia e ligação ao certificado guardado. Ferramentas: SSL Checker, CSR Decoder, Certificate Decoder (ficha como na imagem + `openssl x509 -text -noout`), Key Matcher e SSL Converter. Aviso diário (evento "Certificado a expirar ou expirado", 30 dias por omissão, configurável) por sininho e email.

## 95. Certificados: servidores por grupo e filtro por domínio

**Pergunta:**
> podemos nos servidores catalogar por grupo, por exemplo outsystems, web, e depois podemos fazer filtro por <domínio>.pt, <outro>.pt esse tipo de coisa.

**Resposta:** Servidores com campo **Grupo** (texto livre com sugestões dos grupos já usados). A lista aparece agrupada (cabeçalho por grupo com o número de servidores e quantos estão a expirar; "Sem grupo" no fim) e tem filtros por grupo, por domínio (calculado do DNS: os dois últimos níveis, ou três em `*.gov.pt`/`*.com.pt`/`*.co.uk`; IPs em "IP"), por validade (a expirar, expirados, com erro, OK) e por texto (nome, DNS, CN, emissor, notas). O domínio aparece ao lado do DNS e filtra ao clicar. Coluna `grupo` acrescentada à tabela `cert_endpoints` nas instalações existentes.

## 96. Certificados: servidor com vários DNS (alias)

**Pergunta:**
> e um servidor pode ter mais do que um dns, alias dns

**Resposta:** Campo **DNS alternativos (alias)** no servidor (um por linha ou separados por vírgula; até 50). Na verificação, cada alias é lido pelo próprio nome com SNI = alias: guarda o certificado apresentado, a validade, se o nome consta do certificado (CN/SAN) e se é o mesmo certificado do DNS principal. Na lista aparecem como etiquetas por baixo do servidor (✓ ok, ! a expirar, ✗ erro ou nome em falta, ≠ certificado diferente), com o detalhe ao passar o rato. O filtro por domínio e a procura incluem os aliases; o "Instalado em" de cada certificado mostra os nomes onde está; a verificação diária avisa também dos aliases com problema. Colunas `aliases` e `aliases_res` acrescentadas a `cert_endpoints`.

## 97. Certificados: thumbprint (certificate_hash do IIS) para o Ansible

**Pergunta:**
> preciso também de saber do `certificate_hash` para depois conseguir através do ansible encontrar e trocar (win_iis_webbinding ... certificate_hash: "{{ certificate_hash }}")

**Resposta:** O `certificate_hash` do IIS é o thumbprint: SHA-1 do certificado em hexadecimal sem `:` (o mesmo que `openssl x509 -noout -fingerprint -sha1` sem os `:`). Passa a aparecer na ficha do certificado (com botão copiar), na lista de certificados, na lista de servidores (o certificado que cada servidor apresenta — o atual, a trocar) e no detalhe de cada alias. Na página do certificado há um bloco "IIS / Windows (Ansible)" com `win_certificate_store` (importar o PFX em LocalMachine\My) e `win_iis_webbinding` com o `certificate_hash` já preenchido. A procura de servidores aceita o thumbprint, com ou sem `:`.

## 98. Certificados: .keystore para o Tomcat

**Pergunta:**
> falta também o .keystore para os servidores que tenham o tomcat.

**Resposta:** Novo "Keystore Java (.keystore)" no Descarregar (e no SSL Converter): chave + certificado + cadeia numa entrada `PrivateKeyEntry` com alias (por omissão `tomcat`) e password (mínimo 6 caracteres). Tipo **PKCS12** (Tomcat 8.5+ / Java 8u60+, `certificateKeystoreType="PKCS12"`) ou **JKS** (Tomcat/Java antigos), este feito pelo `keytool` do servidor do portal (`apt install default-jre-headless` se faltar). O PKCS12 usa cifra compatível (3DES/SHA-1) para os Java antigos; a mesma opção existe agora no PFX ("PFX compatível", para Windows Server 2016). "Como usar" mostra o `<Connector>`/`<SSLHostConfig>` do `server.xml`. Exportar o keystore conta como exportar a chave privada (permissão e auditoria).

## 99. Certificados: PFX legado para Windows Server 2012

**Pergunta:**
> openssl pkcs12 -export -certpbe PBE-SHA1-3DES -keypbe PBE-SHA1-3DES -nomac -in <certificado>.pem -out <servidor>-legacy.pfx
> existe um servidor em que o pfx tem que usar outro algoritmo por ser windows 2012

**Resposta:** A opção "PFX compatível" passou a "Cifra do PFX" com três escolhas: Moderna (AES-256, Windows 2019+), Compatível (3DES/SHA-1 com MAC, Windows 2016 e Java antigo) e **Legado (3DES, sem MAC, Windows 2012/2008)**. O legado é feito pelo openssl do servidor do portal exatamente com esse comando (`-certpbe PBE-SHA1-3DES -keypbe PBE-SHA1-3DES -nomac`, password por variável de ambiente, ficheiros temporários 0600 apagados no fim) e descarrega `<nome>.legacy.pfx`. Também no SSL Converter ("PKCS#12 / PFX legado").

## 100. Certificados: "Servidor guardado e verificado: TimeoutError: timed out"

**Pergunta:**
> Servidor guardado e verificado: TimeoutError: timed out

**Resposta:** O servidor do portal não obteve resposta do destino nessa porta em 10 s: quase sempre uma firewall entre os dois (porta filtrada) ou a porta errada. A verificação passou a ser feita por fases e a dizer qual falhou: DNS ("o servidor do portal não resolve <nome>"), TCP em cada IP do nome ("não respondeu em 10 s — firewall ou porta errada", "ligação recusada — nada à escuta nesta porta", "sem rota para o destino") e TLS ("aceitou a ligação mas não respondeu ao TLS", "erro TLS — não é HTTPS nesta porta"). Também regista o IP usado. A página indica o teste manual a partir do servidor do portal (`openssl s_client -connect <DNS>:<porta> -servername <DNS>`).

## 101. GitLab: erro "cannot change to" no cartão, com a Preparação toda a verde

**Pergunta:** (imagem do cartão: "em dia", mas "origem verificada: <data> — O utilizador do sistema do repositório não consegue entrar na pasta do clone (...) Permissões: drwx------+ <utilizador> /opt/<instância>/data | ...") no portal o gitlab dá este erro, já fiz o preparar mas está tudo a verde

**Resposta:** O `drwx------+` de `data/` mostra a máscara da ACL a `---` no momento em que esse fetch falhou: o utilizador do sistema deixou de poder atravessar `data/`. Depois o `--gitlab ... on` voltou a pôr a ACL (por isso a Preparação está verde), mas o cartão continuava a mostrar o erro antigo, e com a hora do novo fetch automático a correr (o fetch automático gravava a hora quando arrancava, não quando acabava). Correções: o cartão mostra "último fetch falhou (<hora do erro>)" e "a tentar de novo…" enquanto o novo fetch corre; a hora gravada é a do resultado. Causa provável do `---`: a página Sistema sugeria `chmod 700` em `data/` por estar 710 com ACL — um `chmod 700` põe a máscara a `---`; passa a aceitar 700/710 com ACL e a avisar para não usar chmod nessa pasta.

## 102. GitLab: depois do `--gitlab ... on` a Preparação continua a pedir um comando

**Pergunta:**
> O servidor do portal ainda não está preparado para o módulo GitLab (clone Gitlab - Main (/opt/<instância>/data/git/ansible) usável por <utilizador>, <utilizador> escreve em /opt/<instância>/data/git). Ver o que falta e os comandos a executar, sempre que é feito o sudo /opt/<instância>/instalar.sh --gitlab <instância> on <utilizador>, tenho que executar sempre um comando sugerido.

**Resposta:** O `--gitlab ... on` só tratava a pasta `data/git`, não os clones que já lá estavam (feitos antes da ACL, ou que tinham passado para o utilizador do portal), e a Preparação exigia que o clone fosse do utilizador do sistema. Agora: o `--gitlab ... on` (e cada `--atualizar`) aplica a ACL também, recursivamente, a cada clone em `data/git`, para o utilizador do sistema e para o do portal (com ACL por omissão nas pastas, para os ficheiros novos); a verificação no fim é feita como o portal a faz (`sudo -n -u <utilizador>` a partir do utilizador de serviço: criar uma pasta em `data/git` e escrever no `.git` de cada clone) e mostra o `namei -l`/`getfacl` do que falhar; a Preparação deixa de exigir o dono do clone e testa se o utilizador do sistema consegue usar o clone e escrever no `.git`.

## 103. GitLab: aba Vault com confirmação da password do utilizador

**Pergunta:**
> no gitlab, devia dar para ver os ficheiros encriptados com o ansible-vault, devia ter uma aba onde podemos ver todos os ficheiros com ansible-vault, para visualizar o ficheiro deve ter o icon de um cadeado e ao clicar ele deve pedir a password do utilizador para validar, uma vez que a chave do ansible-vault já está guardada no portal.

**Resposta:** Nova aba **🔒 Vault** na árvore do repositório: lista todos os ficheiros cifrados por inteiro (`$ANSIBLE_VAULT`, ícone 🔒) e os YAML com valores `!vault |` (🔐, com o número de valores), incluindo os das roles. Ao clicar, o portal pede a password do próprio utilizador (a mesma do login, local ou AD), confirma-a no servidor e mostra o ficheiro desencriptado com a chave do vault guardada no repositório; nos `!vault` inline mostra cada valor decifrado no lugar (só leitura). A confirmação vale 10 minutos (5 tentativas erradas bloqueiam 10 minutos); desencriptar e guardar ficheiros do vault exigem-na; cada visualização e cada password errada ficam na auditoria. Precisa da permissão `gitlab.ansible`.


## 104. Clientes: scripts agendados (cron e timers) vigiados pelo agente

**Pergunta:**
> quero que o agente que temos nas maquinas possa verificar se existem scripts a correr, a ideia é que quando corre esse script, o agente recebe um aviso que correu bem, se houve algum problema, no cliente, o script está definido no crontab -l do root ou no /etc/crontab, a ideia é o agente detetar de forma automatica, sendo possivel fazer manualmente, os scripts são neste momento o /oracle/admin/tools/mount-islive/bin/check_mount.sh, /oracle/backup/rman/monitor/bin/check_rman_backup.sh, que estão no repositorio projetos.

**Resposta:**

| Peça | Implementação |
|---|---|
| Agente 1.9.0: deteção | Lê o crontab de cada utilizador (`/var/spool/cron`), `/etc/crontab`, `/etc/cron.d` e os timers systemd que não são do sistema; tira de cada linha o horário, o utilizador, o script e o log (`>> ficheiro`). Envia a lista a cada 10 min (`agente-portal agendados` mostra-a) |
| Agente: vigilância | A cada 15 s vê o arranque (linha `CMD` do log do cron ou o processo do script) e o fim; o resultado vem das linhas novas do log (ORA-/RMAN-/ERRO/FAIL → erro, WARN/AVISO → aviso); timers pelo código de saída da unidade |
| Agente: reporte direto | `agente-portal executar -- script` (embrulho no crontab) e `agente-portal executado --script "$0" --codigo $rc` (no fim do script): código de saída, duração e mensagem. Quem se reporta deixa de ser seguido pelo processo |
| Portal | Aba **Agendados** no cliente e **Clientes → Agendados** (todos): estado, última e próxima execução, duração, histórico. **＋ Acrescentar script** (manual: script/log, horário, tolerância) e **Deixar de vigiar** (permissão `clientes.agendados`) |
| Avisos | Evento **Script agendado de um cliente** (erro, aviso, não correu, voltou a correr bem) e a tarefa **Verificar os scripts agendados dos clientes**, que deteta as execuções que não aconteceram à hora prevista + tolerância |
| `check_mount.sh` e `check_rman_backup.sh` | `trap` no `EXIT` que chama `agente-portal executado` com o código de saída e um resumo (mounts OK/recuperados/em baixo; `OK`/`FAILED` do RMAN). Sem o agente não faz nada; `PORTAL_AGENTE=nao` desliga. Monitor RMAN passa a 1.4.0 |

Testado com crontabs de teste: deteção dos 4 trabalhos, script com erro no log apanhado pelo cron + processo, os dois scripts a reportarem erro e depois OK ("voltou a correr bem"), `executar` com código 3 e o aviso de "não correu".

## 105. Certificados: verificação com barra de progresso e detalhe

**Pergunta:**
> nos certificados quando colocamos a fazer verificar, não existe nada e nem output, devia haver um ouput com o detalhe o que está a fazer, por exemplo com uma barra de progressão.

**Resposta:**

| Antes | Agora |
|---|---|
| "Verificar todos" era um pedido síncrono: a página ficava parada até ao fim (10 s por servidor sem resposta) e só no fim aparecia uma mensagem | Corre em segundo plano e abre uma janela com barra de progresso (feitos / total), o servidor em curso, o tempo e um registo ao vivo |
| Sem detalhe | Cada fase por servidor e por DNS alternativo: DNS (IPs), TCP, handshake TLS (protocolo, cifra, SNI), cadeia (n.º de certificados, CN, validade), confiança e nome; resultado ✓ / ! / ✗; no fim os avisos de validade enviados e o resumo (OK, a expirar, com erro) |
| O ⟳ de um servidor e "Guardar e verificar" também esperavam sem nada | Usam a mesma janela |

O progresso fica na base de dados (vale com vários workers): fechar a janela não para a verificação, que aparece na barra "A atualizar"; ao voltar à página, uma verificação em curso reabre a janela. Só uma verificação de cada vez (um segundo pedido segue a que já está a correr).

## 106. Agendados: log do script guardado em cada execução

**Pergunta:**
> eu quero dizer onde está o log do script, no agendados, assim cada vez que corre o script pelo cron, o agente sabe, e guarda o log na base de dados do portal, podendo guardar até 1 ano de logs, isso pode ser definido em cada cliente ou por defeito nas configurações do agente.

**Resposta (agente 1.9.1):**

| Peça | Implementação |
|---|---|
| Log do script | Em Agendados → ✎ indica-se o log de qualquer trabalho; num trabalho detetado substitui o do `>>` do cron (ex. `check_rman_backup.sh`, sem redirecionamento, escreve em `.../logs/monitor_execution.log`). O agente recebe-o na sincronização |
| Captura | Em cada execução o agente envia o que o script escreveu no log nessa execução (do tamanho antes do arranque até ao fim; log rodado lê do início); com `executar`, a saída do comando; com `executado`, as linhas desde a execução anterior. Saída 0 com erros/avisos no log fica "Aviso" |
| Portal | Log guardado com a execução (`cliente_execucoes.log`); **📄** na lista de execuções abre-o (procura, erros/avisos a cor, descarregar) |
| Quanto tempo | Configuração → Clientes → **Scripts agendados**: dias por omissão (90, até 366) e tamanho máximo por execução (1024 KB, o início é cortado); cada cliente pode ter os seus dias (Configuração → Clientes → cliente). A tarefa dos agendados apaga as execuções e os logs mais antigos |
| Envio | A fila do agente vai em lotes de até 4 MB; o socket local aceita a saída do `executar` |

## 107. Agendados: logs em pastas (nomes com datas), janela do log, subabas e rotinas do sistema

**Pergunta:**
> nos logs, pode haver logs com nome com datas, nesse caso será melhor colocar a pasta e depois o portal le os logs todos e mostra por data, sendo que ao clicar nos logs abre uma janela com um layout trabalhado, visivel e compreensível. Últimas execuções devem ser uma subaba e também Como o agente sabe o resultado. temos [/usr/sbin/raid-check](<portal>/clientes/cliente/<id>?aba=agendados&job=4) e o [run-parts /etc/cron.hourly](<portal>/clientes/cliente/<id>?aba=agendados&job=3) são coisas de sistema, esses não deviam aparecer, ou então devia ficar numa subaba de rotina de sistema, mas podemos desativar para que o agente não faça monitorização dessas coisas.

**Resposta (agente 1.9.2):**

| Pedido | Implementação |
|---|---|
| Pasta de logs | O log do ✎ aceita pasta (`/caminho/logs/`) ou padrão (`/caminho/logs/backup_*.log`). O agente envia cada ficheiro novo ou alterado (inteiro até ao tamanho máximo, parado há 20 s, só os dos dias guardados, 30 por minuto) e o resultado de cada um (erros/avisos). Tabela `cliente_ag_logs`, um registo por ficheiro (atualizado se crescer); apagados com os dias do cliente |
| Mostrar por data | Subaba **Logs**: uma tabela agrupada por dia (n.º de ficheiros e quantos com erro), hora, ficheiro, trabalho, tamanho e resultado; filtros por trabalho, datas e nome. Em Execuções, **📁 logs** mostra os ficheiros dessa execução |
| Janela do log | Cabeçalho com estado, nome, data, caminho, trabalho e tamanho; resumo com linhas, erros, avisos e os códigos ORA-/RMAN-/TNS- (clicáveis); fundo escuro, números de linha, linhas de erro a vermelho e de aviso a amarelo, datas realçadas; ▲▼ entre erros (abre no primeiro erro), "Só erros e avisos", quebrar linhas, procura com realce; ◀ Anterior / Seguinte ▶ entre os logs do mesmo trabalho; descarregar |
| Subabas | Trabalhos, Execuções (com filtro de estado), Logs, Rotinas do sistema, Como funciona |
| Rotinas do sistema | `run-parts`, `raid-check`, sysstat, logrotate e comandos em `/usr`, `/bin`, `/sbin` (fora de `/usr/local`) passam para a subaba própria, fora das contas e dos avisos, e deixam de ser vigiadas por omissão (as já existentes também, uma vez). Vigiar uma a uma ou todas em Configuração → Clientes → Scripts agendados |

## 108. Upgrade do sistema: em que fase está

**Pergunta:**
> está nos pacotes o atualizar, como posso ver em que fase está o processo

**Resposta:** Clientes → Execuções → a execução do upgrade (ou, na aba Atualizações do cliente, "Ver a execução #N"). O painel passa a mostrar a fase, lida do output do dnf/yum/apt:

| Fase | Como é detetada | Barra |
|---|---|---|
| Preparar | início (espaço, cache, kernels antigos) | 0–3 % |
| Repositórios | `Last metadata expiration`, `Hit:`, `Reading package lists` | 3–8 % |
| Dependências | `Dependencies resolved`, `Transaction Summary` (n.º de pacotes) | 8–12 % |
| Descarregar | `(x/N): pacote.rpm`, `Get:x` | 12–45 % |
| Teste da transação | `Running transaction check/test` | 45–50 % |
| Instalar | `Upgrading/Installing/Cleanup : pacote x/N`, `Unpacking`/`Setting up` | 50–92 % |
| Verificar | `Verifying : pacote x/N` | 92–99 % |
| Concluído | `Complete!` / `codigo de saida 0` | 100 % |

Mostra a fase, o contador (ex. `411/680`), a % e o pacote atual; na aba Atualizações do cliente uma mini-barra com a fase. Corrigido também o "Acompanhar o fim", que só começava a seguir o output depois da primeira atualização.

## 109. Upgrade: repositórios inacessíveis (proxy)

**Pergunta:**
> W: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/noble/InRelease  Connection failed [IP: <IP do proxy> 8080] (o mesmo para noble-updates, noble-backports e noble-security)

**Resposta:** o apt do servidor usa um proxy (porta 8080) e não consegue ligar-se a ele: o `apt-get update` só avisa (`W:`), o upgrade continua com as listas antigas e pode terminar "OK" sem atualizar nada. A página da execução passa a mostrar a caixa **🌐 Repositórios inacessíveis** (apt `Failed to fetch`/`Could not connect`, dnf `Curl error`/`Failed to download metadata`): o proxy ou repositório e a porta, os repositórios afetados e os comandos para verificar (configuração do proxy no apt/dnf, teste da porta, `curl -x` pelo proxy, `apt-get update`/`dnf makecache`).

## 110. Módulo Contratos: contratos, renovações e fluxos pelo CCP

**Pergunta:**
> preciso de um novo modulo de gestão de contratos, basicamente preciso de um sistema que me permita ter todos os contratos, renovações que podem ser feitas anualmente, 1 ano de validade, 3 anos, pago logo no 1º ano, ou plurianual, primeiro temos a identidade contrato, que deve ter uma descrição, um titulo, que deve ser criado apenas uma vez, podendo ser necessário em alguns casos colocar um parceiro, que pode ser outra identidade, depois temos outra identidade que é a renovação, que fica associada a identidade contrato e parceiro, temos ainda mais uma identidade que é a empresa que vende o produto ou cria que fica associada ao contrato. No contrato que é criado uma unica vez temos também a validade, 1 ano , 3 anos ou outro, e podemos colocar apenas as datas por referencia tipo 1 de janeiro a 31 de dezmebro sem anos, depois nas renovações é que é colocado os anos. Temos também quem é o responsavel , tipo a repartição e sessão, podemos criar isso nas definições, podemos associar um utilizador da plataforma. em cada renovação temos tb os valores sem iva e depois com iva , sendo o iva calculado de forma automatica, arredondado, essa opção pode ser sugestão, podemos também definir se é o contrato é nacional, europeio ou extra comunitário, sendo que as ultiams duas opções, o valor não inlcui IVA. Na empresa e parceiros podemos colocar informação de quem é a responsavel ou contactos, telefone, nome, email, NIF da empresa, nome da empresa/parceiros, codigo SIG que é usado. depois nas renovações temos o NPD que é criado todos os anos. em cada processo de renovação pode: ser um processo simples, de acordo com o CCP até um valor não obriga a fazer inicio de procedimento, ajdudicação. pode ser ajusto direto, por competencia, por ser concurso publico, pode ser concurso classificado, sendo que num ou noutro temos que enviar o convite a pelo menos 3 empresas de acordo com o CCP. […] nas definições devemos ter a opção de fazer update das regras de negocio do modulo, por exemplo agora para ir ao parecer previo (eavalia) é a partir dos 75 mil euros sem IVA, mas antes era 20 mil euros, para ir ao jurista é a partir dos 130 mil euros. No contrato temos de ter o gestor de contrato, que é a pessoa reponsavel pela assinatura […]. O Fluxo de um processo de renovação é: 1 pedir cotação […]; 2 […] acima de 75 mil euros, é necessário o parecer previo da ARTE; […] FPP, onde é gerado o NPD; Iniciar o inicio de procedimento; ConsultaAQ; Adjudicação; Documentos de habilitação; Se for contrato mais do que um ano ou pelo valor, fazer um contrato; fatura, certificação […]. Quero é que seja possivel alterar ou melhorar os fluxos e o proprio mecanismo. Também devemos ter como uma das subabas um calendário anual com todas as renovações, depois também uma subaba home, onde temos um dashboard […] avisos, nos avisos também ser notificado pelo sistema de notificação do portal e também enviar um email ao reponsavel ou pessoas que definirmos nas definições […]. Pode haver contratos por secção, que podemos basear nas equipas de tarefas […] por exemplo temos os SABDSA […], que faz parte da RTI […], isto pode ser feito tudo por um diagrama simples onde criamos esses objetcos, Repartição, Secção […]. Podemos ter uma area subaba, com os links do eavalia, CCP, onde está as leis, sempre que sair uma nova alteração ao CCP, despacho ou algum assim, sermos avisados e na subaba aparecer como novidades. A criação de regras deve ser dinamico e facil de fazer, tipo como diagrama ou fluxograma […].

**Resposta:** novo módulo **Contratos** (`app/contratos.py`, `app/modules/contratos/`, tabelas `ct_*`), desligado por omissão.

| Pedido | Implementação |
|---|---|
| Contrato (uma vez) | Título, descrição, objeto, empresa, parceiro opcional, validade (1 ano, 3 anos, outra), datas de referência sem ano (dia/mês), pagamento (anual, pago no 1.º ano, plurianual), âmbito, unidade, responsável, **gestor do contrato**, fluxo e procedimento habituais |
| Renovação | Ano (datas calculadas), NPD, parceiro da renovação, valor sem IVA, **IVA automático** (taxa e arredondamento nos parâmetros; sugestão editável; europeu/extracomunitário sem IVA), encargos por ano, procedimento **sugerido pelo valor**, passos do fluxo; aviso do art. 113.º (mesma empresa nos últimos 3 anos) |
| Empresas e parceiros | NIF, código SIG, telefone, email, morada, responsáveis / contactos |
| Fluxos | Editor em **diagrama**: passos com condição ◆ (valor, duração, procedimento, âmbito… comparados com valores ou parâmetros), arrastar, inserir, biblioteca de passos do CCP, **Testar** com um caso. Fluxos "Aquisição TIC (CCP completo)" (cotação → ARTE ≥ limiar → jurista ≥ limiar → FPP/NPD → início de procedimento → Consulta AQ → convites → adjudicação → habilitação → contrato escrito se > 12 meses ou pelo valor → fatura) e "Simples (pelo valor)". Na renovação os passos não aplicáveis ficam com o motivo; reavaliados quando os valores mudam |
| Regras de negócio | Parâmetros com valor, base legal, início de vigência e histórico (ARTE 75 000 € — antes 20 000 €; jurista 130 000 €; limiares do DL 177/2026: ajuste direto < 75 000 €, consulta prévia < 130 000 €, empreitadas 150 000 € / 1 000 000 €; consulta prévia: 3 convidados) e procedimentos (ajuste direto simplificado, ajuste direto, consulta prévia, concurso público, concurso limitado, acordo-quadro, classificado, por competência) |
| Organização | Organigrama Direção → Repartição → Secção, com equipa (Tarefas) e/ou utilizadores do portal/AD; quem está na repartição vê as secções; `contratos.admin` vê tudo |
| Home / Calendário | Dashboard (contadores, avisos, processos em aberto, por unidade e procedimento, novidades); calendário anual com as renovações e os prazos dos passos |
| Avisos | Tarefa diária: marcos antes do fim da validade (180/90/60/30 dias), expirado sem renovação e passos atrasados; sininho e email ao responsável, gestor, unidade e emails da área de alerta; evento `contratos.alerta` |
| Legislação | Links (CCP, Diário da República, Portal BASE, ARTE, eAvalia), novidades (à mão ou de fontes RSS/páginas vigiadas por uma tarefa diária, com palavras-chave) e evento `contratos.legislacao` |

Os limiares iniciais vêm do DL 177/2026 e devem ser confirmados no Diário da República; o valor do ajuste direto em regime simplificado (5 000 €) e a base legal do contrato classificado ficam marcados para confirmar.

## 111. Agendamento: falso erro das tarefas dos Contratos, últimas execuções em subaba e um módulo por aba

**Pergunta:**
> no agendamento do contratos quando executa manda um mail com o erro, Novidades da legislação (contratação pública): falhou — 0 fonte(s), 0 novidade(s) (0.0 s, manual (<utilizador>)). Também no agendamento, nas ultimas execuções quero que seja uma subaba. e depois no geral cada modulo seja uma aba ou algum parecido para ser melhor.

**Resposta:**

| Pedido | Implementação |
|---|---|
| Email "falhou" | As duas tarefas do módulo Contratos devolviam o estado `ok`, que o agendamento não conhece (espera `sucesso`, `aviso` ou `erro`) e trata como falha. Passam a devolver `sucesso`; "Novidades da legislação" sem fontes diz "Sem fontes ativas… nada a verificar" (sucesso), com algumas fontes em erro dá `aviso` e com todas em erro `erro` |
| Últimas execuções | Nova subaba (Geral · **Últimas execuções** · Eventos): as 100 mais recentes com módulo, tarefa, origem, estado, duração e resultado. Em Geral fica um resumo das 5 últimas com "Ver todas" |
| Um módulo por aba | Em Geral as tarefas aparecem numa aba por módulo (Portal, Oracle, SMTP, Clientes, Tarefas, Certificados, Contratos…), com ativas/total e um ponto vermelho quando alguma falhou na última execução; o "▶ Agora" volta à mesma aba |

## 112. Módulo Licenças: validade, quantidades, servidores e contrato

**Pergunta:**
> quero um novo modulo, nome licenças, onde podemos colocar as licenças, podem estar relacionadas com algum contrato, onde devemos colocar as datas de validade, descrição, podemos incluir o hostname do servidor, quantidades

**Resposta:** novo módulo **Licenças** (`app/licencas.py`, `app/modules/licencas/`, tabelas `lic_*`), desligado por omissão.

| Pedido | Implementação |
|---|---|
| Licenças | Nome, descrição, fabricante, versão/edição, tipo (perpétua, subscrição, suporte, por período, OEM), referência (n.º de licença / CSI), responsável, estado (ativa / terminada), notas |
| Datas de validade | Início, fim da validade (vazio = perpétua) e fim do suporte/manutenção; dias que faltam a amarelo/vermelho; filtros "a expirar" e "expiradas" |
| Quantidades | Quantidade comprada numa métrica (utilizadores, NUP, processadores, cores, servidores…); soma do que está instalado nos servidores, livres ou **excedida** |
| Hostname do servidor | Vários servidores por licença, cada um com a quantidade e notas; sugestões dos hostnames já usados e dos clientes; aba **Por servidor** |
| Relacionadas com um contrato | Contrato opcional (módulo Contratos ativo); a página do contrato mostra as licenças ligadas e permite criar uma |
| Avisos | Tarefa diária "Avisos de validade das licenças" (08:30): marcos 90/60/30/7 dias e fim (validade e suporte), sininho e email ao responsável e aos emails das Definições, evento `licencas.validade`; estado `aviso` se houver licenças excedidas |

## 113. Licenças: alertas e calendário; Contratos: centro de custos e estimativa

**Pergunta:**
> nas licenças pode haver alerta por email quando a licença estiver acabar e tambem o sistema interno de notificação, quando é que deve avisar , nas definições, o custo fica associado ao contrato, podendo haver um centro de custos no modulo de contrato, onde podemos ver por ano o custo de todos os processos, sem IVA e com IVA,, ver a diferença do ano anterior, podendo ver uma renovação e ver o historico de custo e fazer a estimativa de aumento (%). Podemos ter um calendario nas licenças para vermos as licenças que vão acabar, podendo ficar noutro subaba do modulo de licenças.

**Resposta:**

| Pedido | Implementação |
|---|---|
| Alertas das licenças (email e notificação) | Já existiam (tarefa diária "Avisos de validade das licenças"): Licenças → Definições define quando avisar (marcos em dias antes do fim e no fim), se avisa também do fim do suporte, quem recebe e como (email e/ou sininho). Nova lista **Próximos avisos** com a data de cada aviso |
| Calendário nas licenças | Nova subaba **Calendário**: ano inteiro, um quadro por mês com as licenças (validade ou suporte) que terminam, com a cor da situação |
| Custo no contrato | A licença não tem custo próprio: mostra o custo do contrato ligado (ano, variação, estimativa) |
| Centro de custos | Nova subaba **Contratos → Custos**: custo por ano de todos os processos, sem e com IVA, diferença e variação face ao ano anterior, por centro de custo (campo novo no contrato), por unidade e por contrato; % de aumento estimado (padrão 3 %, alterável) |
| Histórico de custo e estimativa | Na ficha do contrato e na página da renovação: custo por ano, diferença, variação, variação média e estimativa do ano seguinte com a % escrita (cálculo imediato) |

---

## 114. Módulo Migração PHP-FPM

**Pergunta:**
> Este script (migrate-php-fpm) pode ser feito através do portal oracle, onde temos outro módulo migrate mod_php to
> php-fpm, com as mesmas funcionalidades que o script tem, mas tudo feito via portal através do agente do portal, onde
> depois podemos ver as dependências e tudo.

**Resposta:** novo módulo **Migração PHP-FPM** (`app/phpfpm.py`, `app/modules/phpfpm/`), desligado por omissão, e o
agente cliente **1.10.0** com o comando `phpfpm`.

| Pedido | Implementação |
|---|---|
| Mesmas funcionalidades do script | O agente corre o próprio `migrate-php-fpm.sh` (cópia em `agente-cliente/`) sem perguntas (`-y`): analisar, simular, validar, migrar, reload, php.ini/extensões, marcar não usados e desativar o mod_php |
| Via portal, pelo agente | Pedido ao agente (Clientes → pedidos), que descarrega o script e o env (`POST /clientes/agente/api/phpfpm/<id>`, com SHA-256), envia o output em direto e o resultado em JSON |
| Ver as dependências e tudo | Servidor → Resumo: dependências (php-fpm da mesma versão do PHP, pacote nos repositórios, módulos, MPM, php.ini, extensões, Oracle/envvars…) e as listas automático / decisão / intervenção humana; VirtualHosts com as diretivas |
| Decisões | Aba Decisões (por vhost e predefinições) e aba Ficheiro env (texto) — é o env que o agente usa |
| Segurança | Ler/analisar/simular sempre; alterar só com `--gerir-phpfpm` no agente e a permissão `phpfpm.migrar` |

Outros: o portal aceita até 200 linhas de output por envio do agente (antes 50; o agente envia lotes de 50).

## 115. Menus Infraestrutura e Gestão, clientes de produção e de laboratório, suporte e ajuste direto técnico

**Pergunta:**
> Aqui os módulos licenças e contratos e tarefas podiam ficar num menu de gestão, para começar a organizar os módulos e
> as funcionalidades, como podemos ter o gitlab, clientes, oracle, podemos colocar no menu infraestrutura, onde podemos
> ter isso tudo. Podemos no módulo clientes ter os servidores de lab e de produção, para melhor organização. Nos
> contratos, também podemos no campo objeto, aquisição de bens, mas também podemos ter renovação de suporte apenas. No
> ajuste direto, podemos ter por competência técnica, porque o software é proprietário daquela empresa.

**Resposta:**

| Pedido | Implementação |
|---|---|
| Menu Gestão | **Gestão** → Tarefas, Contratos, Licenças |
| Menu Infraestrutura | **Infraestrutura** → Oracle, Clientes, GitLab, Certificados, Migração PHP-FPM. Sistema, Segurança e Firewall (o servidor do portal) continuam no menu principal |
| Como funciona | Campo `grupo` no `Modulo` e `GRUPOS` em `app/modulos.py`; `modulos.menu_agrupado()`; menu com clique/teclado, posição fixa (o menu principal tem deslocamento horizontal em ecrãs estreitos); só módulos ativos e com acesso; um grupo com um só módulo mostra o módulo diretamente |
| Clientes de laboratório e de produção | Coluna `clientes.ambiente` (`producao` / `laboratorio`; os existentes ficam em produção). Escolhe-se em Configuração → Clientes → ✎ Editar; o painel Clientes separa as duas secções, com filtro por ambiente; a etiqueta aparece também na lista de Configuração → Clientes e na página do cliente |
| Objeto: renovação de suporte | Novo objeto "Renovação de suporte (apenas)" (usa os limiares de bens e serviços) |
| Ajuste direto por competência técnica | Novo procedimento `ad_tecnico` "Ajuste direto — competência técnica / software proprietário" (CCP, art. 24.º, n.º 1, al. e), ii) e iii): motivos técnicos / direitos exclusivos), sem limite de valor e fora da sugestão pelo valor e do aviso do art. 113.º. Passo novo "Fundamentação da exclusividade" no fluxo padrão (só quando o procedimento é este), também na biblioteca do editor. Nas instalações existentes, o procedimento e o passo são acrescentados uma vez (setting `contratos_ad_tecnico`) |

A base legal do ajuste direto técnico deve ser confirmada pelo jurista (o n.º 5 do art. 24.º exige que não haja alternativa razoável).


## 116. Contratos: Definições em subabas

**Pergunta:**
> podes nos contratos, definições, colocar cada um numa subaba, Regras de negócio (parâmetros), Procedimentos e Alertas.

**Resposta:** Contratos → Definições passa a ter as subabas **Regras de negócio (parâmetros)** · **Procedimentos** · **Alertas** · Fluxos de renovação · Organização (`?aba=parametros|procedimentos|alertas`); ao guardar volta à mesma subaba. Os marcos dos avisos (180, 90, 60, 30 dias antes do fim da validade) ficam na subaba Alertas.

## 117. Contratos: contadores da Home abrem listas filtradas

**Pergunta:**
> quando tem nos contraos a expirar, eu clico e o url muda para contratos/home#avisos, mas não aparece nada

**Resposta:** Na Home do Contratos, o contador **A expirar / expirados** abre a lista de contratos filtrada (`/contratos/contratos?aviso=expirar`), ordenada pelos dias que faltam e com o aviso em cada linha; **Passos atrasados** abre as renovações de todos os anos só com passos fora de prazo (`?ano=todos&atrasados=1`), indicando o passo atrasado. Uma faixa no topo indica o filtro, com ligação "Ver todos". A Home passa a contar sempre os passos atrasados, mesmo com o email desses avisos desligado em Definições → Alertas.

## 118. Contratos: mostrar o parceiro quando o contrato não tem empresa

**Pergunta:**
> nos avisos apenas mostra a empresa e reponsavel, contudo se o contrato for pelo parceiro não parece, deve verificar, se o campo empresa tiver sem nada ou sem referencia devia mostrar o parceiro.

**Resposta:** Quando o contrato não tem empresa (campo vazio ou empresa que já não existe), os avisos da Home, o email dos alertas, a lista de renovações, o calendário e os custos mostram o parceiro, com a indicação "(parceiro)". Nas renovações vale o parceiro da própria renovação, se tiver um; senão, o do contrato.

## 119. Contratos: ficha técnica (especificações) e PDF para o eAvalia

**Pergunta:**
> preciso no modulo de contratos, ter associado aos contratos uma ficha técnica, onde podemos colocar ou não caso seja necessário as especificações tecnicas  , que depois podemos gerar o pdf para colocar junto da plataforma eavalia, um exemplo na imagem, o titulo pode ser com base no titulo do contrato por defeito ou podemos alterar na altura do export, podemos editar os dados antes de exportar o pdf

**Resposta:** Cada contrato pode ter uma **ficha técnica** (opcional, botão "📄 Ficha técnica" na página do contrato; tabela `ct_fichas`): título ("Especificações técnicas"), subtítulo (por omissão o título do contrato), tabela **Descrição / Qtd** (acrescentar, ordenar, remover e "Colar linhas…" do Excel/Word) e texto livre por baixo. **Gerar PDF** cria um PDF A4 como o exemplo (título a azul, subtítulo em versaletes, cabeçalho da tabela a verde) com o que está no formulário, por isso pode-se alterar o título ou as linhas só para o export sem guardar; **Guardar** fica para a próxima vez. Pacote `fpdf2` no requirements.txt e fonte Carlito no Dockerfile (com Liberation/DejaVu/Helvetica como alternativa).

## 120. Contratos: importar a ficha técnica de um PDF e ficha dinâmica (colunas e secções)

**Pergunta:**
> podemos também em alguns casos importar uma ficha técnica em pdf, em que vai ler os documentos, pode antes de guardar os dados confirmar que dados vão ser importados, a ideia é ser dinamico, pode ser uma ficha técnica especifica

**Resposta:** A ficha técnica passa a ser **dinâmica**: colunas à escolha (por omissão Descrição / Qtd; ex. Produto / Quant. / Customer Support Identifier / Métrica) e linhas agrupadas em **secções** com título e período (ex. um contrato de suporte por secção, "De 1 de maio de 2026 a 30 de abril de 2027"). O PDF gerado segue o modelo: tabela de cabeçalho a verde e uma tabela por secção com o título e o período a verde. **⬆ Importar PDF…** lê uma ficha existente (título acima da primeira tabela, colunas da primeira linha, cada tabela ou linha de células unidas = secção, texto depois das tabelas = especificações) e mostra tudo no editor com o aviso "Ainda não foram guardados", para confirmar e corrigir antes de **Guardar**. Fichas antigas (Descrição / Qtd) continuam a abrir. Pacote `pdfplumber` no requirements.txt. Corrigido também o guardar de uma ficha que já existia.

## 121. Contratos: pré-visualização da ficha técnica

**Pergunta:**
> para além de pdf podiamos ter um preview para ver como vai ficar.

**Resposta:** Na ficha técnica há o botão **👁 Pré-visualizar**, que mostra na própria página, por baixo do formulário, o PDF exatamente como vai sair (o mesmo gerador do "Gerar PDF", com o que está no formulário, sem guardar). Enquanto a pré-visualização está aberta, atualiza sozinha cerca de um segundo depois de cada alteração (título, colunas, secções, linhas ou texto); se a ficha estiver vazia, mostra o motivo.

## 122. Licenças: grupos

**Pergunta:**
> no modulo de licenças , podemos ter nas definições a opção grupo, onde podemos criar um grupo que depois associamos a uma licença, para ser mais facil agrupar

**Resposta:** Licenças → Definições tem a secção **Grupos** (nome, descrição, cor e ordem; editar e apagar — as licenças de um grupo apagado ficam sem grupo). Na licença escolhe-se o grupo (campo "Grupo"). A lista de licenças aparece agrupada por grupo, pela ordem definida e com "Sem grupo" no fim ("Ver sem grupos" volta à lista simples), e tem o filtro por grupo ou "(sem grupo)". O grupo aparece também na ficha da licença e em Por servidor. Tabela nova `lic_grupos` (nos backups) e coluna `lic_licencas.grupo_id`.

## 123. Licenças: grupos como subabas

**Pergunta:**
> no modulo licenças, podemos ter os grupos como tab, podemos ter a tab geral com todas as licenças e divididas por grupo e depois as restantes tab relacionadas com os grupos

**Resposta:** a aba Licenças passa a ter subabas: **Geral** (todas as licenças, divididas por grupo, com "Ver sem grupos") e uma subaba por grupo, pela ordem e com a cor definidas nas Definições (e "Sem grupo" quando há licenças sem grupo), cada uma com o n.º de licenças. Numa subaba de grupo os contadores e a lista são só desse grupo, os filtros (estado, contrato, procura) mantêm-se dentro do grupo e "+ Nova licença" já vem com o grupo escolhido. O filtro por grupo da lista deu lugar às subabas.

## 124. Licenças: subabas por grupo também em Por servidor

**Pergunta:**
> no modulo licenças, na aba servidor podemos também ter as tab por grupo e geral

**Resposta:** a aba **Por servidor** tem as mesmas subabas da lista: **Geral** (todos os servidores e as suas licenças) e uma por grupo (e "Sem grupo"), que mostra só os servidores com licenças desse grupo e, em cada um, só essas licenças. Cada subaba indica quantos servidores tem; a procura funciona dentro da subaba. As subabas ficaram num modelo comum (`_grupos_tabs.html`) usado pelas duas abas.

## 125. Agente: erro do token ao instalar

**Pergunta:**
> ao tentar instalar o agente numa vm com este comando, sudo bash /tmp/setup-agente.sh --portal https://<portal> --id <ID> --token "-<TOKEN>" --utilizador <utilizador> --grupo "oracle" agente-portal configurar: error: argument --token: expected one argument

**Resposta:** o token desse cliente começa por `-` e o `agente-portal configurar` lia-o como outra opção (as aspas não ajudam: a shell retira-as). Corrigido em três sítios: o `setup.sh` passa `--token=<TOKEN>`; o agente **1.10.1** aceita também `configurar --token -<TOKEN>`; e o portal deixa de gerar tokens começados por `-`. Os tokens existentes continuam válidos. Depois de atualizar o portal, descarregar de novo o `setup-agente.sh` e repetir o comando.

## 126. Migração PHP-FPM: aviso do php.ini com valores iguais e copiar o php.ini

**Pergunta:**
> mas isto é igual no php tool, servidor php.ini 7 diretiva(s) diferentes entre apache2/php.ini e fpm/php.ini (date.timezone: Europe/Lisbon → Europe/Lisbon; default_charset: iso-8859-15 → iso-8859-15; extension: oci8.so → ): o php-fpm usa o fpm/php.ini — copiar (opção 5) ou ajustar

**Resposta:** a análise comparava as linhas tal como estão escritas, por isso aspas, espaços no fim ou comentários contavam como diferença. O script **1.3.0** compara os valores como o PHP os lê (sem aspas, espaços nem comentários; `On` = `1`, `Off` = `0`; `oci8.so` = `oci8`) e também mostra as diretivas que só existem no `fpm/php.ini`. As extensões que o `apache2/php.ini` carrega e o php-fpm não (nem no `php.ini` nem no `conf.d`) têm um aviso próprio. No portal, o Resumo mostra a lista completa das diferenças e o botão **Copiar php.ini** (com confirmação, cópia `php.ini.bak-<data>`, validação do php-fpm e reposição se houver erro; depois é preciso **Reload**); os avisos indicam o nome da ação em vez da "opção 5", que só existe no menu do script. Valores de passwords não são mostrados. Um reload ou uma cópia que falhe passa a aparecer como erro na execução. Não é preciso atualizar o agente: o portal envia o script em cada operação.

## 127. Migração PHP-FPM: explicações e passos junto dos avisos

**Pergunta:**
> isto quer dizer o quê? servidor LD_LIBRARY_PATH (Oracle/oci8) o env[] do pool não chega para o php-fpm carregar o oci8: criar /etc/ld.so.conf.d/oracle.conf + ldconfig, ou Environment= num override systemd do php8.3-fpm [...] mas estas dicas ou sugestões deviam ser indicadas no módulo ou no portal [...] eu já alterei mas continua a aparecer no portal

**Resposta:** cada aviso da análise tem **O que significa e como resolver** (no Resumo e nos VirtualHosts): o que é, o que acontece se não for resolvido e os passos, com os comandos preenchidos com os valores desse servidor e botão Copiar (`app/phpfpm_ajuda.py`). O aviso do Oracle aparecia sempre que o `envvars` do Apache tinha `LD_LIBRARY_PATH`, mesmo com tudo certo; o script **1.4.0** verifica se o php-fpm encontra mesmo a `libclntsh.so` e só avisa se houver problema, a dizer qual (por exemplo, um `oracle.conf` que aponta para um cliente antigo que já não está no servidor). Os avisos são da última análise: depois de corrigir é preciso **Analisar** outra vez. Não é preciso atualizar o agente.

## 128. Migração PHP-FPM: páginas mais fáceis de ler e pool dos sites já migrados

**Pergunta:**
> podia estar mais bem, com um layout mais fácil de perceber, pela imagem dos virtualhosts, já estão com php-fpm, mas não aparece nada na coluna POOL

**Resposta:** a análise só preenchia o pool dos sites por migrar. O script **1.5.0** lê o `SetHandler` (ou `ProxyPassMatch`) de cada site e procura o pool que atende esse socket ou porta nos `pool.d` de todas as versões do PHP; se nenhum atender, ou se o pool não estiver a correr, há um aviso com os passos. Em **VirtualHosts** há filtros (já em php-fpm, por migrar, com avisos) e procura, o pool com o socket e se é partilhado, e a linha de detalhes só aparece quando tem conteúdo. Em **Decisões**, as opções têm nomes simples e uma explicação e estão agrupadas pela ação a que se aplicam (o nome `AUTO_*` aparece ao passar o rato), e os sites já em php-fpm deixam de aparecer. Os botões estão separados em "Ver e testar" e "Alterar o servidor". Depois de atualizar o portal é preciso **Analisar** para ver os pools; não é preciso atualizar o agente.
