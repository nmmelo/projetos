#!/usr/bin/env bash
# Instalacao do agente cliente do portal em /opt/agente-portal (Debian/Ubuntu e RHEL/Rocky/Alma/Oracle Linux).
#
#   sudo bash setup.sh --portal https://<portal> --id <ID> --token <TOKEN> [--utilizador <utilizador_ssh>]
#        [--intervalo 60] [--grupo "oracle postgres"] [--inseguro] [--ca /caminho/ca.pem] [--sem-ssh]
#        [--oracle [--porta-rpc 8795] [--origens "IP1 IP2 REDE/24"] [--ipset NOME] [--oracle-lib DIR|auto] [--abrir-firewall]]
#   --abrir-firewall (firewalld): cria/usa o ipset (--ipset, por omissao "ipset-agente-portal", ficheiro /etc/firewalld/ipsets/ipset-agente-portal.xml) com as --origens e abre a
#   porta so para ele em todas as zonas ativas. Mais IPs depois: firewall-cmd --permanent --ipset=NOME --add-entry=IP
#   Com --abrir-firewall as --origens (IP do portal) sao tambem postas nos ipsets que ja dao acesso a este servidor
#   para SSH (servico ssh / porta 22) e TNS (--portas-tns, por omissao 1521), ex. ipset-ssh e ipset-tns;
#   --ipsets-extra "a b" junta outros ipsets.
#   --gerir-firewall: o portal pode alterar a firewall (firewalld/ufw) deste servidor na aba Firewall do cliente
#   (--sem-gerir-firewall desliga). Sem isto o portal so le o estado.
#   --gerir-phpfpm: o portal pode migrar o Apache deste servidor de mod_php para php-fpm (modulo Migracao PHP-FPM;
#   --sem-gerir-phpfpm desliga). Sem isto o portal so analisa e simula.
#   Sem internet no cliente: o python-oracledb e instalado com os wheels guardados no portal
#   (Clientes > Ferramentas > Servico Oracle sem internet); ou --oracledb-wheel FICHEIRO.whl (dependencias na mesma pasta).
#   sudo bash setup.sh --oracle [...]          # num agente ja instalado: atualiza e liga o servico Oracle
#   sudo bash setup.sh --verificar --utilizador <utilizador_ssh> [--portal URL]  # verifica e corrige o SSH
#   sudo bash setup.sh --desinstalar
#
# Faz: verifica o utilizador SSH (existe, ~/.ssh 700, authorized_keys 600, dono certo) e acrescenta a chave
# publica do portal; instala o python3/curl se faltarem; copia o agente; grava o .env com o token cifrado;
# cria o grupo agente-portal (quem pode notificar pelo socket) e o servico systemd.
# Com --oracle: venv em /opt/agente-portal/venv com o python-oracledb e o servico Oracle (HTTPS na porta
# 8795): o portal passa a fazer os pedidos as bases de dados deste servidor atraves do agente.
set -euo pipefail
DIR=/opt/agente-portal; SVC=agente-portal; GRUPO=agente-portal
PORTAL=""; ID=""; TOKEN=""; UTIL=""; INTERVALO=""; GRUPO_UTIL=""; INSEGURO=0; CA=""; SEM_SSH=0; MODO=instalar
ORACLE=0; PORTA_RPC=8795; ORIGENS=""; ORACLE_LIB=""; ABRIR_FW=0; WHEEL=""; IPSET=""; GERIR_FW=""; GERIR_PHPFPM=""; PORTAS_TNS=""; IPSETS_EXTRA=""
V=$'\e[32m'; A=$'\e[33m'; E=$'\e[31m'; N=$'\e[0m'
ok()   { echo "  ${V}OK${N}       $*"; }
corr() { echo "  ${A}CORRIGIDO${N} $*"; }
avs()  { echo "  ${A}AVISO${N}    $*"; }
erro() { echo "  ${E}ERRO${N}     $*" >&2; exit 1; }
tit()  { echo; echo "== $*"; }
info() { echo "  ...      $*"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --portal) PORTAL=${2%/}; shift ;;
        --id) ID=$2; shift ;;
        --token) TOKEN=$2; shift ;;
        --utilizador) UTIL=$2; shift ;;
        --intervalo) INTERVALO=$2; shift ;;
        --grupo) GRUPO_UTIL=$2; shift ;;
        --ca) CA=$2; shift ;;
        --inseguro) INSEGURO=1 ;;
        --sem-ssh) SEM_SSH=1 ;;
        --oracle) ORACLE=1 ;;
        --porta-rpc) PORTA_RPC=$2; shift ;;
        --origens) ORIGENS=${2//,/ }; shift ;;
        --ipset) IPSET=$2; shift ;;
        --ipsets-extra) IPSETS_EXTRA=${2//,/ }; shift ;;
        --portas-tns) PORTAS_TNS=${2//,/ }; shift ;;
        --oracle-lib) ORACLE_LIB=$2; shift ;;
        --oracledb-wheel) WHEEL=$2; shift ;;
        --abrir-firewall) ABRIR_FW=1 ;;
        --gerir-firewall) GERIR_FW=1 ;;
        --sem-gerir-firewall) GERIR_FW=0 ;;
        --gerir-phpfpm) GERIR_PHPFPM=1 ;;
        --sem-gerir-phpfpm) GERIR_PHPFPM=0 ;;
        --verificar) MODO=verificar ;;
        --desinstalar) MODO=desinstalar ;;
        -h|--help) sed -n 2,25p "$0"; exit 0 ;;
        *) erro "opcao desconhecida: $1" ;;
    esac
    shift
done
[[ $EUID -eq 0 ]] || erro "corra como root (sudo)"
K=(); [[ $INSEGURO == 1 ]] && K=(-k)

if [[ $MODO == desinstalar ]]; then
    systemctl disable --now $SVC 2>/dev/null || true
    rm -f /etc/systemd/system/$SVC.service /usr/local/bin/agente-portal; systemctl daemon-reload
    [[ -L /usr/bin/agente-portal ]] && rm -f /usr/bin/agente-portal
    rm -rf "$DIR" /run/agente-portal
    echo "Agente removido. (O grupo $GRUPO e a chave do portal em authorized_keys ficam; retire-os a mao se quiser.)"
    exit 0
fi

# ---------------------------------------------------------------- distribuicao
tit "Sistema"
# em subshell: o /etc/os-release define ID, que e tambem o --id do cliente
OS_INFO=$( (. /etc/os-release 2>/dev/null; echo "${ID_LIKE:-} ${ID:-}|${PRETTY_NAME:-desconhecido}") )
FAM=other
[[ " ${OS_INFO%%|*} " =~ (debian|ubuntu) ]] && FAM=debian
[[ " ${OS_INFO%%|*} " =~ (rhel|fedora|centos) ]] && FAM=redhat
ok "${OS_INFO#*|} (familia: $FAM)"
VIRT=$(systemd-detect-virt 2>/dev/null || echo none); ok "virtualizacao: $VIRT"

instalar_pacotes() {
    local falta=()
    command -v python3 >/dev/null || falta+=(python3)
    command -v curl >/dev/null || falta+=(curl)
    [[ ${#falta[@]} -eq 0 ]] && { ok "python3 $(python3 -V 2>&1 | cut -d' ' -f2) e curl presentes"; return; }
    case $FAM in
        debian) apt-get update -qq && apt-get install -y -qq "${falta[@]}" ;;
        redhat) (command -v dnf >/dev/null && dnf install -y -q "${falta[@]}") || yum install -y -q "${falta[@]}" ;;
        *) erro "instale: ${falta[*]}" ;;
    esac
    corr "instalado: ${falta[*]}"
}

# ---------------------------------------------------------------- utilizador SSH
verificar_ssh() {
    tit "Utilizador SSH do portal${UTIL:+ ($UTIL)}"
    [[ -n $UTIL ]] || { avs "sem --utilizador: verificacoes de SSH ignoradas"; return; }
    id "$UTIL" >/dev/null 2>&1 || erro "o utilizador '$UTIL' nao existe (crie-o ou use o do Ansible)"
    ok "existe: $(id "$UTIL")"
    local home grp_ s
    home=$(getent passwd "$UTIL" | cut -d: -f6); grp_=$(id -gn "$UTIL")
    [[ -d $home ]] || erro "a home $home nao existe"
    s=$(getent passwd "$UTIL" | cut -d: -f7)
    [[ $s =~ (nologin|false)$ ]] && avs "shell $s: o SSH com comandos nao funciona" || ok "shell $s"
    [[ $(stat -c %a "$home") =~ ^7[0-5][0-5]$ ]] && ok "home $home ($(stat -c %a "$home"))" || { chmod go-w "$home"; corr "home sem escrita para grupo/outros"; }
    if [[ ! -d $home/.ssh ]]; then install -d -m 700 -o "$UTIL" -g "$grp_" "$home/.ssh"; corr "criado $home/.ssh (700)"; fi
    [[ $(stat -c %a "$home/.ssh") == 700 ]] && ok "$home/.ssh 700" || { chmod 700 "$home/.ssh"; corr "$home/.ssh -> 700"; }
    [[ $(stat -c %U "$home/.ssh") == "$UTIL" ]] && ok "dono de .ssh: $UTIL" || { chown "$UTIL:$grp_" "$home/.ssh"; corr "dono de .ssh -> $UTIL"; }
    local ak=$home/.ssh/authorized_keys
    if [[ ! -f $ak ]]; then install -m 600 -o "$UTIL" -g "$grp_" /dev/null "$ak"; corr "criado $ak (600)"; fi
    [[ $(stat -c %a "$ak") == 600 ]] && ok "authorized_keys 600" || { chmod 600 "$ak"; corr "authorized_keys -> 600"; }
    [[ $(stat -c %U "$ak") == "$UTIL" ]] && ok "dono de authorized_keys: $UTIL" || { chown "$UTIL:$grp_" "$ak"; corr "dono de authorized_keys -> $UTIL"; }
    ok "$(grep -c '^[^#]' "$ak" || true) chave(s) em authorized_keys"
    if [[ $SEM_SSH -eq 0 && -n $PORTAL ]]; then
        local chave
        chave=$(curl -fsS ${K[@]+"${K[@]}"} "$PORTAL/clientes/agente/chave.pub") || erro "nao consegui obter a chave publica do portal ($PORTAL/clientes/agente/chave.pub)"
        [[ $chave =~ ^ssh-(ed25519|rsa)\  ]] || erro "chave publica do portal invalida"
        # chaves coladas na mesma linha (ficheiro sem quebra de linha no fim): separa-as
        if grep -qE '[^[:space:]][[:space:]]*(ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp[0-9]+|sk-ssh-ed25519@openssh.com) AAAA' "$ak" &&
           ! grep -qE '^(command|from|restrict|no-|environment|permitopen|principals|tunnel)' "$ak"; then
            cp -p "$ak" "$ak.antes-setup"
            sed -E -i 's/([^[:space:]])[[:space:]]*((ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp[0-9]+|sk-ssh-ed25519@openssh.com) AAAA)/\1\n\2/g' "$ak"
            corr "authorized_keys: chaves na mesma linha separadas (copia em $ak.antes-setup)"
        fi
        if grep -qF "$(echo "$chave" | awk '{print $2}')" "$ak"; then ok "a chave publica do portal ja esta em authorized_keys"
        else
            [[ -s $ak && -n $(tail -c1 "$ak") ]] && echo >> "$ak"      # o ficheiro nao acabava em quebra de linha
            echo "$chave" >> "$ak"; corr "chave publica do portal acrescentada ($(echo "$chave" | awk '{print $3}'))"
        fi
    fi
    if command -v getenforce >/dev/null && [[ $(getenforce) == Enforcing ]] && command -v restorecon >/dev/null; then
        restorecon -R "$home/.ssh" && ok "contexto SELinux de .ssh reposto"
    fi
    if command -v sshd >/dev/null; then
        local cfg; cfg=$(sshd -T 2>/dev/null || true)
        grep -qi '^pubkeyauthentication yes' <<<"$cfg" && ok "sshd aceita chaves" || avs "sshd: PubkeyAuthentication pode estar desligado"
        if grep -qi '^allowusers' <<<"$cfg" && ! grep -qiE "^allowusers.*\b$UTIL\b" <<<"$cfg"; then avs "sshd AllowUsers nao inclui $UTIL"; fi
    fi
}

instalar_pacotes
verificar_ssh
[[ $MODO == verificar ]] && { echo; echo "Verificacao concluida."; exit 0; }

# ---------------------------------------------------------------- agente
tit "Agente ($DIR)"
if [[ -f $DIR/.env && ( -z $ID || -z $TOKEN ) ]]; then        # ja instalado: mantem a configuracao
    [[ -n $PORTAL ]] || PORTAL=$(sed -n 's/^PORTAL_URL=//p' "$DIR/.env")
    [[ $(sed -n 's/^VERIFICAR_TLS=//p' "$DIR/.env") == 0 ]] && { INSEGURO=1; K=(-k); }
    ok "agente ja configurado ($(sed -n 's/^CLIENTE_ID=//p' "$DIR/.env")): mantem id e token"
else
    [[ -n $PORTAL && -n $ID && -n $TOKEN ]] || erro "faltam --portal, --id e --token (ver no portal: Configuracao > Clientes)"
fi
[[ -z $INTERVALO || ( $INTERVALO =~ ^[0-9]+$ && $INTERVALO -ge 10 && $INTERVALO -le 3600 ) ]] || erro "--intervalo entre 10 e 3600"
umask 022
install -d -m 755 "$DIR"
LOCAL_PY="$(cd "$(dirname "$0")" && pwd)/agente-portal.py"
if ! curl -fsS ${K[@]+"${K[@]}"} "$PORTAL/clientes/agente/agente-portal.py" -o "$DIR/agente-portal.py.novo"; then
    [[ -f $LOCAL_PY ]] || erro "download do agente falhou ($PORTAL/clientes/agente/agente-portal.py) e nao ha agente-portal.py ao lado do setup.sh"
    cp "$LOCAL_PY" "$DIR/agente-portal.py.novo"; avs "sem acesso ao portal: usado $LOCAL_PY"
fi
python3 -m py_compile "$DIR/agente-portal.py.novo" 2>/dev/null || python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$DIR/agente-portal.py.novo" || erro "agente descarregado invalido"
mv "$DIR/agente-portal.py.novo" "$DIR/agente-portal.py"; chmod 755 "$DIR/agente-portal.py"; rm -rf "$DIR/__pycache__"
# comando agente-portal: em /usr/local/bin e /usr/bin (o sudo do RHEL nao procura em /usr/local/bin);
# usa o python do venv (servico Oracle) quando existe
rm -f /usr/local/bin/agente-portal
cat > /usr/local/bin/agente-portal <<'CMD'
#!/bin/sh
P=/opt/agente-portal/venv/bin/python; [ -x "$P" ] || P=/usr/bin/python3
exec "$P" /opt/agente-portal/agente-portal.py "$@"
CMD
chmod 755 /usr/local/bin/agente-portal
[[ -e /usr/bin/agente-portal && ! -L /usr/bin/agente-portal ]] || ln -sf /usr/local/bin/agente-portal /usr/bin/agente-portal
ok "agente $(agente-portal versao) em $DIR (comando: agente-portal)"
ARGS=(--portal "$PORTAL")
[[ -n $ID ]] && ARGS+=(--id "$ID"); [[ -n $TOKEN ]] && ARGS+=("--token=$TOKEN"); [[ -n $INTERVALO ]] && ARGS+=(--intervalo "$INTERVALO")
[[ -n $UTIL ]] && ARGS+=(--utilizador "$UTIL"); [[ -n $CA ]] && ARGS+=(--ca "$CA"); [[ $INSEGURO == 1 ]] && ARGS+=(--inseguro)
[[ $ORACLE == 1 ]] && ARGS+=(--oracle --porta-rpc "$PORTA_RPC" --origens "$ORIGENS" --oracle-lib "$ORACLE_LIB")
[[ $GERIR_FW == 1 ]] && ARGS+=(--gerir-firewall); [[ $GERIR_FW == 0 ]] && ARGS+=(--sem-gerir-firewall)
[[ $GERIR_PHPFPM == 1 ]] && ARGS+=(--gerir-phpfpm); [[ $GERIR_PHPFPM == 0 ]] && ARGS+=(--sem-gerir-phpfpm)
"$DIR/agente-portal.py" configurar "${ARGS[@]}" >/dev/null
[[ $GERIR_FW == 1 ]] && ok "o portal pode alterar a firewall deste servidor (aba Firewall do cliente)"
[[ $GERIR_PHPFPM == 1 ]] && ok "o portal pode migrar o Apache deste servidor de mod_php para php-fpm"
chmod 600 "$DIR/.env"; ok ".env 600 com o token cifrado (chave $DIR/.chave 400, ligada a /etc/machine-id)"

getent group $GRUPO >/dev/null || { groupadd -r $GRUPO; corr "grupo $GRUPO criado"; }
for u in $GRUPO_UTIL; do
    if id "$u" >/dev/null 2>&1; then usermod -aG $GRUPO "$u"; ok "$u no grupo $GRUPO (pode usar 'agente-portal notificar')"; else avs "utilizador $u nao existe"; fi
done

# Instala o python-oracledb com os wheels guardados no portal (clientes sem internet): escolhe os do Python e da
# arquitetura deste servidor (cpXY, abi3 ou py3-none-any) e faz pip --no-index. Devolve !=0 se o portal nao tiver.
oracledb_do_portal() {
    local lista tag arq d n ok=0
    info "a procurar o python-oracledb no portal (wheels)"
    lista=$(curl -fsS --connect-timeout 10 --max-time 60 ${K[@]+"${K[@]}"} "$PORTAL/clientes/agente/wheels/" 2>/dev/null) || return 1
    grep -q '^oracledb-' <<< "$lista" || return 1
    tag=$("$DIR/venv/bin/python" -c 'import sys; print("cp%d%d" % sys.version_info[:2])')
    arq=$(uname -m)
    d=$(mktemp -d /tmp/agente-wheels.XXXXXX)
    while read -r n; do
        [[ $n == *.whl ]] || continue
        case $n in *-none-any.whl) ;; *"$arq"*) case $n in *"-$tag-"*|*-abi3-*) ;; *) continue ;; esac ;; *) continue ;; esac
        info "a descarregar $n"
        curl -fsS --connect-timeout 10 --max-time 600 ${K[@]+"${K[@]}"} "$PORTAL/clientes/agente/wheels/$n" -o "$d/$n" && ok=$((ok + 1))
    done <<< "$lista"
    if (( ok )) && ls "$d"/oracledb-* >/dev/null 2>&1 \
       && "$DIR/venv/bin/pip" install -q --disable-pip-version-check --no-index --find-links "$d" oracledb; then
        corr "python-oracledb instalado com $ok wheel(s) do portal ($tag, $arq)"
        find "$d" -name '*.whl' -delete; rmdir "$d"
        return 0
    fi
    find "$d" -name '*.whl' -delete; rmdir "$d" 2>/dev/null
    avs "o portal nao tem wheels do oracledb para $tag/$arq: a tentar a internet"
    return 1
}

# depois das regras: restart do firewalld (o ipset novo fica ativo de certeza) e espera que volte a responder
reiniciar_firewalld() {
    local i
    systemctl restart firewalld || erro "systemctl restart firewalld falhou"
    for i in $(seq 1 30); do firewall-cmd --state >/dev/null 2>&1 && { corr "firewalld reiniciado"; return 0; }; sleep 1; done
    erro "o firewalld nao voltou a ficar ativo depois do restart (systemctl status firewalld)"
}

# ipsets que dao acesso a este servidor em SSH e TNS (regras ricas "source ipset=X" com service ssh / porta 22 / portas TNS,
# ou zonas com origem ipset:X e esse servico/porta), mais os de --ipsets-extra: as --origens vao tambem para eles
ipsets_de_acesso() {
    local z r n p portas="22 ${PORTAS_TNS:-1521}" zs
    for z in $(firewall-cmd --get-zones); do
        while read -r r; do
            [[ $r == *accept* ]] || continue
            n=$(grep -oP 'source (NOT )?ipset="?\K[^" ]+' <<< "$r") || continue
            if [[ $r == *'service name="ssh"'* || $r == *"service name=ssh "* ]]; then echo "$n SSH"; continue; fi
            for p in $portas; do
                grep -qE "port port=\"?$p\"?[ ]" <<< "$r" && { echo "$n $([[ $p == 22 ]] && echo SSH || echo "TNS $p")"; break; }
            done
        done < <(firewall-cmd --permanent --zone="$z" --list-rich-rules 2>/dev/null)
        zs=$(firewall-cmd --permanent --zone="$z" --list-sources 2>/dev/null)
        for n in $zs; do
            [[ $n == ipset:* ]] || continue
            firewall-cmd --permanent --zone="$z" --list-services | grep -qw ssh && echo "${n#ipset:} SSH"
            for p in ${PORTAS_TNS:-1521}; do firewall-cmd --permanent --zone="$z" --list-ports | grep -qw "$p/tcp" && echo "${n#ipset:} TNS $p"; done
        done
    done | sort -u
}

abrir_firewall() {        # firewalld: ipset com as origens + regra para o ipset nas zonas ativas; ufw: por IP
    if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
        local zonas z ip ok=0 nome regra
        zonas=$(firewall-cmd --get-active-zones 2>/dev/null | grep -v '^[[:space:]]')
        [[ -n $zonas ]] || zonas=$(firewall-cmd --get-default-zone)
        if [[ -n $ORIGENS || -n $IPSET ]]; then
            nome=${IPSET:-ipset-agente-portal}
            if ! firewall-cmd --permanent --get-ipsets | tr ' ' '\n' | grep -qx "$nome"; then
                firewall-cmd -q --permanent --new-ipset="$nome" --type=hash:net || erro "nao consegui criar o ipset $nome"
                corr "ipset $nome criado (hash:net)"
            else ok "ipset $nome ja existe: acrescenta as origens que faltarem"; fi
            for ip in $ORIGENS; do
                if [[ $ip == *:* ]]; then avs "$ip e IPv6: o ipset $nome e IPv4 (ponha a mao num ipset inet6)"; continue; fi
                firewall-cmd -q --permanent --ipset="$nome" --add-entry="$ip" 2>/dev/null || true
            done
            regra="rule family=\"ipv4\" source ipset=\"$nome\" port port=\"$PORTA_RPC\" protocol=\"tcp\" accept"
            for z in $zonas; do firewall-cmd -q --permanent --zone="$z" --add-rich-rule="$regra" 2>/dev/null || true; done
            firewall-cmd -q --reload
            reiniciar_firewalld
            ok "ipset $nome: $(firewall-cmd --ipset="$nome" --get-entries | tr '\n' ' ')"
            for z in $zonas; do
                if firewall-cmd --zone="$z" --list-rich-rules | grep -q "ipset=\"$nome\".*$PORTA_RPC"; then
                    ok=1; corr "zona $z: porta $PORTA_RPC/tcp aberta para o ipset $nome"
                fi
            done
            [[ -f /etc/firewalld/ipsets/$nome.xml ]] && ok "ficheiro do ipset: /etc/firewalld/ipsets/$nome.xml"
            if [[ -n $ORIGENS ]]; then                   # SSH e TNS: ipsets que ja existem para isso (ex. ipset-ssh, ipset-tns)
                local outros mudou=0 x
                outros=$(ipsets_de_acesso; for x in $IPSETS_EXTRA; do echo "$x extra"; done)
                while read -r x r; do
                    [[ -n $x && $x != "$nome" ]] || continue
                    if ! firewall-cmd --permanent --get-ipsets | tr ' ' '\n' | grep -qx "$x"; then avs "ipset $x nao existe"; continue; fi
                    for ip in $ORIGENS; do
                        [[ $ip == *:* ]] && continue
                        if firewall-cmd --permanent --ipset="$x" --query-entry="$ip" >/dev/null 2>&1; then ok "$ip ja esta no ipset $x ($r)"
                        else firewall-cmd -q --permanent --ipset="$x" --add-entry="$ip" && { corr "$ip acrescentado ao ipset $x ($r)"; mudou=1; }; fi
                    done
                done <<< "$outros"
                if (( mudou )); then firewall-cmd -q --reload; reiniciar_firewalld; fi
            fi
            avs "mais IPs: sudo firewall-cmd --permanent --ipset=$nome --add-entry=IP && sudo firewall-cmd --reload && sudo systemctl restart firewalld"
        else
            for z in $zonas; do firewall-cmd -q --permanent --zone="$z" --add-port="$PORTA_RPC/tcp" 2>/dev/null || true; done
            firewall-cmd -q --reload
            reiniciar_firewalld
            for z in $zonas; do firewall-cmd --zone="$z" --list-ports | grep -qw "$PORTA_RPC/tcp" && { ok=1; corr "zona $z: porta $PORTA_RPC/tcp aberta para todos"; }; done
        fi
        [[ $ok == 1 ]] || avs "firewalld: nao consegui confirmar a regra para $PORTA_RPC/tcp (zonas: $zonas)"
    elif command -v ufw >/dev/null && ufw status | grep -q active; then
        if [[ -n $ORIGENS ]]; then for ip in $ORIGENS; do ufw allow from "$ip" to any port "$PORTA_RPC" proto tcp >/dev/null; done
        else ufw allow "$PORTA_RPC/tcp" >/dev/null; fi
        ufw reload >/dev/null && corr "ufw recarregado"
        corr "ufw: porta $PORTA_RPC/tcp aberta${ORIGENS:+ para $ORIGENS}"
    else avs "sem firewalld/ufw ativo: nada a abrir (se houver firewall na rede, abra $PORTA_RPC/tcp de ${ORIGENS:-portal} para este servidor)"; fi
}

# ---------------------------------------------------------------- servico Oracle (opcional)
PY=/usr/bin/python3
if [[ $ORACLE == 1 ]]; then
    tit "Servico Oracle (pedidos do portal as bases de dados deste servidor)"
    [[ $PORTA_RPC =~ ^[0-9]+$ ]] || erro "--porta-rpc invalida"
    command -v openssl >/dev/null || erro "falta o openssl (certificado do servico)"
    BASEPY=""
    info "a procurar um Python >= 3.8 para o servico Oracle"
    py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; }
    # o venv do servico ja existe (reinstalacao/atualizacao): usa-o, mesmo que o python base tenha mudado
    if [[ -x $DIR/venv/bin/python ]] && py_ok "$DIR/venv/bin/python"; then
        BASEPY="$DIR/venv/bin/python"
        ok "venv do servico ja existe: $DIR/venv ($("$DIR/venv/bin/python" -V 2>&1))"
    else
        [[ -e $DIR/venv ]] && { mv "$DIR/venv" "$DIR/venv.antigo.$(date +%s)"; avs "venv antigo sem Python >= 3.8 guardado como $DIR/venv.antigo.*"; }
        for p in python3.13 python3.12 python3.11 python3.10 python3.9 python3.8 python3 \
                 /usr/bin/python3.12 /usr/bin/python3.11 /usr/bin/python3.9 /usr/local/bin/python3; do
            if command -v "$p" >/dev/null && py_ok "$(command -v "$p")" && "$(command -v "$p")" -c 'import venv, ensurepip' 2>/dev/null; then
                BASEPY=$(command -v "$p"); break
            fi
        done
        if [[ -z $BASEPY ]]; then
            # sem repositorios acessiveis o dnf/apt pode ficar minutos a tentar: limites de tempo e no maximo 2 pacotes
            case $FAM in
                debian) info "sem Python >= 3.8 com venv: a instalar o python3-venv (apt, ate 3 min)"
                        timeout 180 apt-get install -y -qq -o Acquire::http::Timeout=15 -o Acquire::Retries=1 python3-venv >/dev/null 2>&1 \
                            && py_ok "$(command -v python3)" && BASEPY=$(command -v python3) ;;
                redhat) for pk in python3.11 python39; do
                            info "sem Python >= 3.8: a tentar instalar $pk ($(command -v dnf >/dev/null && echo dnf || echo yum), ate 3 min; sem repositorios acessiveis falha)"
                            if command -v dnf >/dev/null; then
                                timeout 180 dnf install -y -q --setopt=timeout=15 --setopt=retries=1 --setopt=skip_if_unavailable=True "$pk" >/dev/null 2>&1; rc=$?
                            else
                                timeout 180 yum install -y -q --setopt=timeout=15 --setopt=retries=1 "$pk" >/dev/null 2>&1; rc=$?
                            fi
                            (( rc == 0 )) && { corr "$pk instalado"; break; }
                            (( rc == 124 )) && { avs "o gestor de pacotes nao respondeu em 3 min (repositorios inacessiveis?)"; break; }
                        done
                        for p in python3.12 python3.11 python3.9 python3.8; do command -v $p >/dev/null && py_ok "$(command -v $p)" && { BASEPY=$(command -v $p); break; }; done ;;
            esac
        fi
    fi
    if [[ -z $BASEPY ]]; then
        encontrados=$(for p in python3 python3.6 python3.8 python3.9 python3.11 python3.12; do command -v $p >/dev/null && printf '%s=%s ' "$p" "$($p -V 2>&1 | cut -d' ' -f2)"; done)
        erro "precisa de Python 3.8 ou superior com venv (o python-oracledb nao suporta versoes anteriores). Encontrados: ${encontrados:-nenhum}. Instale um (OL/RHEL 8: dnf install python39 ou python3.11; OL/RHEL 9: dnf install python3.11) e corra de novo (ou instale sem --oracle: so o agente, sem o servico Oracle)"
    fi
    ok "python base: $BASEPY ($($BASEPY -V 2>&1))"
    [[ -x $DIR/venv/bin/python ]] || { info "a criar o venv em $DIR/venv"; timeout 300 $BASEPY -m venv "$DIR/venv" || erro "falhou: $BASEPY -m venv $DIR/venv (Debian: apt install python3-venv)"; corr "venv criado em $DIR/venv"; }
    PIPQ=("$DIR/venv/bin/pip" install -q --disable-pip-version-check)
    if [[ -n $WHEEL ]]; then
        # o(s) wheel(s) indicados; as dependencias (cryptography, cffi...) na mesma pasta
        "${PIPQ[@]}" --no-index --find-links "$(dirname "$WHEEL")" "$WHEEL" || erro "pip install $WHEEL falhou (faltam dependencias na mesma pasta? cryptography, cffi, pycparser)"
    elif ! oracledb_do_portal; then
        info "a instalar o python-oracledb pela internet (pip, ate 5 min)"
        timeout 300 "${PIPQ[@]}" --retries 1 --timeout 15 --upgrade oracledb 2>/tmp/agente-pip.err || {
            [[ $? == 124 ]] && echo "timed out (5 min)" >> /tmp/agente-pip.err
            grep -qiE "unreachable|Failed to establish|Name or service|Temporary failure|timed out" /tmp/agente-pip.err \
                && erro "sem acesso a internet para instalar o python-oracledb. No portal: Clientes > Ferramentas > Servico Oracle sem internet > Obter/Carregar wheels; depois corra de novo este comando."
            cat /tmp/agente-pip.err >&2; erro "pip install oracledb falhou"; }
    fi
    ok "python-oracledb $("$DIR/venv/bin/python" -c 'import oracledb; print(oracledb.__version__)')"
    PY=$DIR/venv/bin/python
    if [[ $ABRIR_FW == 1 ]]; then abrir_firewall
    else avs "o portal tem de chegar a este servidor na porta $PORTA_RPC/tcp (use --abrir-firewall ou abra a mao)"; fi
else
    [[ -x $DIR/venv/bin/python ]] && PY=$DIR/venv/bin/python
    if [[ $ABRIR_FW == 1 ]]; then                   # so --abrir-firewall: usa a porta e as origens ja configuradas
        if grep -q '^ORACLE_RPC=1' "$DIR/.env" 2>/dev/null; then
            v=$(sed -n 's/^RPC_PORTA=//p' "$DIR/.env"); [[ $v =~ ^[0-9]+$ ]] && PORTA_RPC=$v
            [[ -n $ORIGENS ]] || ORIGENS=$(sed -n 's/^RPC_ORIGENS=//p' "$DIR/.env" | tr ',' ' ')
            tit "Firewall (servico Oracle na porta $PORTA_RPC)"
            abrir_firewall
        else
            avs "o servico Oracle do agente nao esta ligado: use --oracle --origens \"<IP do portal>\" --abrir-firewall"
        fi
    fi
fi

cat > /etc/systemd/system/$SVC.service <<UNIT
[Unit]
Description=Agente cliente do portal
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$PY $DIR/agente-portal.py run
Restart=always
RestartSec=10
RuntimeDirectory=agente-portal
RuntimeDirectoryMode=0750
NoNewPrivileges=yes
ProtectSystem=full
ProtectHome=read-only
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q $SVC
systemctl restart $SVC
sleep 2
systemctl is-active -q $SVC && ok "servico $SVC ativo" || erro "o servico nao arrancou: journalctl -u $SVC -n 30"

tit "Teste"
"$DIR/agente-portal.py" testar || avs "o teste falhou (veja acima); o servico tenta de novo a cada ${INTERVALO:-60} s"
cat <<FIM

Concluido. Comandos uteis:
  agente-portal estado                       # estado do agente (e do servico Oracle)
  agente-portal oracle                       # testa o servico Oracle (python-oracledb, certificado)
  agente-portal intervalo 120                # mudar o intervalo de sincronizacao
  agente-portal notificar <ID> ok "texto"    # notificar o portal (ID da regra no portal)
  journalctl -u $SVC -f                      # registo do servico
FIM
