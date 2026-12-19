# Conversa: tesla-key (Tesla Fleet API no Synology)

Chat de 12 de novembro de 2026. As perguntas estão como foram escritas; as respostas estão resumidas, mas
mantêm os comandos e as conclusões. Os ficheiros finais estão nesta pasta.

---

## 1. Custo da API da Tesla

**Pergunta:**
> consigo aceder ao meu tesla pela api da tesla, tem algum custo

**Resposta:**
Sim, pela Fleet API (developer.tesla.com), em modelo pay-per-use com crédito mensal de 10 $ por conta.

| Item | Preço |
|---|---|
| Streaming signals | 150 000 por 1 $ |
| Comandos | 1 000 por 1 $ |
| APIs de energia | Grátis |
| Crédito mensal | 10 $ |

---

## 2. Mensalidade

**Pergunta:**
> mas tenho que pagar alguma mensalidade?

**Resposta:**
Não. Só se paga o que passar dos 10 $/mês. Serviços de terceiros (Teslemetry, Teslascope, MyTeslamate) é que
têm mensalidade própria.

---

## 3. Passos gerais

**Pergunta:**
> que passos preciso de fazer

**Resposta:**
Par de chaves EC (prime256v1) → publicar a pública em `/.well-known/appspecific/com.tesla.3p.public-key.pem`
→ criar a app no portal → registo de partner (região EU) → OAuth → emparelhar a chave virtual no carro →
`tesla-http-proxy` para comandos assinados → testar `/api/1/vehicles`.

---

## 4. Synology e domínio

**Perguntas:**
> e se tiver um synology.
> eu tenho o dominio do ddns <dominio>
> neste caso vou criar o tesla.<dominio>

**Resposta:**
- Alias `tesla` no DDNS, certificado Let's Encrypt no DSM (porta 80 aberta), porta 443 para o NAS.
- O domínio `tesla.<dominio>` tem de ser igual na app, no registo de partner e no link
  `https://tesla.com/_ak/tesla.<dominio>`.

---

## 5. Contentor para a chave

**Perguntas:**
> posso criar um container para guardar essa chave associado depois no DSM o tesla.<dominio> a uma porta especifica
> quero o docker-compose com sessão ssh com import de uma chave publica no autorikey, como já fiz com outros exemplos, pode ser a imagem ubuntu 26.04
> eu queria outro utilizador para entrar como ssh, por exemplo <utilizador>

**Resposta:**
Contentor Ubuntu 26.04 com nginx (porta 8088) e SSH (porta 2223, utilizador `<utilizador>`, só chave). O Proxy
Reverso do DSM liga `HTTPS tesla.<dominio>:443` → `HTTP localhost:8088`. A Tesla lê sempre na 443;
a porta específica é só interna.

---

## 6. Gerar a chave dentro do contentor

**Pergunta:**
> mas depois lá dentro gero a public key para a api da tesla?

**Resposta:**
Sim, na home (nunca em `/var/www/html`):
```bash
mkdir -p ~/tesla && cd ~/tesla
openssl ecparam -name prime256v1 -genkey -noout -out private-key.pem
openssl ec -in private-key.pem -pubout -out public-key.pem
cp public-key.pem /var/www/html/.well-known/appspecific/com.tesla.3p.public-key.pem
```
A privada sai logo do contentor (a home não tem volume) e vai para o `tesla-http-proxy`. Não regenerar
depois de emparelhar.

---

## 7. Erro de permissões da host key

**Pergunta:**
> ao arrancar dá este erro, Permissions 0755 for '/etc/ssh/keys/ssh_host_ed25519_key' are too open.

**Resposta:**
As ACLs dos volumes do Synology forçam 0755. O `entrypoint.sh` passou a copiar a host key do volume para
`/etc/ssh/ssh_host_ed25519_key` com `600 root:root`, e o `sshd` usa essa cópia. Rebuild:
```bash
sudo docker compose down
sudo docker compose up -d --build
```

---

## 8. Sudo no utilizador SSH

**Pergunta:**
> no container não tenho sudo no <utilizador>

**Resposta:**
O `Dockerfile` passou a instalar o `sudo` e a criar `/etc/sudoers.d/<utilizador>` com `NOPASSWD:ALL`. É preciso
rebuild (`docker compose up -d --build`). O utilizador define-se em `SSH_USER` no `docker-compose.yml`.

---

## 9. Templates

**Pergunta:**
> podes gerar isto para colocar no container como template

**Resposta:**
- `.env.example` → `.env`: utilizador SSH, UID e portas, usados pelo `docker-compose.yml`.
- `tesla/tesla.env.example` → `tesla/tesla.env`: domínio, client id/secret e região, montado em `/opt/tesla`.
- `tesla-setup.sh`, instalado como `/usr/local/bin/tesla-setup`, com os passos `chaves`, `verificar`,
  `partner`, `url`, `token`, `emparelhar`, `veiculos`, `refresh` e `estado`. A imagem passou a ter `curl` e `jq`.

---

## 10. Gateway para outro projeto

**Perguntas:**
> eu não quero usar agora este container, apenas para validar, o que quero agora é ir buscar dados do meu tesla para outro projeto
> ou posso usar este container e o outro projeto pede a este os pedidos tipo proxy?
> o outro projeto está na porta interna 8020 e o tesla-key está na 8088 ... já coloquei ambos container na mesma network do docker

**Resposta:**
O `tesla-key` passou a ter um gateway (Flask + Gunicorn) na porta 8000, só na rede Docker, sem publish.
Guarda os segredos e os tokens, renova o access token (e o refresh token rodado), faz cache do
`vehicle_data` e exige `X-API-Key`. O portal chama `http://tesla-key:8000/api/...`. As portas 8088/8020 são
as do anfitrião; dentro da rede Docker usam-se o nome do contentor e a porta interna.

---

## 11. Vários clientes, portal admin e Status API

**Pergunta:**
> para facilitar, pode ser adicionado mais clientes para aceder ao tesla-key, sempre interno, queria também que o setup permita configurar isso e fazer a gestão, mas também podia ter um pequeno portal web simples onde possa ver o estado do gateway, pode ter um login simples, que é definido no script setup, permite gerir o gateway, ter logs de atividade e erros ou warnings e também permitir no futuro ativar uma API, ou seja eu apartir de outro portal conseguir ter informação do gateway apensa, podendo para esse caso gerar um token para criar mais segurança entre o gateway e o outro

**Resposta:**
- Clientes com chave própria (`X-API-Key`), guardada em hash em `/opt/tesla/gateway.db` (SQLite), mostrada só
  na criação; ativar/desativar, nova chave e apagar.
- `tesla-setup admin | cliente ... | status-api ... | definicao | logs | logs-limpar | resumo`.
- Portal admin (Flask, porta 8001 → `ADMIN_PORT` 8089, só LAN): Estado, Clientes, Logs, Definições, com login,
  sessão de 8 h e CSRF.
- Logs INFO/WARNING/ERROR de pedidos, autenticação, renovação de token, erros da Tesla e ações de admin, com
  retenção configurável.
- Status API `/status/v1/` (health, resumo, clientes, logs) desativada por omissão, com token Bearer próprio
  que se pode regenerar; não dá acesso aos dados do carro.
- `TESLA_GATEWAY_API_KEY` do `.env` deixou de existir (substituída pelos clientes).

---

## 12. Instalação da nova versão: problemas e correções

**Perguntas (resumo):**
> ao fazer login com o meu user dá erro, por ssh No supported authentication methods available (server sent: publickey)
> não tinha colocado a minha chave publica no auto
> mas onde está o setup
> não consigo aceder via web
> ... sqlite3.OperationalError: attempt to write a readonly database

**Respostas:**
| Problema | Causa | Correção |
|---|---|---|
| SSH recusado | `ssh/authorized_keys` só com o comentário do projeto | Colar a chave pública e `docker restart tesla-key` |
| `tesla-setup` não encontrado | Procurado no NAS | Só existe dentro do contentor (SSH ou `docker exec -u <utilizador>`) |
| Portal admin sem resposta | `gateway.db`, `keys/` e `tokens.json` criados como `root`; `tesla.env` com o UID do NAS (1026) diferente do contentor (1001) | `SSH_UID=1026` no `.env`, `chown -R <utilizador>:users tesla`, rebuild |
| Continuava sem resposta | `entrypoint.sh` antigo no NAS (sem o arranque do `gunicorn`) | `entrypoint.sh` novo e `docker compose up -d --build --force-recreate` |

O `entrypoint.sh` passou a fazer `cd /opt/gateway` antes de arrancar o `gunicorn`. O README ganhou as secções
"Atualizar para uma nova versão" e "Resolução de problemas".

---

## 13. Referência da API para outros projetos

**Pergunta:**
> estou a comunicar com o tesla-key e dá este erro, Teste ao gateway: o gateway não tem este recurso (404) ... deve ser os endpoints, ele não sabe o que esperar

**Resposta:**
O 404 vinha de um caminho que o gateway não tem (a Status API estava desativada). Foram criados `API.md` e
`openapi.yaml` com os endpoints, headers, parâmetros, exemplos de resposta, unidades, códigos de erro e boas
práticas, para entregar a quem desenvolve o cliente. A chave do cliente (`tk_`, dados do carro) e o token da
Status API (`ts_`, estado do gateway) são credenciais diferentes.

---

## 14. Localização e imagem do carro

**Pergunta:**
> preciso de acrescentar no tesla-key a opção de localização do tesla neste caso, tb é possivel fornecer a imagem do carro, ou seja a imagem do tesla m3, não das camaras

**Resposta:**
- `GET /api/vehicles/<vin>/location`: latitude, longitude, direção, velocidade em km/h, mudança, hora do GPS
  e link OpenStreetMap. Requer o scope `vehicle_location` na aplicação Tesla e um novo OAuth
  (`tesla-setup url` + `tesla-setup token`). Sem coordenadas devolve 403.
- `GET /api/vehicles/<vin>/image`: render do configurador Tesla (compositor `static-assets.tesla.com`) com a
  cor e as jantes do carro, guardado em `tesla/imagens/`. Vistas `STUD_3QTR`, `STUD_SIDE`, `STUD_REAR`,
  `STUD_FRONT`, `STUD_SEAT`; `?formato=url` devolve só o URL. Códigos exatos em `TESLA_IMAGE_OPTIONS`
  (copiados da imagem do carro na conta tesla.com, sem `$`); sem eles, aproximação pela cor e jantes do
  `vehicle_config`.
- `TESLA_SCOPES` passou a incluir `vehicle_location`; `API.md` e `openapi.yaml` atualizados.

---

## 15. Permissões por cliente

**Pergunta:**
> podemos selecionar o que quero colocar na api para dar ao cliente, até podemos associar por cliente ou seja por token, assim alguns clientes podem ter acesso a tudo e outros a menos coisas, isto pode ser feito via web ou então via cli

**Resposta:**
- Permissões por cliente: `veiculos`, `carga`, `clima`, `conducao`, `estado`, `config`, `localizacao`, `imagem`,
  `token`, `acordar`, `fleet`; presets `tudo`, `leitura` (omissão), `basico`, `nenhuma`.
- Endpoint sem permissão → 403 (WARNING nos logs). Em `/data` as secções sem permissão são retiradas do
  pedido à Tesla e indicadas em `seccoes_negadas`.
- `GET /api/me` devolve o nome e as permissões do cliente.
- CLI: `cliente add ... --perm LISTA`, `cliente perm NOME [set|add|rm LISTA]`, `permissoes`.
- Portal admin: preset ao criar e página de permissões por cliente com caixas de seleção.
- Migração automática: clientes existentes ficam com `tudo`.

---

## 16. Atualizar sem copiar ficheiros e códigos da imagem

**Perguntas:**
> O que foi alterado para fazer echo no tesla-key sem ter de colocar lá os ficheiros
> Como funciona TESLA_IMAGE_OPTIONS e podes criar atualizar

**Resposta:**
- `atualizar.sh` + `atualizar.lista`: descarrega do repositório (`UPDATE_URL` no `.env`) os ficheiros do projeto,
  mostra novos/alterados, faz backup em `.backup/<data>/`, rebuild e verifica `/api/health`. Nunca toca em
  `.env`, `ssh/`, `tesla/tesla.env`, chaves, tokens, `gateway.db`, imagens, `hostkeys/` e `html/`. Opções
  `--simular` e `--sem-build`; avisa de variáveis novas nos modelos `.example`.
- `TESLA_IMAGE_OPTIONS`: códigos de opção do compositor Tesla (modelo, pintura, jantes, interior), copiados do
  parâmetro `options=` da imagem do carro na conta tesla.com, sem `$`.

---

## 17. Gestão pelo Portainer

**Perguntas:**
> e se eu não tiver acesso ao nas neste momento, consigo fazer alterações no container?
> mas eu tenho acesso ao container pelo portainer ... como faço isso

**Resposta:**
- Sem acesso ao NAS: clientes, permissões, Status API, logs, token e `tesla.env` geríveis pelo portal admin, por
  SSH no contentor ou pela consola do Portainer (sempre como o utilizador do contentor, nunca root).
- Stack do Portainer a partir do Git: `docker-compose.yml` passou a ter `DATA_DIR` (pasta absoluta dos dados no
  NAS) e `pull_policy: build`; atualização com "Pull and redeploy" e variáveis na interface do Portainer.

---

## 18. Portal para telemóvel, tesla.env, tempos de atualização e consumo

**Pergunta:**
> permitir que a interface web do tesla-key esteja adaptavel para mobile ... ver a informação do que está no tesla.env ... alterar o tempo em que é feito o refrescamento da imagem e de outros dados ... definir o que podemos ir buscar ou o que estamos a ir buscar ... ter uma noção de quantos creditos já foram usados no mês corrente

**Resposta:**
- Portal admin responsivo (menu deslizante, cartões em 2 colunas, tabelas com deslocamento, formulários em coluna).
- Página **Tesla**: ver/editar o `tesla.env` (Client Secret mascarado, só substituído se for escrito um novo),
  scopes com caixas e comparação "pedido" vs "no token atual".
- **Definições**: tempos de cache por tipo (dados, localização, veículos, imagem), secções do `/data` por
  omissão, funcionalidades ativas no gateway (403 para todos quando desligadas), preços e crédito.
- Página **Consumo**: estimativa do mês por tipo, cliente, endpoint e dia, com limites diários; KPI no Estado.
  Os pedidos à Tesla são registados na tabela `consumo` do `gateway.db`.
- CLI: `tesla-setup consumo`, `funcionalidades`, `config` e mais chaves em `definicao`.

---

## 19. Utilizador SSH extra a partir de variáveis

**Pergunta:**
> com o tesla-key a fazer refresh eu preciso de criar um utilizador ... com uma chave publica que pode ser colocada no env do portainer, tem que ter no authorized_keys uma public key que posso tb colocar no env

**Resposta:**
Novo `ssh-utilizadores.sh`, chamado pelo `entrypoint.sh` em cada arranque: cria o utilizador `SSH_EXTRA_USER`
(sem password, marcada `*`), escreve o `authorized_keys` a partir de `SSH_EXTRA_PUBKEY` (várias chaves
separadas por `;`), aplica sudo sem password (`SSH_EXTRA_SUDO=1`), reescreve o `AllowUsers` antes de qualquer
bloco `Match` e valida com `sshd -t`. `SSH_PUBKEY` acrescenta chaves ao utilizador principal. As variáveis
passam pelo `docker-compose.yml`, por isso funcionam no `.env` e na stack do Portainer.

---

## 20. Viagens, mapa de calor, ajuda da API, backups e exportação

**Perguntas:**
> Na viagem, o gateway consegue ir buscar os dados das viagens feitas pelo Tesla?
> Sim podemos optar pela opção a, quero tb que no web admin explique os endpoints ... opção de backup dos dados ... export ... mapa com as zonas onde o Tesla já passou, com filtros, por ano, mês, semana

**Resposta:**
- A Fleet API só dá dados em tempo real; as viagens são registadas pelo gateway (opção A, leituras periódicas).
- `recolha.py` (processo em segundo plano): intervalos por estado (a conduzir / parado / a dormir), limite
  diário, viagens abertas e fechadas pela mudança, distância pelo odómetro, pontos por leitura; backup diário.
- API: `/trips`, `/trips/{id}`, `/positions` (agregado para mapa de calor), filtros `ano|mes|semana|dias|de/ate`,
  permissão `viagens`, `GET /api/endpoints`.
- Portal admin: Viagens (com mapa do percurso, GPX/JSON), Mapa (mapa de calor Leaflet com filtros),
  Dados (backups e exportação CSV/JSON/GPX/GeoJSON), API (ajuda de cada endpoint) e recolha em Definições.
- CLI: `recolha`, `viagens`, `backup`, `backups`, `restaurar`, `exportar`.

---

## 21. Definições com abas, perfis, auditoria, temas e novo ecrã de entrada

**Pergunta:**
> A parte dos logs, dados, pode ser colocado nas definições ... aba com acessos, tendo utilizador e perfil, administrador, leitura apenas ... tabelas dinâmicas em dispositivos móveis ... login com o layout a dizer gateway Tesla API ... temas, mais um tema Tesla ... caixa no meio com um botão entrar ... ser humano para impedir tentativas de entrada bruta ... auditoria com data, ip e username e opção de apagar

**Resposta:**
- Menu reduzido; Definições com abas Geral, Acessos, Logs (Registos/Auditoria), Dados, API (sub-aba por endpoint) e Temas.
- Utilizadores do portal na tabela `utilizadores` com perfis `admin` e `leitura` (migração automática do login
  antigo); o perfil de leitura vê tudo, mas o servidor recusa alterações (e os botões ficam desativados).
- Auditoria (`auditoria`): login, falhas, bloqueios, ações, acessos negados e logout, com data, IP, utilizador e
  navegador; filtros e apagar (selecionados, tudo, antigos); retenção configurável.
- Entrada: caixa "Gateway Tesla API" com botão Entrar, verificação humana (soma), campo-armadilha, tempo mínimo
  e bloqueio por IP após falhas repetidas. Ícone genérico (não usa o logótipo da marca).
- Temas Claro, Escuro e Tesla (minimalista). Tabelas em cartões no telemóvel.
- CLI: `utilizador ...` e `auditoria`.

---

## 22. Filtro por ano, tabelas, temas automáticos, gráfico do consumo e mais API

**Pergunta:**
> nas viagens e mapa quando escolho ano dá este erro, período inválido ... os dados saem da tabela ... manter como o sistema, de dia um tema claro e de noite ... mais escuros ... no cimo do crédito um gráfico com fatias ... na api do gateway ter mais opções, como mostrar o consumo de crédito ... mais um tema alusivo ao Natal

**Resposta:**
- Erro do filtro: ao mudar de "Mês" para "Ano" o valor antigo (`2026-11`) era enviado como ano; o valor passa a
  ser validado por período e, se não servir, usa o atual.
- Tabelas: texto longo quebra dentro das células e dos cartões; tabelas chave/valor empilham no telemóvel.
- Temas Padrão, Tesla (minimalista) e Natal, cada um com versão clara e escura, e modo Como o sistema /
  Pela hora (8h–20h) / Sempre claro / Sempre escuro.
- Consumo: gráficos circulares por tipo de pedido e por cliente, com legenda e valores.
- API: `GET /api/consumo` (permissão `consumo`), `GET /api/me/consumo` (sempre permitido) e `GET /api/recolha`.

---

## 23. Erros da API: só o código para o cliente, motivo nos logs

**Pergunta:**
> caso dê este tipo de erro, do lado do cliente pode dizer apenas o código, mas no lado do gateway, na web admin ter nos logs uma aba para api, onde temos o código e porque desse código

**Resposta:**
- Todas as respostas de erro passam por uma única função: o cliente recebe `{"codigo", "erro", "ref"}` (e
  `"estado": "asleep"` no 408); o motivo (permissão em falta, funcionalidade desligada, chave inválida com o
  prefixo e IP, resposta da Tesla, parâmetro, método, caminho) fica nos logs com o id igual à `ref`.
- Definições → Logs → **API**: resumo por código com o significado, filtros (código, cliente, período, sucessos),
  pesquisa por `ref`, apagar e a opção "Também o motivo" (`"detalhe"`) para desenvolvimento.
- Respostas de erro da Tesla no passthrough também passam a seguir este formato.

---

## 24. Todas as viagens e carregamentos guardados no gateway

**Pergunta:**
> No tesla-key, apenas guarda a ultima viagem, gostava de guardar todas as viagens e carregamentos feitos pelo tesla no gateway ... também quero uma aba com carregamentos

**Resposta:**
- As viagens já ficavam todas guardadas, mas as que aconteciam com o carro a dormir entre leituras (intervalo de
  30 min) não eram vistas. Passam a ser registadas como viagens `inferidas` pela subida do odómetro.
- Carregamentos (tabelas `carregamentos` e `carregamento_pontos`): detetados nas leituras (estado "a carregar",
  leitura a cada 5 min), inferidos pela subida da bateria, e importados do histórico de Superchargers da Tesla
  (1×/dia ou manual, junta-se ao registo existente se as horas coincidirem).
- Portal admin: menu **Carregamentos** (filtros, totais, detalhe com curvas e mapa, importar); viagens inferidas
  identificadas; exportação de carregamentos.
- API: `/charges`, `/charges/{id}` (permissão `carregamentos`); CLI `carregamentos` e `importar-supercharger`.

---

## 25. Página de documentação no gateway

**Pergunta:**
> agora dá outro erro, caminho inexistente: GET /docs (ver GET /api/endpoints)

**Resposta:**
O pedido a `/docs` vinha de um cliente à procura da documentação (como noutras APIs). O gateway passa a servir,
sem chave: `/docs` e `/api/docs` (página HTML com os endpoints), `/openapi.yaml` e `/API.md` (copiados para a
imagem no build) e `/api/endpoints` (JSON).

---

## 26. Importação de Superchargers com 0 resultados

**Pergunta:**
> então porque dá 0 Histórico de Superchargers: 0 novos, 0 associados a carregamentos já registados

**Resposta:**
A mensagem não distinguia "a Tesla não devolveu nada" de "erro" ou de "já importado". A importação passa a:
pedir o histórico por cada VIN conhecido; aceitar as várias formas de resposta (`response.data`, `data`,
`response` em lista); contar recebidas, novas, associadas, já existentes e ignoradas; mostrar o erro da Tesla
quando há; e registar nos logs (origem `recolha`) a resposta quando vem vazia.

---

## 27. Importar o histórico da Tessie antes de cancelar

**Pergunta:**
> eu vou cancelar a subscrição da tessie, eu queria era aproveitar para ir buscar os dados que já tenho lá, tipo juntar aos dados da tesla, e outros dados novos como viagens, saude da bateria

**Resposta:**
Novo módulo `gateway/tessie.py` e importação em Definições → Dados (ou `tesla-setup importar-tessie`):
viagens com percurso, carregamentos, saúde da bateria e paragens. Junta-se aos registos do gateway (completa os
que coincidem, substitui os inferidos), faz backup antes, pode repetir-se e não guarda o token.
Novo menu **Bateria** (autonomia a 100 %, capacidade, degradação, perdas parado), API `/battery-health` e `/idles`
(permissão `bateria`), e 1 medição diária da saúde da bateria pela recolha para continuar sem a Tessie.

---

## 28. Tabela de logs desformatada

**Pergunta:**
> a tabela dos logs está mal formatada conforme a imagem

**Resposta:**
A coluna Pedido não quebrava os URL longos e esticava a tabela para fora do cartão. Pedido e Mensagem passam a
quebrar linha (Pedido com largura máxima), o Cliente/IP não parte, e os URL aparecem descodificados (`%3A` → `:`).
Também nos logs da imagem: "database is locked" (SQLite passa a modo WAL com espera de 30 s); pedidos a
`/docs/openapi.yaml` e `/api/openapi.yaml` (passam a existir, mais `/openapi.json`); e o portal usa `limit` e
`since`, que agora são aceites como `limite` e `de`.

---

## 29. Viagem que começava a meio da autoestrada

**Pergunta:**
> na viagem de 19km, está incompleta, parece que começou no meio da autoestrada.

**Resposta:**
Quando o carro ficava sem rede a meio da viagem (resposta 408), o gateway fechava a viagem e só voltava a ler
30 min depois; a leitura seguinte abria uma viagem nova a partir do meio do caminho. Agora: tolerância de 15 min
(tenta de 2 em 2 min) antes de fechar; viagens fechadas por falha (`fechada_por = falha`) são retomadas se o carro
voltar a aparecer a conduzir em até 90 min; e há o botão "Juntar à viagem anterior" para corrigir as já gravadas.

---

## 30. Começar a viagem no último estacionamento

**Pergunta:**
> neste caso podemos colocar a opção de juntar o caminho para casa por exemplo, ou seja colocar uma referencia ou ir buscar o seu ultimo ponto onde estava estacionado.

**Resposta:**
Novo botão no detalhe da viagem, **Começar no último estacionamento**: usa o fim da última viagem terminada
(estacionada, não por falha) ou o local do último carregamento, o que for mais recente. Acrescenta esse ponto ao
percurso, muda o início e recalcula os km pelo odómetro (e a bateria inicial, se não houve carregamento pelo meio).
Fica registado em `inicio_ref`.

---

## 31. Percurso pelas estradas em vez de retas

**Pergunta:**
> mas quando junto ponto ou o ultimo estacionamento, deve fazer o caminho e não uma reta, senão não fica bem, escolher uma opção que permita fazer isso.

**Resposta:**
Escolhido o OSRM (motor de rotas sobre o OpenStreetMap): servidor público gratuito sem chave por omissão, ou um
OSRM próprio. Novo `gateway/rotas.py`: liga os pontos da viagem pelas estradas (com a direção do carro em cada
ponto, para não encaixar no sentido contrário da autoestrada), valida contra os km do odómetro e guarda em
`viagem_rota`. Calculado ao fechar cada viagem, ao juntar e ao completar o início; botões no detalhe; opção para as
viagens antigas; `rota` e `rota_km` na API; CLI `tesla-setup rotas`.

---

## 32. Erro na importação da Tessie (saúde da bateria)

**Pergunta:**
> o import do tessie deu erro ... TypeError: '>' not supported between instances of 'str' and 'int'

**Resposta:**
A Tessie devolve as datas da saúde da bateria como texto, e não como número. As datas passam a ser aceites em
qualquer formato (segundos, milissegundos, número em texto ou ISO). Cada parte da importação (viagens,
carregamentos, bateria, paragens) fica isolada: um formato inesperado numa parte gera um aviso e as outras continuam.

---

## 33. Viagens com 0 km ou 0 minutos

**Pergunta:**
> existem muitas viagens com 0 km ou 0 minutos, podemos renovar esses registos, porque não traz nada.

**Resposta:**
São leituras em que o carro estava em D/R sem sair do sítio (manobras, ou engrenou e voltou a P). Agora: ao fechar,
uma viagem com menos do que a "viagem mínima" (0,3 km por omissão, configurável) é descartada; para as antigas, a
página Viagens mostra quantas há e um botão para as apagar (com pontos e percurso, após backup), e na consola
`tesla-setup viagens-limpar`. Contam como vazias: menos de 0,3 km, ou 0 minutos com menos de 1 km.

---

## 34. Validade das chaves dos clientes

**Pergunta:**
> nos token de cliente, podemos tb ter uma validade, para que não sejam eliminados, os que já existem ficam ilimitados.

**Resposta:**
Colunas `expira_em` e `validade_dias` nos clientes; os existentes ficam sem validade. Validade em dias (renova ao
gerar nova chave) ou até uma data (mantém-se). Chave expirada: não é apagada, é recusada com 401 e o motivo fica nos
logs da API. Página Clientes: escolha da validade ao criar, coluna Validade com "alterar", avisos de expiradas e a
expirar (14 dias). `/api/me` devolve `chave_expira_em` e `chave_dias_restantes`. CLI: `cliente add … --validade`,
`cliente validade NOME DIAS|AAAA-MM-DD|nunca`.

---

## 35. Tabela de clientes a sair do cartão

**Pergunta:**
> como podes ver sai da tabela as coisas, quero que seja dinamico

**Resposta:**
A tabela tinha 9 colunas, permissões uma por linha e quatro botões lado a lado. Passa a 6 colunas (Cliente com a
descrição, Chave com o estado, Validade, Permissões, Uso com a data e os pedidos, Ações). As permissões aparecem
resumidas ("leitura · 13 permissões", "ver" abre a lista), a data em formato curto, e os botões em grelha 2×2 que
passa a uma coluna em ecrãs médios e a cartões no telemóvel.

---

## 36. Menu Viaturas

**Pergunta:**
> pode aparecer uma aba nova com viaturas, onde temos as viaturas que estão a ser monitorizadas ... para cada viatura aparece os km feitos, kw gastos, nº de viagens

**Resposta:**
Novo menu **Viaturas**, com um cartão por viatura (nome da app Tesla, modelo e ano pelo VIN): odómetro, km e
viagens registados, energia gasta (kWh e Wh/km), carregamentos (e DC), energia carregada, custo, bateria e
autonomia a 100 %, com filtro por período (omissão: tudo). A energia gasta usa os kWh medidos (Tessie) e estima o
resto pela bateria usada × capacidade (da viatura, configurável; da saúde da bateria; ou 75 kWh). Nova tabela
`veiculos` (nome/estado da lista da Tesla). API `/api/vehicles/stats` e `/api/vehicles/{vin}/stats` (permissão `viagens`).

---

## 37. Estado da recolha com a última leitura completa

**Pergunta:**
> o portal atualiza de 15 em 15 minutos, contudo não atualiza a bateria % nem o seu estado

**Resposta:**
Com a fonte "Base de dados do gateway", o portal não pede `/data` na atualização automática (não gasta créditos) e
usa `/api/recolha`. Essa resposta só tinha o estado e a bateria. Passa a devolver também a autonomia, o odómetro, a
posição, a mudança, o estado e a potência da carga e desde quando está parado, da última leitura da recolha. Três
colunas novas em `estado_veiculo` (`autonomia_km`, `carga_estado`, `carga_kw`), criadas no arranque. O portal aplica
estes valores à viatura quando a leitura é mais recente do que a que tem.

---

## 38. Viagem com início em 1943 (hora do GPS inválida)

**Pergunta:**
> O Tesla fez uma viagem até Fátima, mas o módulo Tesla do portal não a registou

**Resposta:**
A recolha registou a viagem (iniciada às 07:42, fechada às 09:14 com 142,1 km), mas o início ficou em 1943-11-30:
o gateway usava como hora da leitura o `gps_as_of` da Tesla, que veio inválido. Com essa data, a viagem ficava fora
de todos os filtros por data (lista, `/trips` e a cópia do portal).

- **Correção:** a hora da leitura (`hora_leitura`) só usa o `gps_as_of` ou o `timestamp` da Tesla se for de agora
  (há menos de 1 h, até 10 min à frente); senão usa a hora atual.
- **Reparação:** no arranque, `reparar_datas_invalidas` corrige as viagens e os carregamentos com datas antes de 2010:
  o início passa a ser o primeiro ponto com data válida (ou o fim), os pontos inválidos ficam com essa hora e o fim
  inválido passa a ser o último ponto válido. Fica no log (WARNING, recolha). Depois, o portal copia-as na próxima
  atualização.

**Problema a seguir: "database is locked" no arranque.** A primeira versão da reparação escrevia no log dentro da
transação aberta; o log abre outra ligação e ficava à espera do bloqueio (30 s por registo). Entretanto a API (8000) e a
página de administração (8001) não conseguiram iniciar a base de dados e o gunicorn terminou de vez ("Worker failed to
boot"), e o portal ficou com "Connection refused". Correção: as mensagens são registadas depois de fechar a transação;
a API e a administração esperam e tentam de novo se a base de dados estiver bloqueada (`init_db_com_espera`); e os dois
gunicorn reiniciam sozinhos se terminarem (`entrypoint.sh`).

---

## 39. Viagem aberta até à meia-noite (limite diário de leituras)

**Pergunta:**
> tenho a última viagem do tesla sem km finais (aberta, mas o carro já está na garagem a carregar)

**Resposta:**
Ao atingir o limite diário de leituras (`recolha_limite_diario`, 150 por omissão: uma ida e volta longa com leituras de
2 em 2 minutos chega lá), a recolha parava até às 00:00 UTC mesmo com uma viagem a decorrer, que ficava aberta, sem
fim nem km. Agora, com uma viagem aberta, há uma reserva de 40 leituras (`RESERVA_VIAGEM`) só para a acompanhar até o
carro parar e a fechar; sem viagem aberta, para como antes. Fica no log (WARNING, recolha).

**A seguir:** a viagem da manhã ficou com início na véspera (18:20). A primeira reparação usou o primeiro ponto válido,
que é o ponto de partida (gravado com a hora da última leitura antes da viagem, de ontem, antes do limite diário).
Agora o início reparado é a hora do log "viagem N iniciada", e as viagens já reparadas são acertadas no arranque.
A reserva de leituras para fechar uma viagem não passa do limite da Tesla (200 pedidos de dados por viatura e por dia,
com 5 para o portal); o limite configurável continua com o máximo de 200. Uma viagem em que a Tesla não devolve a
posição (sem pontos nem percurso) fica avisada no log, uma vez por viagem.

**Depois do redeploy não mudou nada.** Duas causas: (1) o limite diário tinha marcado a próxima leitura para as 00:00
UTC, e essa pausa era respeitada antes de olhar para a viagem aberta; agora uma pausa maior do que o intervalo "a dormir"
não segura uma viagem aberta. (2) Na primeira reparação os logs "data inválida" perderam-se (eram escritos dentro da
transação), por isso a viagem da manhã não era encontrada; agora qualquer viagem das leituras cujo início fique mais de
1 h antes do log "viagem N iniciada" é acertada para essa hora, no arranque.

**Velocidade média de 36 km/h numa autoestrada.** A viagem de regresso só foi fechada pela leitura das 19:14 (depois
do limite diário), por isso o fim ficou às 19:14 e a duração em 4 h. Agora, quando a leitura que encontra o carro
parado vem mais de 15 min depois da última leitura a conduzir, a chegada é estimada (`hora_chegada`): última leitura a
conduzir + km que faltavam ÷ velocidade média até aí (entre 20 e 130 km/h), nunca depois da leitura. Fica no log.

---

## 40. Estatísticas: sentinela, portas, software e ligação

**Pergunta:**
> A parte de estatística com toda a informação, como do software que tem no carro, funcionalidades e também os que
> ainda vão sair.

**Resposta:**
A recolha já pedia o `vehicle_state` em cada leitura; agora guarda também, em tabelas próprias:

| Tabela | O que guarda |
|---|---|
| `sentinela` | Sessões (início, última leitura com a sentinela ligada, local) |
| `portas` | Aberturas de cada porta, frunk e bagageira (aberta agora, fechada na leitura anterior) |
| `software` | Versões instaladas (primeira e última leitura); a atualização pendente fica em `estado_veiculo` |
| `ligacao` | Períodos online / a dormir / sem resposta |

Novo endpoint `GET /api/vehicles/{vin}/activity` (permissão `estado`). As leituras são de 2 a 30 min, por isso as
durações são aproximadas e uma porta aberta e fechada entre duas leituras não é contada. Um erro aqui fica no log e não
trava as viagens nem os carregamentos. O portal mostra-o na aba Estatísticas do Tesla. Para aplicar: Pull and redeploy;
se o portal não tiver a permissão: `sudo docker exec -it tesla-key tesla-setup cliente perm portal add estado`.

