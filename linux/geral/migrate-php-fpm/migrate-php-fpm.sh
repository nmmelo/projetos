#!/usr/bin/env bash
#
# migrate-php-fpm.sh
# Migração do mod_php (Apache) para php-fpm, virtualhost a virtualhost (Ubuntu).
#
#   - valida os virtualhosts do sites-available / sites-enabled
#   - marca como .delete os que não estão ativos
#   - migra (um a um ou AUTO) só os que estão no sites-enabled:
#       backup do ficheiro, comenta as diretivas php_*, acrescenta o SetHandler
#       do php-fpm em cada <VirtualHost> (80 e 443) e cria o pool em pool.d
#   - valida apache + php-fpm (indica a linha com erro), reload, resumo e log
#   - desativa o mod_php no fim e indica o que falta para o desinstalar
#
# Uso: sudo ./migrate-php-fpm.sh [opções]      (ver --help)
#

set -o pipefail

VERSION="1.5.0"
SCRIPT_NAME="$(basename "$0")"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TS="$(date +%Y%m%d_%H%M%S)"

# --------------------------------------------------------------- predefinições
# Podem ser alteradas em migrate-php-fpm.conf (na pasta do script) ou por opção.
APACHE_DIR="/etc/apache2"
SITES_AVAILABLE=""            # vazio = $APACHE_DIR/sites-available
SITES_ENABLED=""              # vazio = $APACHE_DIR/sites-enabled
PHP_ETC="/etc/php"
PHP_VER=""                    # vazio = deteção automática (mods-enabled/phpX.Y.load ou php -v)
POOL_DIR=""                   # vazio = $PHP_ETC/<versão>/fpm/pool.d
RUN_DIR="/run/php"            # pasta dos sockets
PHP_LOG_DIR="/var/log"        # error_log = $PHP_LOG_DIR/<nome>.php.error.log
FPM_USER="www-data"
FPM_GROUP="www-data"
PM="dynamic"
PM_MAX_CHILDREN=20
PM_START_SERVERS=4
PM_MIN_SPARE_SERVERS=2
PM_MAX_SPARE_SERVERS=6
PM_MAX_REQUESTS=500
REQUEST_TERMINATE_TIMEOUT=300
CONVERTER_PARA_ADMIN=1        # 1: php_value -> php_admin_value, php_flag -> php_admin_flag
INCLUDE_PATH_PADRAO=1         # 1: acrescenta sempre o include_path padrão
INCLUDE_PATH_TEMPLATE='.:/usr/share/php:{BASE}/conn:{BASE}/codelib:{BASE}/internet/000-config:{BASE}/internet/999-error'
BASE_PADRAO="/var/www"        # {BASE} quando o DocumentRoot não está em /var/<pasta>/
ENV_REGEX='^(ORACLE_|TNS_ADMIN|LD_LIBRARY_PATH|NLS_)'   # variáveis de ambiente propostas para env[...]
LOG_FILE=""                   # vazio = <pasta do script>/logs/migrate-php-fpm_<data>.log
DRY_RUN=0
VERBOSE=0                     # 1: simulação detalhada + grava todas as decisões no ficheiro env
ENV_FILE=""                   # vazio = <pasta do script>/migrate-php-fpm.env
ENV_ACAO=""                   # usar | novo | apagar | ignorar (vazio = pergunta se o ficheiro existir)
NAO_INTERATIVO=0              # 1: não faz perguntas (usa as respostas AUTO_* abaixo); usado pelo portal
JSON_FILE=""                  # resultado em JSON (resumo + relatório), para o portal
MODO=""

# Respostas às perguntas gerais (valor por defeito também no modo interativo; s/n)
AUTO_INSTALAR_FPM=s           # instalar o phpX.Y-fpm se faltar
AUTO_ATIVAR_MODULOS=s         # a2enmod proxy proxy_fcgi setenvif
AUTO_CRIAR_POOLDIR=s          # criar a pasta pool.d se não existir
AUTO_COPIAR_INI=n             # copiar apache2/php.ini para fpm/php.ini
AUTO_EXTENSOES=s              # ativar no fpm as extensões que estão no apache2
AUTO_REVERTER=s               # reverter o virtualhost se a validação falhar
AUTO_RELOAD_FINAL=s           # reload do Apache e do php-fpm no fim da migração
AUTO_DESATIVAR_MODPHP=n       # desativar o mod_php logo a seguir à migração
AUTO_CONF_FALLBACK=n          # ativar a conf phpX.Y-fpm para os sites não migrados
AUTO_MPM_EVENT=s              # trocar mpm_prefork por mpm_event ao desativar o mod_php
AUTO_RESTART_APACHE=s         # restart do Apache depois de desativar o mod_php
AUTO_MARCAR_DELETE=n          # marcar como .delete os não usados (modo delete sem perguntas)

# Comandos (substituíveis por variáveis de ambiente, útil para testes)
APACHECTL="${APACHECTL:-apache2ctl}"
A2ENMOD="${A2ENMOD:-a2enmod}"
A2DISMOD="${A2DISMOD:-a2dismod}"
A2ENCONF="${A2ENCONF:-a2enconf}"
APT_GET="${APT_GET:-apt-get}"
SERVICE_CMD="${SERVICE_CMD:-}"
LDCONFIG="${LDCONFIG:-/sbin/ldconfig}"
LD_CONF_DIR="${LD_CONF_DIR:-/etc/ld.so.conf.d}"
ENV_SISTEMA="${ENV_SISTEMA:-/etc/environment}"

CONF_FILE="${CONF_FILE:-$SCRIPT_DIR/migrate-php-fpm.conf}"
# shellcheck source=/dev/null
[[ -f $CONF_FILE ]] && source "$CONF_FILE"

# UTF-8 para os acentos e o alinhamento das tabelas
case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
    *[Uu][Tt][Ff]-8*|*[Uu][Tt][Ff]8*) ;;
    *) locale -a 2>/dev/null | grep -qix 'c.utf-\?8' && export LC_ALL=C.UTF-8 ;;
esac

# --------------------------------------------------------------------- cores
if [[ -t 1 ]]; then
    R=$'\e[31m'; G=$'\e[32m'; Y=$'\e[33m'; B=$'\e[34m'; C=$'\e[36m'; W=$'\e[1m'; D=$'\e[2m'; N=$'\e[0m'
else
    R=""; G=""; Y=""; B=""; C=""; W=""; D=""; N=""
fi

# ----------------------------------------------------------------- utilitários
log()    { [[ -n $LOG_FILE ]] && printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG_FILE"; return 0; }
info()   { printf '%s•%s %s\n' "$C" "$N" "$*"; log "INFO  $*"; }
ok()     { printf '%s✔%s %s\n' "$G" "$N" "$*"; log "OK    $*"; }
warn()   { printf '%s⚠%s %s\n' "$Y" "$N" "$*"; log "AVISO $*"; }
err()    { printf '%s✖%s %s\n' "$R" "$N" "$*"; log "ERRO  $*"; }
titulo() { printf '\n%s%s== %s ==%s\n' "$W" "$B" "$*" "$N"; log "== $* =="; }

# Tabelas: tbl_init "Col1|Col2"; tbl_add "a|b"; tbl_show
TBL_HDR=(); TBL_ROWS=()
tbl_init() { IFS='|' read -r -a TBL_HDR <<<"$1"; TBL_ROWS=(); }
tbl_add()  { TBL_ROWS+=("$1"); }
_pad()     { local s=$1 n=$2; printf '%s%*s' "$s" $(( n - ${#s} )) ''; }
_tbl_print() {
    local -a w=() c=()
    local i r s max=${TBL_MAX:-70}
    for i in "${!TBL_HDR[@]}"; do w[i]=${#TBL_HDR[i]}; done
    for r in "${TBL_ROWS[@]}"; do
        IFS='|' read -r -a c <<<"$r"
        for i in "${!TBL_HDR[@]}"; do
            s=${c[i]}; (( ${#s} > max )) && s="${s:0:max-1}…"
            (( ${#s} > w[i] )) && w[i]=${#s}
        done
    done
    s="  "; for i in "${!TBL_HDR[@]}"; do s+="$(_pad "${TBL_HDR[i]}" "${w[i]}")  "; done; echo "$s"
    s="  "; for i in "${!TBL_HDR[@]}"; do s+="$(printf '%*s' "${w[i]}" '' | tr ' ' '-')  "; done; echo "$s"
    for r in "${TBL_ROWS[@]}"; do
        IFS='|' read -r -a c <<<"$r"
        s="  "
        for i in "${!TBL_HDR[@]}"; do
            local v=${c[i]}; (( ${#v} > max )) && v="${v:0:max-1}…"
            s+="$(_pad "$v" "${w[i]}")  "
        done
        echo "$s"
    done
}
tbl_show() { local out; out=$(_tbl_print); echo "$out"; [[ -n $LOG_FILE ]] && echo "$out" >>"$LOG_FILE"; return 0; }

# perguntar_sn "Pergunta" s|n [VARIAVEL_AUTO]  -> 0 = sim
# Com VARIAVEL_AUTO (ex. AUTO_INSTALAR_FPM) o defeito vem dessa variável; sem perguntas (--nao-interativo) é a resposta.
perguntar_sn() {
    local def=${2:-n} a hint="[s/N]"
    [[ -n ${3:-} && -n ${!3:-} ]] && def=${!3}
    [[ $def == s ]] && hint="[S/n]"
    if (( NAO_INTERATIVO )); then
        printf '%s %s %s[auto: %s]%s\n' "$1" "$hint" "$D" "$def" "$N"
        log "PERGUNTA $1 -> $def (auto${3:+ $3})"
        [[ $def == s ]]; return
    fi
    while true; do
        if ! read -r -p "$1 $hint " a; then a=$def; echo; fi
        a=${a:-$def}
        case "${a,,}" in
            s|sim|y|yes) log "PERGUNTA $1 -> sim"; return 0 ;;
            n|nao|não|no) log "PERGUNTA $1 -> não"; return 1 ;;
        esac
    done
}

# perguntar "Texto" "valor por defeito"  -> $RESPOSTA
perguntar() {
    local a
    if (( NAO_INTERATIVO )); then printf '%s [%s] %s[auto]%s\n' "$1" "$2" "$D" "$N"; a=""
    elif ! read -r -p "$1 [${2}]: " a; then a=""; echo; fi
    RESPOSTA=${a:-$2}
    log "PERGUNTA $1 -> $RESPOSTA"
}

# Executa um comando (ou só mostra em simulação). Saída para o ecrã e para o log.
run() {
    log "CMD   $*"
    if (( DRY_RUN )); then printf '  %s[simulação]%s %s\n' "$D" "$N" "$*"; return 0; fi
    local out rc
    out=$("$@" 2>&1); rc=$?
    [[ -n $out ]] && { printf '%s\n' "$out" | sed 's/^/    /'; log "$out"; }
    return $rc
}

servico() {   # servico reload|restart|start|is-active <nome>
    local acao=$1 nome=$2
    if [[ -n $SERVICE_CMD ]]; then $SERVICE_CMD "$acao" "$nome"; return; fi
    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
        if [[ $acao == is-active ]]; then systemctl is-active --quiet "$nome"; else systemctl "$acao" "$nome"; fi
    else
        if [[ $acao == is-active ]]; then service "$nome" status >/dev/null 2>&1; else service "$nome" "$acao"; fi
    fi
}

recarregar() {   # recarregar <serviço>  (reload se ativo, senão start)
    local s=$1
    if (( DRY_RUN )); then info "[simulação] reload $s"; return 0; fi
    if servico is-active "$s"; then
        if run servico reload "$s"; then ok "Reload de $s feito"; else err "Falhou o reload de $s"; return 1; fi
    else
        if run servico start "$s"; then ok "$s iniciado"; else err "Falhou o arranque de $s"; return 1; fi
    fi
}

uso() {
    cat <<EOF
$SCRIPT_NAME $VERSION — migração do mod_php (Apache) para php-fpm, por virtualhost

Uso: sudo ./$SCRIPT_NAME [opções]

Opções:
  -a, --available DIR   pasta sites-available   (defeito: $APACHE_DIR/sites-available)
  -e, --enabled DIR     pasta sites-enabled     (defeito: $APACHE_DIR/sites-enabled)
  -p, --php X.Y         versão do PHP           (defeito: a do mod_php ativo)
  -d, --pool-dir DIR    pasta dos pools         (defeito: $PHP_ETC/X.Y/fpm/pool.d)
  -l, --log FICHEIRO    ficheiro de log         (defeito: <pasta do script>/logs/)
  -m, --modo MODO       sem menu: analisar | validar | delete | migrar | auto | ini | testar | reload | desativar
      --manter-tipo     php_value fica php_value (por defeito passa a php_admin_value)
      --dry-run         simulação: mostra tudo e não altera nada
  -v, --verbose         simulação detalhada (não altera nada) e grava todos os
                        parâmetros e decisões no ficheiro env
      --env FICHEIRO    ficheiro env            (defeito: <pasta do script>/migrate-php-fpm.env)
      --usar-env        usa o env existente sem perguntar (valores por defeito / modo AUTO)
      --novo-env        cria um env novo (o anterior fica em .bak-<data>)
      --apagar-env      apaga o env existente
      --sem-env         ignora o env existente
  -y, --nao-interativo  sem perguntas: usa o env e as respostas AUTO_* (exige -m; migrar = AUTO)
      --json FICHEIRO   grava o resultado (resumo e relatório) em JSON
  -h, --help            esta ajuda

As predefinições (pm, user, include_path, ...) podem ser alteradas em:
  $CONF_FILE
EOF
}

# ------------------------------------------------------------------- opções
declare -A CLI=()   # opções da linha de comando: têm prioridade sobre o ficheiro env
while [[ $# -gt 0 ]]; do
    case $1 in
        -a|--available) CLI[SITES_AVAILABLE]=$2; shift 2 ;;
        -e|--enabled)   CLI[SITES_ENABLED]=$2; shift 2 ;;
        -p|--php)       CLI[PHP_VER]=$2; shift 2 ;;
        -d|--pool-dir)  CLI[POOL_DIR]=$2; shift 2 ;;
        -l|--log)       LOG_FILE=$2; shift 2 ;;
        -m|--modo)      MODO=$2; shift 2 ;;
        --manter-tipo)  CLI[CONVERTER_PARA_ADMIN]=0; shift ;;
        --dry-run)      DRY_RUN=1; shift ;;
        -v|--verbose)   VERBOSE=1; DRY_RUN=1; shift ;;
        --env)          ENV_FILE=$2; shift 2 ;;
        --usar-env)     ENV_ACAO=usar; shift ;;
        --novo-env)     ENV_ACAO=novo; shift ;;
        --apagar-env)   ENV_ACAO=apagar; shift ;;
        --sem-env)      ENV_ACAO=ignorar; shift ;;
        -y|--nao-interativo) NAO_INTERATIVO=1; shift ;;
        --json)         JSON_FILE=$2; shift 2 ;;
        -h|--help)      uso; exit 0 ;;
        *) echo "Opção desconhecida: $1"; uso; exit 1 ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    printf '%s✖ Este script tem de ser executado como root.%s\n' "$R" "$N"
    printf '  Use: %ssudo %s/%s%s\n' "$W" "$SCRIPT_DIR" "$SCRIPT_NAME" "$N"
    exit 1
fi

# ---------------------------------------------------------------- ficheiro env
# Formato: CHAVE="valor" (uma por linha, # = comentário). O valor é lido tal como está,
# sem ser executado. Globais: as predefinições abaixo. Por virtualhost: VH_<servername>_*.
ENV_GLOBAIS=(SITES_AVAILABLE SITES_ENABLED PHP_VER POOL_DIR RUN_DIR PHP_LOG_DIR FPM_USER FPM_GROUP
             PM PM_MAX_CHILDREN PM_START_SERVERS PM_MIN_SPARE_SERVERS PM_MAX_SPARE_SERVERS PM_MAX_REQUESTS
             REQUEST_TERMINATE_TIMEOUT CONVERTER_PARA_ADMIN INCLUDE_PATH_PADRAO INCLUDE_PATH_TEMPLATE BASE_PADRAO
             AUTO_INSTALAR_FPM AUTO_ATIVAR_MODULOS AUTO_CRIAR_POOLDIR AUTO_COPIAR_INI AUTO_EXTENSOES AUTO_REVERTER
             AUTO_RELOAD_FINAL AUTO_DESATIVAR_MODPHP AUTO_CONF_FALLBACK AUTO_MPM_EVENT AUTO_RESTART_APACHE AUTO_MARCAR_DELETE)
declare -A ENV_VAL=()
ENV_USAR=0      # 1: os valores do env são os valores por defeito (e as decisões no modo AUTO)
ENV_GRAVAR=0    # 1: grava o env no fim (verbose ou env novo)
ENV_FILE=${ENV_FILE:-$SCRIPT_DIR/migrate-php-fpm.env}

env_ler() {
    local l k v
    ENV_VAL=()
    while IFS= read -r l || [[ -n $l ]]; do
        [[ $l =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
        k=${BASH_REMATCH[1]}; v=${BASH_REMATCH[2]}
        [[ $v == \"*\" && ${#v} -ge 2 ]] && v=${v:1:${#v}-2}
        ENV_VAL[$k]=$v
    done <"$ENV_FILE"
}
env_id()  { local s=${1//[^A-Za-z0-9]/_}; echo "$s"; }
env_get() {   # env_get CHAVE -> ENV_RES (só se o env estiver em uso)
    (( ENV_USAR )) && [[ -n ${ENV_VAL[$1]+x} ]] || return 1
    ENV_RES=${ENV_VAL[$1]}
    (( VERBOSE )) && printf '      %s[env] %s = %s%s\n' "$D" "$1" "$ENV_RES" "$N"
    return 0
}
ENV_SUJO=0
env_set() { ENV_VAL[$1]=$2; ENV_SUJO=1; log "ENV   $1=$2"; }
env_info() {   # data e n.º de virtualhosts do ficheiro env
    local n
    n=$(grep -c '^VH_.*_MIGRAR=' "$ENV_FILE" 2>/dev/null)
    echo "gravado em $(date -r "$ENV_FILE" '+%F %T'), ${n:-0} virtualhost(s)"
}
env_gravar() {
    (( ENV_GRAVAR )) || return 0
    local k vh=() g
    for g in "${ENV_GLOBAIS[@]}"; do ENV_VAL[$g]=${!g}; done
    for k in "${!ENV_VAL[@]}"; do [[ $k == VH_* ]] && vh+=("$k"); done
    {
        echo "# migrate-php-fpm env — gravado em $(date '+%F %T') ($( ((VERBOSE)) && echo 'modo verbose' || echo 'migração' ))"
        echo "# Pode ser editado à mão. Apagar este ficheiro (ou --novo-env) para começar do zero."
        echo "# Valores das ações dos parâmetros: manter | remover | padrao | valor:<novo valor>"
        echo
        echo "# ---- globais"
        for g in "${ENV_GLOBAIS[@]}"; do printf '%s="%s"\n' "$g" "${ENV_VAL[$g]}"; done
        local ant=""
        while IFS= read -r k; do
            [[ -z $k ]] && continue
            local id=${k#VH_}; id=${id%%__*}
            local f=${ENV_VAL[VH_${id}__FICHEIRO]}
            if [[ $id != "$ant" ]]; then echo; echo "# ---- ${ENV_VAL[VH_${id}__SITE]:-$id}${f:+  ($f)}"; ant=$id; fi
            printf '%s="%s"\n' "$k" "${ENV_VAL[$k]}"
        done < <(printf '%s\n' "${vh[@]}" | sort)
    } >"$ENV_FILE.tmp" && mv "$ENV_FILE.tmp" "$ENV_FILE" && chmod 600 "$ENV_FILE"
    ENV_SUJO=0
    ok "Ficheiro env gravado: $ENV_FILE"
}

# Decide o que fazer ao env existente (usar / novo / apagar / ignorar)
env_inicio() {
    (( VERBOSE )) && ENV_GRAVAR=1
    if [[ ! -f $ENV_FILE ]]; then
        [[ $ENV_ACAO == novo ]] && ENV_GRAVAR=1
        return 0
    fi
    local op=$ENV_ACAO
    if [[ -z $op ]] && (( NAO_INTERATIVO )); then op=usar; fi
    if [[ -z $op ]]; then
        echo "Existe o ficheiro env $ENV_FILE ($(env_info))."
        read -r -p "u=usar | n=criar novo | a=apagar | i=ignorar [u]: " op || op=u
        case "${op,,}" in n) op=novo ;; a) op=apagar ;; i) op=ignorar ;; *) op=usar ;; esac
    fi
    case $op in
        usar)
            env_ler; ENV_USAR=1
            local g; for g in "${ENV_GLOBAIS[@]}"; do [[ -n ${ENV_VAL[$g]} ]] && printf -v "$g" '%s' "${ENV_VAL[$g]}"; done
            ENV_MSG="a usar $ENV_FILE ($(env_info))" ;;
        novo)
            mv "$ENV_FILE" "$ENV_FILE.bak-$TS"; ENV_VAL=(); ENV_GRAVAR=1
            ENV_MSG="novo env (o anterior ficou em $ENV_FILE.bak-$TS)" ;;
        apagar)
            rm -f "$ENV_FILE"; ENV_VAL=()
            ENV_MSG="env apagado" ;;
        *)  ENV_MSG="env existente ignorado" ;;
    esac
}
ENV_MSG=""
env_inicio
for k in "${!CLI[@]}"; do printf -v "$k" '%s' "${CLI[$k]}"; done

SITES_AVAILABLE=${SITES_AVAILABLE:-$APACHE_DIR/sites-available}
SITES_ENABLED=${SITES_ENABLED:-$APACHE_DIR/sites-enabled}
SITES_AVAILABLE=${SITES_AVAILABLE%/}
SITES_ENABLED=${SITES_ENABLED%/}
if [[ -z $LOG_FILE ]]; then
    mkdir -p "$SCRIPT_DIR/logs"
    LOG_FILE="$SCRIPT_DIR/logs/migrate-php-fpm_$TS.log"
fi
: >>"$LOG_FILE" || { echo "Não é possível escrever no log $LOG_FILE"; exit 1; }
log "===== $SCRIPT_NAME $VERSION — início (dry-run=$DRY_RUN verbose=$VERBOSE env=$ENV_FILE) ====="
[[ -n $ENV_MSG ]] && info "Ficheiro env: $ENV_MSG"

for d in "$SITES_AVAILABLE" "$SITES_ENABLED"; do
    [[ -d $d ]] || { err "Pasta não encontrada: $d"; exit 1; }
done

# ---------------------------------------------------------------- deteção PHP
detetar_php() {
    local f
    if [[ -z $PHP_VER ]]; then
        for f in "$APACHE_DIR"/mods-enabled/php*.load; do
            [[ -e $f ]] || continue
            f=$(basename "$f" .load); PHP_VER=${f#php}
        done
    fi
    if [[ -z $PHP_VER ]] && command -v php >/dev/null 2>&1; then
        PHP_VER=$(php -r 'echo PHP_MAJOR_VERSION.".".PHP_MINOR_VERSION;' 2>/dev/null)
    fi
    if [[ ! $PHP_VER =~ ^[0-9]+\.[0-9]+$ ]]; then
        err "Não foi possível detetar a versão do PHP. Indique-a com --php X.Y"
        exit 1
    fi
    MOD_PHP="php$PHP_VER"
    FPM_SERVICE="php$PHP_VER-fpm"
    FPM_BIN="${FPM_BIN:-php-fpm$PHP_VER}"
    POOL_DIR=${POOL_DIR:-$PHP_ETC/$PHP_VER/fpm/pool.d}
    POOL_DIR=${POOL_DIR%/}
}

mod_php_ativo()   { [[ -e $APACHE_DIR/mods-enabled/$MOD_PHP.load ]]; }
fpm_instalado()   { command -v "$FPM_BIN" >/dev/null 2>&1; }
versao_cli()      { command -v php >/dev/null 2>&1 && php -r 'echo PHP_MAJOR_VERSION.".".PHP_MINOR_VERSION;' 2>/dev/null; }
pacote_instalado() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'; }
pacote_candidato() {   # versão candidata no apt ("(none)" = não existe; "?" = sem apt-cache)
    command -v apt-cache >/dev/null 2>&1 || { echo "?"; return; }
    LC_ALL=C apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/ {print $2; f=1} END {if (!f) print "(none)"}'
}
modulo_ativo()    { [[ -e $APACHE_DIR/mods-enabled/$1.load ]]; }

# ------------------------------------------------------------- validações
mostrar_linha() {   # mostrar_linha ficheiro nº
    local f=$1 n=$2
    [[ -r $f ]] || return 0
    printf '    %s→ %s, linha %s:%s\n' "$Y" "$f" "$n" "$N"
    awk -v n="$n" 'NR>=n-2 && NR<=n+2 { printf "      %s %5d | %s\n", (NR==n ? ">>" : "  "), NR, $0 }' "$f"
    log "LINHA $f:$n: $(sed -n "${n}p" "$f")"
}

validar_apache() {
    local out rc l
    command -v "$APACHECTL" >/dev/null 2>&1 || { err "$APACHECTL não encontrado"; return 1; }
    out=$($APACHECTL configtest 2>&1); rc=$?
    log "apache configtest (rc=$rc): $out"
    if (( rc == 0 )); then ok "Apache: sintaxe OK"; return 0; fi
    err "Apache: erro na configuração"
    printf '%s\n' "$out" | sed 's/^/    /'
    while IFS= read -r l; do
        [[ $l =~ line\ ([0-9]+)\ of\ ([^:]+) ]] && mostrar_linha "${BASH_REMATCH[2]}" "${BASH_REMATCH[1]}"
    done <<<"$out"
    return 1
}

validar_fpm() {
    local out rc l
    fpm_instalado || { warn "php-fpm $PHP_VER não está instalado — validação ignorada"; return 0; }
    out=$("$FPM_BIN" -t 2>&1); rc=$?
    log "php-fpm -t (rc=$rc): $out"
    if (( rc == 0 )); then ok "php-fpm $PHP_VER: sintaxe OK"; return 0; fi
    err "php-fpm $PHP_VER: erro na configuração"
    printf '%s\n' "$out" | sed 's/^/    /'
    while IFS= read -r l; do
        [[ $l =~ \[([^]:]+):([0-9]+)\] ]] && mostrar_linha "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
    done <<<"$out"
    return 1
}

validar_tudo() {
    titulo "Validação das configurações"
    local r=0
    validar_apache || r=1
    validar_fpm || r=1
    return $r
}

# ---------------------------------------------------------- pré-requisitos
verificar_requisitos() {
    titulo "Pré-requisitos"
    if ! command -v "$APACHECTL" >/dev/null 2>&1; then
        err "Apache ($APACHECTL) não encontrado."; return 1
    fi
    ok "Apache encontrado"
    if mod_php_ativo; then ok "mod_php ativo: $MOD_PHP"; else warn "mod_php ($MOD_PHP) não está ativo no Apache"; fi

    local cli; cli=$(versao_cli)
    [[ -n $cli && $cli != "$PHP_VER" ]] && warn "O PHP da linha de comando é $cli e o do Apache (mod_php) é $PHP_VER: o php-fpm usado é o $PHP_VER"
    if fpm_instalado; then
        local fv; fv=$("$FPM_BIN" -v 2>/dev/null | head -1)
        [[ $fv == PHP* ]] || fv=""
        ok "php-fpm $PHP_VER instalado ($FPM_BIN${fv:+ — ${fv%% (*}})"
        [[ -n $fv && $fv != *"PHP $PHP_VER."* ]] && warn "O $FPM_BIN não é da versão $PHP_VER: $fv"
        if servico is-active "$FPM_SERVICE" 2>/dev/null; then ok "Serviço $FPM_SERVICE ativo"
        else info "Serviço $FPM_SERVICE parado: arranca no primeiro reload (depois de criar o pool)"; fi
    else
        warn "php-fpm $PHP_VER NÃO está instalado (pacote php$PHP_VER-fpm, a mesma versão do PHP do Apache)."
        local cand; cand=$(pacote_candidato "php$PHP_VER-fpm")
        if [[ $cand == "(none)" || -z $cand ]]; then
            err "O pacote php$PHP_VER-fpm não está disponível nos repositórios configurados (apt-cache policy)."
            err "  Intervenção humana: acrescentar o repositório de onde veio o PHP $PHP_VER (ex. ppa:ondrej/php) e apt-get update."
            (( DRY_RUN )) || return 1
        elif perguntar_sn "Instalar php$PHP_VER-fpm${cand:+ ($cand)} (mesma versão do PHP do Apache)?" s AUTO_INSTALAR_FPM; then
            run "$APT_GET" install -y "php$PHP_VER-fpm" || { err "Falhou a instalação do php$PHP_VER-fpm"; return 1; }
            hash -r
            if fpm_instalado; then ok "php-fpm $PHP_VER instalado"
            elif (( ! DRY_RUN )); then err "php-fpm continua sem estar disponível"; return 1; fi
        else
            (( DRY_RUN )) || { err "Sem php-fpm $PHP_VER não é possível migrar."; return 1; }
        fi
    fi

    local m falta=()
    for m in proxy proxy_fcgi setenvif; do modulo_ativo "$m" || falta+=("$m"); done
    if (( ${#falta[@]} )); then
        warn "Módulos do Apache necessários e não ativos: ${falta[*]}"
        if perguntar_sn "Ativar com a2enmod ${falta[*]}?" s AUTO_ATIVAR_MODULOS; then
            run "$A2ENMOD" "${falta[@]}" || warn "a2enmod devolveu erro"
        fi
    else
        ok "Módulos proxy, proxy_fcgi e setenvif ativos"
    fi

    if [[ -e $APACHE_DIR/conf-enabled/php$PHP_VER-fpm.conf ]]; then
        info "conf php$PHP_VER-fpm ativa: os vhosts não migrados usam o pool por defeito (www) quando o mod_php for desativado"
    fi

    if [[ ! -d $POOL_DIR ]]; then
        warn "A pasta dos pools não existe: $POOL_DIR"
        if (( DRY_RUN )) && ! fpm_instalado; then info "(é criada pela instalação do php$PHP_VER-fpm)"
        elif perguntar_sn "Criar $POOL_DIR?" s AUTO_CRIAR_POOLDIR; then run mkdir -p "$POOL_DIR"; else return 1; fi
    fi
    local fpmconf="$PHP_ETC/$PHP_VER/fpm/php-fpm.conf"
    if [[ -r $fpmconf ]] && ! grep -Eq "^[[:space:]]*include[[:space:]]*=[[:space:]]*${POOL_DIR//./\\.}/" "$fpmconf"; then
        warn "O $fpmconf não inclui $POOL_DIR — os pools criados aí não serão carregados (verifique o include=)"
    fi

    carregar_envvars
    return 0
}

# Variáveis de ambiente exportadas no /etc/apache2/envvars (ex. Oracle)
ENVVARS_NOME=(); ENVVARS_VALOR=()
carregar_envvars() {
    ENVVARS_NOME=(); ENVVARS_VALOR=()
    local f="$APACHE_DIR/envvars" l n v
    [[ -r $f ]] || return 0
    while IFS= read -r l; do
        [[ $l =~ ^[[:space:]]*export[[:space:]]+([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
        n=${BASH_REMATCH[1]}; v=${BASH_REMATCH[2]}
        [[ $n =~ $ENV_REGEX ]] || continue
        v=${v%\"}; v=${v#\"}; v=${v%\'}; v=${v#\'}
        # remove referências a outras variáveis ($LD_LIBRARY_PATH, ${X}) que o php-fpm não expande
        v=$(sed -E 's/:?\$\{?[A-Za-z_][A-Za-z0-9_]*\}?//g; s/^://' <<<"$v")
        ENVVARS_NOME+=("$n"); ENVVARS_VALOR+=("$v")
    done <"$f"
    if (( ${#ENVVARS_NOME[@]} )); then
        info "Variáveis de ambiente no $f a propor nos pools: ${ENVVARS_NOME[*]}"
        if [[ " ${ENVVARS_NOME[*]} " == *" LD_LIBRARY_PATH "* ]]; then
            warn "LD_LIBRARY_PATH: o env[] do pool não chega para o processo master carregar o oci8."
            warn "  A análise (Analisar / opção A) verifica se o $FPM_SERVICE encontra as bibliotecas do cliente Oracle."
        fi
    fi
}

# ----------------------------------------------------- php.ini e extensões
# Onde se faz cada operação: no menu é a opção; sem perguntas (portal) é a ação com o mesmo nome
onde() {   # onde nº
    if (( ! NAO_INTERATIVO )); then echo "opção $1"; return; fi
    case $1 in
        2) echo 'ação "Marcar não usados"' ;;
        5) echo 'ação "php.ini / extensões"' ;;
        7) echo 'ação "Desativar mod_php"' ;;
    esac
}

# Diretivas ativas de um php.ini: chave<US>valor para comparar<US>valor para mostrar.
# Como o PHP: sem aspas, espaços, CR nem comentários; On=Yes=True=1 e Off=No=False=None=0=vazio; se repetida vale a última.
# As extensões saem uma por linha, só com o nome (oci8.so = oci8 = /caminho/oci8.so).
_ini_valores() {
    [[ -r $1 ]] || return 0
    awk '
        function apara(t) { sub(/^[ \t]+/, "", t); sub(/[ \t]+$/, "", t); return t }
        { sub(/\r$/, "") }
        /^[ \t]*([;#[]|$)/ { next }
        {
            i = index($0, "="); if (!i) next
            k = apara(substr($0, 1, i - 1)); v = apara(substr($0, i + 1))
            q = substr(v, 1, 1)
            if (q == "\"" || q == "\047") {
                resto = substr(v, 2); j = index(resto, q)
                if (j && apara(substr(resto, j + 1)) ~ /^(;.*)?$/) v = substr(resto, 1, j - 1)
            } else { sub(/;.*$/, "", v); v = apara(v) }
            if (k == "extension" || k == "zend_extension") {
                sub(/^.*\//, "", v); sub(/\.so$/, "", v)
                if (v != "") ext[k "\037" v] = v
                next
            }
            c = tolower(v)
            if (c ~ /^(on|yes|true)$/) c = "1"; else if (c ~ /^(off|no|false|none|0)$/) c = ""; else c = v
            cmp[k] = c; val[k] = v
        }
        END {
            for (k in cmp) printf "%s\037%s\037%s\n", k, cmp[k], val[k]
            for (e in ext) { split(e, p, "\037"); printf "%s\037%s\037%s\n", p[1], ext[e], ext[e] }
        }' "$1"
}

# Diferenças reais entre apache2/php.ini e fpm/php.ini -> INI_K, INI_A, INI_F (diretiva e os dois valores)
# e INI_EXT (extensões que o mod_php carrega pelo php.ini e o fpm não carrega, nem pelo conf.d)
ini_diferencas() {   # apache2/php.ini fpm/php.ini
    INI_K=(); INI_A=(); INI_F=(); INI_EXT=()
    local -A ca=() va=() cf=() vf=() todas=() ea=() ef=() da=() df=()
    local k c v f nd='(não definido)' sep=$'\037'
    while IFS=$sep read -r k c v; do
        if [[ $k == *extension ]]; then ea[$k $v]=1; else ca[$k]=$c; va[$k]=$v; todas[$k]=1; fi
    done < <(_ini_valores "$1")
    while IFS=$sep read -r k c v; do
        if [[ $k == *extension ]]; then ef[$k $v]=1; else cf[$k]=$c; vf[$k]=$v; todas[$k]=1; fi
    done < <(_ini_valores "$2")
    for f in "$(dirname "$1")"/conf.d/*.ini; do
        while IFS=$sep read -r k c v; do [[ $k == *extension ]] && da[$k $v]=1; done < <(_ini_valores "$f")
    done
    for f in "$(dirname "$2")"/conf.d/*.ini; do
        while IFS=$sep read -r k c v; do [[ $k == *extension ]] && df[$k $v]=1; done < <(_ini_valores "$f")
    done
    while IFS= read -r k; do
        [[ -n $k ]] || continue
        [[ -n ${ca[$k]+x} && -n ${cf[$k]+x} && ${ca[$k]} == "${cf[$k]}" ]] && continue
        INI_K+=("$k")
        if [[ ${k,,} =~ (_pw|password|passwd|secret)$ || ${va[$k]-}${vf[$k]-} == *auth=* ]]; then   # não mostra passwords
            INI_A+=("$( [[ -n ${ca[$k]+x} ]] && echo '***' || echo "$nd")"); INI_F+=("$( [[ -n ${cf[$k]+x} ]] && echo '***' || echo "$nd")")
        else INI_A+=("${va[$k]-$nd}"); INI_F+=("${vf[$k]-$nd}"); fi
    done < <(printf '%s\n' "${!todas[@]}" | sort)
    while IFS= read -r k; do
        [[ -n $k && -z ${ef[$k]-}${df[$k]-} ]] || continue
        INI_K+=("${k%% *}"); INI_A+=("${k#* }"); INI_F+=("(não carregada)"); INI_EXT+=("${k#* }")
    done < <(printf '%s\n' "${!ea[@]}" | sort)
    while IFS= read -r k; do
        [[ -n $k && -z ${ea[$k]-}${da[$k]-} ]] || continue
        INI_K+=("${k%% *}"); INI_A+=("(não carregada)"); INI_F+=("${k#* }")
    done < <(printf '%s\n' "${!ef[@]}" | sort)
}

# Copia o php.ini com backup, valida o php-fpm e repõe o anterior se houver erro
copiar_ini() {   # apache2/php.ini fpm/php.ini
    local bak="$2.bak-$TS" l
    if ! run cp -p "$2" "$bak"; then err "Não consegui guardar a cópia $bak: nada foi alterado"; return 1; fi
    if ! run cp "$1" "$2"; then err "Falhou a cópia para $2"; run cp -p "$bak" "$2"; return 1; fi
    (( DRY_RUN )) && return 0
    if ! validar_fpm; then
        run cp -p "$bak" "$2"
        err "O php-fpm não aceita este php.ini: reposto o anterior"; return 1
    fi
    ok "fpm/php.ini substituído pelo do apache2 (backup $bak)"
    if fpm_instalado; then
        while IFS= read -r l; do warn "$l"; done < <("$FPM_BIN" -t 2>&1 | grep -i 'unable to load dynamic library' | cut -c1-300)
    fi
    warn "Só fica ativo depois do reload do $FPM_SERVICE"
}

comparar_ini() {
    titulo "php.ini e extensões: apache2 vs fpm (PHP $PHP_VER)"
    local ia="$PHP_ETC/$PHP_VER/apache2/php.ini" if_="$PHP_ETC/$PHP_VER/fpm/php.ini" i rc=0
    if [[ ! -r $ia || ! -r $if_ ]]; then warn "Não encontrei $ia e/ou $if_"; return 0; fi
    ini_diferencas "$ia" "$if_"
    if (( ${#INI_K[@]} )); then
        warn "Diferenças entre os php.ini (com o php-fpm passa a valer o fpm/php.ini):"
        tbl_init "Diretiva|apache2/php.ini|fpm/php.ini"
        for i in "${!INI_K[@]}"; do tbl_add "${INI_K[i]}|${INI_A[i]//|/¦}|${INI_F[i]//|/¦}"; done
        tbl_show
        if perguntar_sn "Copiar o apache2/php.ini para o fpm/php.ini (com backup)?" n AUTO_COPIAR_INI; then
            copiar_ini "$ia" "$if_" || rc=1
        fi
    else
        ok "Os dois php.ini têm os mesmos valores"
    fi

    local da="$PHP_ETC/$PHP_VER/apache2/conf.d" df="$PHP_ETC/$PHP_VER/fpm/conf.d" e falta=()
    if [[ -d $da && -d $df ]]; then
        for e in "$da"/*.ini; do
            [[ -e $e ]] || continue
            [[ -e $df/$(basename "$e") ]] || falta+=("$(basename "$e")")
        done
        if (( ${#falta[@]} )); then
            warn "Extensões ativas no apache2 e não no fpm: ${falta[*]}"
            if perguntar_sn "Ativar estas extensões no fpm (mesmo link do apache2)?" s AUTO_EXTENSOES; then
                for e in "${falta[@]}"; do
                    if [[ -L $da/$e ]]; then run ln -s "$(readlink "$da/$e")" "$df/$e"; else run cp -p "$da/$e" "$df/$e"; fi
                done
                ok "Extensões ativadas no fpm (é preciso reload do $FPM_SERVICE)"
            fi
        else
            ok "As mesmas extensões estão ativas no apache2 e no fpm"
        fi
    fi
    return $rc
}

# ------------------------------------------------------------ sites
AV_LIST=(); EN_LIST=(); declare -A EN_MAP=(); EN_ALVO=()
carregar_sites() {
    AV_LIST=(); EN_LIST=(); EN_ALVO=(); EN_MAP=()
    local f alvo avr
    avr=$(readlink -f "$SITES_AVAILABLE")
    for f in "$SITES_AVAILABLE"/*; do
        [[ -f $f ]] || continue
        case $f in *.bak-*|*.delete|*~) continue ;; esac
        AV_LIST+=("$(basename "$f")")
    done
    for f in "$SITES_ENABLED"/*; do
        [[ -e $f || -L $f ]] || continue
        EN_LIST+=("$(basename "$f")")
        alvo=$(readlink -f "$f")
        EN_ALVO+=("$alvo")
        [[ $(dirname "$alvo") == "$avr" ]] && EN_MAP[$(basename "$alvo")]=$(basename "$f")
    done
}

# analisar_vhost ficheiro -> arrays B_* (blocos), P_* (php_*), E_* (SetEnv)
analisar_vhost() {
    B_START=(); B_END=(); B_ADDR=(); B_SN=(); B_SA=(); B_DR=(); B_FPM=(); B_DEST=()
    P_LINE=(); P_BLOCK=(); P_DIR=(); P_NAME=(); P_VAL=()
    E_LINE=(); E_BLOCK=(); E_NAME=(); E_VAL=()
    local tag a b c d rest
    while IFS='|' read -r tag a b c d rest; do
        case $tag in
            BS)  B_START[a]=$b; B_ADDR[a]=$c; B_FPM[a]=0 ;;
            BE)  B_END[a]=$b ;;
            SN)  B_SN[a]=$b ;;
            SA)  B_SA[a]="${B_SA[a]:+${B_SA[a]} }$b" ;;
            DR)  B_DR[a]=$b ;;
            PHP) P_LINE+=("$a"); P_BLOCK+=("$b"); P_DIR+=("$c"); P_NAME+=("$d"); P_VAL+=("$rest") ;;
            ENV) E_LINE+=("$a"); E_BLOCK+=("$b"); E_NAME+=("$c"); E_VAL+=("$d${rest:+|$rest}") ;;
            FPM) B_FPM[b]=1; [[ -z ${B_DEST[b]} ]] && B_DEST[b]=$c ;;
        esac
    done < <(awk '
        function trim(s) { gsub(/^[ \t]+|[ \t\r]+$/, "", s); return s }
        { t = trim($0); lt = tolower(t) }
        t == "" || substr(t, 1, 1) == "#" { next }
        lt ~ /^<virtualhost[ \t>]/ {
            b++; addr = t; sub(/^<[^ \t>]+[ \t]*/, "", addr); sub(/>.*$/, "", addr)
            inb = 1; print "BS|" b "|" NR "|" addr; next }
        lt ~ /^<\/virtualhost>/ { if (inb) print "BE|" b "|" NR; inb = 0; next }
        lt ~ /^servername[ \t]/   { if (inb) { split(t, a, /[ \t]+/); print "SN|" b "|" a[2] }; next }
        lt ~ /^serveralias[ \t]/  { if (inb) { v = t; sub(/^[^ \t]+[ \t]+/, "", v); print "SA|" b "|" v }; next }
        lt ~ /^documentroot[ \t]/ { if (inb) { v = t; sub(/^[^ \t]+[ \t]+/, "", v); gsub(/"/, "", v); sub(/\/$/, "", v); print "DR|" b "|" v }; next }
        lt ~ /^php_(admin_)?(value|flag)[ \t]/ {
            split(t, a, /[ \t]+/); v = t; sub(/^[^ \t]+[ \t]+[^ \t]+[ \t]*/, "", v)
            print "PHP|" NR "|" (inb ? b : 0) "|" tolower(a[1]) "|" a[2] "|" v; next }
        lt ~ /^setenv[ \t]/ {
            split(t, a, /[ \t]+/); v = t; sub(/^[^ \t]+[ \t]+[^ \t]+[ \t]*/, "", v)
            print "ENV|" NR "|" (inb ? b : 0) "|" a[2] "|" v; next }
        (lt ~ /sethandler/ && lt ~ /proxy:(unix:|fcgi:)/) || (lt ~ /^proxypassmatch[ \t].*php/ && lt ~ /fcgi:\/\//) {
            d = ""      # socket ou endereço:porta do pool
            if (match(t, /unix:[^|" \t]+/)) d = substr(t, RSTART + 5, RLENGTH - 5)
            else if (match(t, /fcgi:\/\/[^\/" \t|]+/)) d = substr(t, RSTART + 7, RLENGTH - 7)
            print "FPM|" NR "|" (inb ? b : 0) "|" d; next }
    ' "$1")
}

# Agrupa os blocos <VirtualHost> pelo ServerName (80 + 443 = um pool)
GRUPOS=(); declare -A G_BLOCOS=()
agrupar() {
    GRUPOS=(); G_BLOCOS=()
    local b k
    for b in "${!B_START[@]}"; do
        k=${B_SN[b]:-${B_SA[b]%% *}}; k=${k:-"(sem ServerName)"}
        [[ -z ${G_BLOCOS[$k]+x} ]] && { GRUPOS+=("$k"); G_BLOCOS[$k]=""; }
        G_BLOCOS[$k]+="$b "
    done
}

# ---- pools existentes: que pool atende um socket ou endereço
_destino_norm() {   # socket ou endereço:porta -> forma comparável
    local d=$1
    if [[ $d == /* ]]; then
        [[ -e $d ]] && d=$(readlink -f "$d")
        [[ $d == /var/run/* ]] && d=${d#/var}
    elif [[ $d =~ ^((localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]|\*):)?([0-9]+)$ ]]; then d=":${BASH_REMATCH[3]}"; fi
    echo "$d"
}
POOLS_LISTA=()       # destino|nome|ficheiro|versão do PHP
carregar_pools() {
    POOLS_LISTA=()
    local f n l v
    local -A vistos=()
    for f in "$PHP_ETC"/*/fpm/pool.d/*.conf "$POOL_DIR"/*.conf; do
        [[ -r $f && -z ${vistos[$f]} ]] || continue
        vistos[$f]=1; v=$PHP_VER
        [[ $f == "$PHP_ETC"/*/fpm/* ]] && { v=${f#"$PHP_ETC"/}; v=${v%%/*}; }
        while IFS='|' read -r n l; do
            [[ -n $l ]] && POOLS_LISTA+=("$(_destino_norm "${l//\$pool/$n}")|$n|$f|$v")
        done < <(awk '
            { sub(/\r$/, ""); t = $0; gsub(/^[ \t]+|[ \t]+$/, "", t) }
            t ~ /^\[.*\]/ { n = t; sub(/^\[/, "", n); sub(/\].*$/, "", n); next }
            t ~ /^listen[ \t]*=/ { sub(/^[^=]*=[ \t]*/, "", t); sub(/[ \t]*;.*$/, "", t); gsub(/["\047]/, "", t); print n "|" t }' "$f")
    done
}
# -> PD_NOME, PD_FICH, PD_VER e PD_SIT (ok | sem_pool | parado | desconhecido)
pool_do_destino() {   # socket ou endereço:porta (depois de carregar_pools)
    PD_NOME=""; PD_FICH=""; PD_VER=""; PD_SIT=desconhecido
    [[ -z $1 || $1 == *'$'* ]] && return 0       # variável do Apache: não dá para saber
    local d l; d=$(_destino_norm "$1")
    for l in "${POOLS_LISTA[@]}"; do
        [[ ${l%%|*} == "$d" ]] || continue
        IFS='|' read -r _ PD_NOME PD_FICH PD_VER <<<"$l"; PD_SIT=ok
        [[ $1 == /* && ! -S $1 ]] && PD_SIT=parado
        return 0
    done
    [[ $d == /* || $d == :* ]] && PD_SIT=sem_pool  # endereço de outro servidor: desconhecido
    return 0
}

estado_vhost() {   # depois de analisar_vhost: devolve texto do estado
    local b fpm=0 dr=0
    for b in "${!B_START[@]}"; do
        [[ ${B_FPM[b]} == 1 ]] && fpm=1
        [[ -n ${B_DR[b]} ]] && dr=1
    done
    if (( fpm )); then echo "php-fpm"; elif (( ${#P_LINE[@]} )); then echo "mod_php (diretivas)"
    elif (( dr )); then echo "mod_php"; elif (( ${#B_START[@]} == 0 )); then echo "sem VirtualHost"
    else echo "sem DocumentRoot"; fi
}

# ---------------------------------------------------------- 1) validar
validar_vhosts() {
    titulo "VirtualHosts: sites-available vs sites-enabled"
    carregar_sites
    info "sites-available: $SITES_AVAILABLE (${#AV_LIST[@]} ficheiros)"
    info "sites-enabled:   $SITES_ENABLED (${#EN_LIST[@]} entradas)"
    tbl_init "Ficheiro|Enabled|ServerName|Portas|DocumentRoot|php_*|Estado"
    local f b sn portas dr en dr_ok
    for f in "${AV_LIST[@]}"; do
        analisar_vhost "$SITES_AVAILABLE/$f"
        sn=""; portas=""; dr=""
        for b in "${!B_START[@]}"; do
            [[ -z $sn ]] && sn=${B_SN[b]}
            portas+="${B_ADDR[b]##*:} "
            [[ -z $dr ]] && dr=${B_DR[b]}
        done
        en=${EN_MAP[$f]:+sim}; en=${en:-NÃO}
        dr_ok=$dr; [[ -n $dr && ! -d $dr ]] && dr_ok="$dr (não existe!)"
        tbl_add "$f|$en|${sn:--}|${portas% }|${dr_ok:--}|${#P_LINE[@]}|$(estado_vhost)"
    done
    tbl_show
    local i outros=0
    for i in "${!EN_LIST[@]}"; do
        local alvo=${EN_ALVO[i]}
        if [[ ! -e $alvo ]]; then
            warn "sites-enabled/${EN_LIST[i]}: link quebrado (→ $alvo)"; outros=1
        elif [[ $(dirname "$alvo") != "$(readlink -f "$SITES_AVAILABLE")" ]]; then
            warn "sites-enabled/${EN_LIST[i]} não aponta para o sites-available (→ $alvo)"; outros=1
        fi
    done
    (( outros )) || ok "Todas as entradas do sites-enabled apontam para o sites-available"
    local nao=0
    for f in "${AV_LIST[@]}"; do [[ -z ${EN_MAP[$f]} ]] && ((nao++)); done
    (( nao )) && info "$nao ficheiro(s) no sites-available sem estar no sites-enabled (opção 2 para marcar como .delete)"
}

# ---------------------------------------------------------- 2) .delete
marcar_delete() {
    titulo "Não usados (sites-available sem sites-enabled)"
    carregar_sites
    local f lista=() existentes=()
    for f in "${AV_LIST[@]}"; do [[ -z ${EN_MAP[$f]} ]] && lista+=("$f"); done
    for f in "$SITES_AVAILABLE"/*.delete; do [[ -e $f ]] && existentes+=("$(basename "$f")"); done
    if (( ${#existentes[@]} )); then
        info "Já marcados como .delete:"
        tbl_init "Ficheiro"; for f in "${existentes[@]}"; do tbl_add "$f"; done; tbl_show
    fi
    if (( ${#lista[@]} == 0 )); then ok "Não há ficheiros por marcar"; return 0; fi
    tbl_init "Ficheiro|ServerName|DocumentRoot"
    local b sn dr
    for f in "${lista[@]}"; do
        analisar_vhost "$SITES_AVAILABLE/$f"; sn=""; dr=""
        for b in "${!B_START[@]}"; do [[ -z $sn ]] && sn=${B_SN[b]}; [[ -z $dr ]] && dr=${B_DR[b]}; done
        tbl_add "$f|${sn:--}|${dr:--}"
    done
    tbl_show
    local op
    if (( NAO_INTERATIVO )); then
        op=n; [[ $AUTO_MARCAR_DELETE == s ]] && op=t
        info "Marcar como .delete: $([[ $op == t ]] && echo todos || echo nenhum) (auto)"
    else
        read -r -p "Marcar como .delete: t=todos | u=um a um | n=nenhum [n]: " op || op=n
    fi
    case "${op,,}" in
        t) for f in "${lista[@]}"; do _marcar "$f"; done ;;
        u) for f in "${lista[@]}"; do perguntar_sn "Marcar $f como $f.delete?" n && _marcar "$f"; done ;;
        *) info "Nada alterado" ;;
    esac
}
_marcar() {
    local f="$SITES_AVAILABLE/$1"
    if [[ -e $f.delete ]]; then warn "$1.delete já existe — ignorado"; return; fi
    run mv "$f" "$f.delete" && ok "$1 → $1.delete"
    RES_FICH+=("$1"); RES_SITE+=("-"); RES_POOL+=("-"); RES_ESTADO+=("marcado .delete"); RES_NOTA+=("$1.delete")
}

# ---------------------------------------------------------- 3/4) migração
RES_FICH=(); RES_SITE=(); RES_POOL=(); RES_ESTADO=(); RES_NOTA=()
declare -A NOMES_USADOS=()
POOL_ORD=(); declare -A POOL_LINHA=() POOL_COM=()

resumo_add() { RES_FICH+=("$1"); RES_SITE+=("$2"); RES_POOL+=("$3"); RES_ESTADO+=("$4"); RES_NOTA+=("$5"); log "RESUMO $1 | $2 | $3 | $4 | $5"; }

pool_set() {   # pool_set chave linha comentário
    [[ -z ${POOL_LINHA[$1]+x} ]] && POOL_ORD+=("$1")
    POOL_LINHA[$1]=$2; POOL_COM[$1]=$3
}

nome_curto() {
    local n=${1,,}
    n=${n#www.}; n=${n%%.*}; n=${n//[^a-z0-9_-]/-}
    echo "${n:-site}"
}

nome_em_uso() {   # nome
    local sock="$RUN_DIR/php$PHP_VER-fpm-$1.sock"
    [[ -n ${NOMES_USADOS[$1]} ]] && return 0
    [[ -e $POOL_DIR/$1.conf ]] && return 0
    grep -qsF -- "$sock" "$POOL_DIR"/*.conf && return 0
    return 1
}

# Nome do pool proposto: o do env (se livre), senão do ServerName; se já existir, acrescenta o domínio ou um número.
NOME_PROPOSTO=""; NOME_AVISO=""
propor_nome() {   # rotulo prefixo_env
    local rotulo=$1 vh=$2 nome k=2 base dom
    NOME_AVISO=""
    nome=$(nome_curto "$rotulo")
    if [[ -n $vh ]] && env_get "${vh}POOL" && [[ $ENV_RES =~ ^[A-Za-z0-9._-]+$ ]]; then
        if nome_em_uso "$ENV_RES"; then NOME_AVISO="O nome '$ENV_RES' do env já está em uso — proposto outro"; else nome=$ENV_RES; fi
    fi
    if nome_em_uso "$nome"; then
        NOME_AVISO="O nome '$nome' já está em uso (pool.d ou socket)"
        base=$nome
        dom=$(cut -d. -f2 <<<"${rotulo,,}"); [[ ${rotulo,,} == www.* ]] && dom=$(cut -d. -f3 <<<"${rotulo,,}")
        dom=${dom//[^a-z0-9_-]/-}
        nome="$base-$dom"; [[ -z $dom || $dom == "$base" ]] && nome="$base-2"
        while nome_em_uso "$nome"; do nome="$base-$k"; ((k++)); done
        NOME_AVISO+=": proposto '$nome'"
    fi
    NOME_PROPOSTO=$nome
}

base_de_docroot() {
    if [[ $1 =~ ^/var/([^/]+) ]]; then echo "/var/${BASH_REMATCH[1]}"; else echo "$BASE_PADRAO"; fi
}

linha_fpm() {   # diretiva nome valor -> linha no formato php-fpm
    local dir=$1 n=$2 v=$3 tipo
    case $dir in
        php_value)       tipo=$( ((CONVERTER_PARA_ADMIN)) && echo php_admin_value || echo php_value ) ;;
        php_flag)        tipo=$( ((CONVERTER_PARA_ADMIN)) && echo php_admin_flag  || echo php_flag ) ;;
        *)               tipo=$dir ;;
    esac
    [[ $tipo == *flag ]] && v=${v,,}
    [[ -z $v ]] && v='""'
    echo "$tipo[$n] = $v"
}

# Altera o vhost: comenta as linhas indicadas e insere o bloco do handler antes de </VirtualHost>
gerar_vhost() {   # origem destino "linhas a comentar" "linhas </VirtualHost>" "bloco"
    BLOCO_HANDLER="$5" awk -v cl=" $3 " -v il=" $4 " '
        index(il, " " NR " ") > 0 {
            ind = $0; sub(/[^ \t].*$/, "", ind)
            n = split(ENVIRON["BLOCO_HANDLER"], h, "\n")
            for (i = 1; i <= n; i++) print ind "    " h[i]
        }
        index(cl, " " NR " ") > 0 {
            m = match($0, /[^ \t]/); print substr($0, 1, m - 1) "#MIGRADO-FPM# " substr($0, m); next
        }
        { print }' "$1" >"$2"
}

# .htaccess com php_value/php_flag -> .user.ini (lido pelo php-fpm, mesma pasta)
HT_LISTA=()
procurar_htaccess() {   # docroot
    HT_LISTA=()
    [[ -n $1 && -d $1 ]] || return 0
    mapfile -t HT_LISTA < <(find "$1" -xdev -type f -name .htaccess -exec \
        grep -lEi '^[[:space:]]*php_(admin_)?(value|flag)[[:space:]]' {} + 2>/dev/null)
}
converter_htaccess() {   # ficheiro .htaccess (aplica)
    local ht=$1 dir ui
    dir=$(dirname "$ht"); ui="$dir/.user.ini"
    run cp -p "$ht" "$ht.bak-$TS" || return 1
    [[ -e $ui ]] && run cp -p "$ui" "$ui.bak-$TS"
    if (( ! DRY_RUN )); then
        {
            echo "; migrate-php-fpm $TS: convertido de $ht"
            awk '{ t = $0; sub(/^[ \t]+/, "", t) }
                 tolower(t) ~ /^php_(admin_)?(value|flag)[ \t]/ {
                    split(t, a, /[ \t]+/); v = t; sub(/^[^ \t]+[ \t]+[^ \t]+[ \t]*/, "", v)
                    print a[2] " = " v }' "$ht"
        } >>"$ui"
        chown --reference="$ht" "$ui" 2>/dev/null; chmod 644 "$ui"
        sed -i -E 's/^([[:space:]]*)(php_(admin_)?(value|flag)[[:space:]])/\1#MIGRADO-FPM# \2/I' "$ht"
    fi
    log "HTACCESS $ht -> $ui"
    ok ".htaccess convertido: $ht → $ui"
}

# Migra um grupo (ServerName) de um ficheiro. Devolve 2 para abortar tudo.
migrar_grupo() {   # ficheiro entrada_enabled chave primeiro(1/0)
    local f=$1 en=$2 key=$3 primeiro=$4
    local fb; fb=$(basename "$f")
    analisar_vhost "$f"; agrupar
    local blocos=${G_BLOCOS[$key]}
    [[ -z $blocos ]] && { warn "Grupo $key não encontrado em $f"; return 0; }

    local b sn="" sas="" dr="" portas="" fpm=0 fins=""
    for b in $blocos; do
        [[ -z $sn ]] && sn=${B_SN[b]}
        [[ -n ${B_SA[b]} ]] && sas+="${B_SA[b]} "
        [[ -z $dr ]] && dr=${B_DR[b]}
        portas+="${B_ADDR[b]} "
        [[ ${B_FPM[b]} == 1 ]] && fpm=1
        [[ -n ${B_END[b]} ]] && fins+="${B_END[b]} "
    done
    sas=$(tr ' ' '\n' <<<"$sas" | awk 'NF && !s[$0]++' | xargs)
    local rotulo=${sn:-$key}

    titulo "VirtualHost $rotulo"
    tbl_init "Campo|Valor"
    tbl_add "Ficheiro|$f"
    tbl_add "sites-enabled|$SITES_ENABLED/$en"
    tbl_add "ServerName|${sn:--}"
    tbl_add "ServerAlias|${sas:--}"
    tbl_add "VirtualHost|${portas% }"
    tbl_add "DocumentRoot|${dr:--}$([[ -n $dr && ! -d $dr ]] && echo ' (não existe neste servidor!)')"
    tbl_show

    if (( fpm )); then
        ok "Já tem SetHandler para o php-fpm — já migrado."
        resumo_add "$fb" "$rotulo" "-" "já migrado" ""
        return 0
    fi

    # diretivas php_* deste grupo (+ as que estão fora de <VirtualHost>, no primeiro grupo)
    local i pidx=() eidx=()
    for i in "${!P_LINE[@]}"; do
        if [[ " $blocos " == *" ${P_BLOCK[i]} "* ]] || { [[ ${P_BLOCK[i]} == 0 ]] && (( primeiro )); }; then pidx+=("$i"); fi
    done
    for i in "${!E_LINE[@]}"; do
        [[ " $blocos " == *" ${E_BLOCK[i]} "* ]] && eidx+=("$i")
    done

    local id; id=$(env_id "$rotulo")
    local vh="VH_${id}__"
    env_set "${vh}SITE" "$rotulo"
    env_set "${vh}FICHEIRO" "$f"
    local op def

    # ---- migrar este virtualhost?
    local envmig=""; env_get "${vh}MIGRAR" && envmig=$ENV_RES
    def=s; [[ -z $dr ]] && (( ${#pidx[@]} == 0 )) && def=n
    if [[ -z $dr ]] && (( ${#pidx[@]} == 0 )); then
        info "Sem DocumentRoot nem diretivas PHP (redirect/proxy?) — não precisa de php-fpm."
    fi
    if (( AUTO )); then
        def=${envmig:-$def}
        if [[ $def != s ]]; then
            env_set "${vh}MIGRAR" n
            resumo_add "$fb" "$rotulo" "-" "ignorado" "$( [[ -z $dr ]] && echo 'sem DocumentRoot' || echo 'env: MIGRAR=n' )"; return 0
        fi
        env_set "${vh}MIGRAR" s
    else
        def=${envmig:-n}
        local hint="[s/N/a=abortar]"; [[ $def == s ]] && hint="[S/n/a=abortar]"
        while true; do
            read -r -p "Existe no sites-enabled o portal ${W}$rotulo${N}. Migrar para php-fpm? $hint " op || op=a
            op=${op:-$def}
            log "PERGUNTA migrar $rotulo -> $op"
            case "${op,,}" in
                s|sim) env_set "${vh}MIGRAR" s; break ;;
                n|nao|não) env_set "${vh}MIGRAR" n; resumo_add "$fb" "$rotulo" "-" "ignorado" "pelo utilizador"; return 0 ;;
                a) return 2 ;;
            esac
        done
    fi

    # ---- nome do pool (único)
    local nome sec=$rotulo
    propor_nome "$rotulo" "$vh"; nome=$NOME_PROPOSTO
    [[ -n $NOME_AVISO ]] && warn "$NOME_AVISO"
    if (( ! AUTO )); then
        while true; do
            perguntar "Nome do pool (ficheiro $POOL_DIR/<nome>.conf)" "$nome"
            if [[ ! $RESPOSTA =~ ^[A-Za-z0-9._-]+$ ]]; then warn "Nome inválido (use letras, números, . _ -)"; continue; fi
            if [[ $RESPOSTA != "$nome" ]] && nome_em_uso "$RESPOSTA"; then warn "'$RESPOSTA' já existe — escolha outro"; continue; fi
            nome=$RESPOSTA; break
        done
    fi
    env_set "${vh}POOL" "$nome"
    grep -qsxF -- "[$sec]" "$POOL_DIR"/*.conf && sec=$nome
    local sock="$RUN_DIR/php$PHP_VER-fpm-$nome.sock"
    local errlog="$PHP_LOG_DIR/$nome.php.error.log"
    local pool_file="$POOL_DIR/$nome.conf"

    # ---- parâmetros do pool
    POOL_ORD=(); POOL_LINHA=(); POOL_COM=()
    pool_set log_errors "php_admin_flag[log_errors] = on" "padrão"
    pool_set error_log  "php_admin_value[error_log] = $errlog" "padrão"
    local base_inc std_inc=""
    if (( INCLUDE_PATH_PADRAO )); then
        base_inc=$(base_de_docroot "$dr")
        std_inc=${INCLUDE_PATH_TEMPLATE//\{BASE\}/$base_inc}
        pool_set include_path "php_admin_value[include_path] = \"$std_inc\"" "padrão (base $base_inc, do DocumentRoot)"
    fi

    local comentar="" linha acao chave
    if (( ${#pidx[@]} )); then
        echo
        info "Diretivas do mod_php a retirar do vhost (dão erro sem o mod_php) e a passar para o pool:"
        tbl_init "Linha|Apache (mod_php)|php-fpm (pool)"
        for i in "${pidx[@]}"; do
            tbl_add "${P_LINE[i]}|${P_DIR[i]} ${P_NAME[i]} ${P_VAL[i]}|$(linha_fpm "${P_DIR[i]}" "${P_NAME[i]}" "${P_VAL[i]}")"
        done
        tbl_show
    fi
    for i in "${pidx[@]}"; do
        comentar+="${P_LINE[i]} "
        linha=$(linha_fpm "${P_DIR[i]}" "${P_NAME[i]}" "${P_VAL[i]}")
        local orig="${P_DIR[i]} ${P_NAME[i]} ${P_VAL[i]}"
        chave="${vh}P_$(env_id "${P_NAME[i]}")"
        acao=manter; env_get "$chave" && acao=$ENV_RES
        if (( ! AUTO )); then
            echo
            printf '  %s[linha %s]%s %s\n' "$D" "${P_LINE[i]}" "$N" "$orig"
            printf '      → %s%s%s\n' "$G" "$linha" "$N"
            local extra=""
            if [[ ${P_NAME[i]} == include_path && -n $std_inc ]]; then
                printf '      padrão: php_admin_value[include_path] = "%s"\n' "$std_inc"
                extra=" | p=usar o padrão"
            fi
            [[ $acao != manter ]] && printf '      %sno env: %s%s\n' "$Y" "$acao" "$N"
            while true; do
                read -r -p "      Enter=$( [[ $acao == manter ]] && echo 'manter igual' || echo "$acao (env)" ) | m=manter | e=editar | r=remover$extra | a=abortar: " op || op=""
                case "${op,,}" in
                    "") break ;;
                    m)  acao=manter; break ;;
                    p)  [[ -n $extra ]] && { acao=padrao; break; } ;;
                    e)  local atual=${P_VAL[i]}; [[ $acao == valor:* ]] && atual=${acao#valor:}
                        perguntar "      Novo valor de ${P_NAME[i]}" "$atual"; acao="valor:$RESPOSTA"; break ;;
                    r)  acao=remover; break ;;
                    a)  return 2 ;;
                esac
            done
        fi
        case $acao in
            padrao)  [[ -n $std_inc ]] && pool_set include_path "php_admin_value[include_path] = \"$std_inc\"" "padrão" ;;
            remover) [[ ${P_NAME[i]} == include_path ]] && unset 'POOL_LINHA[include_path]'
                     info "      ${P_NAME[i]} não passa para o pool" ;;
            valor:*) pool_set "${P_NAME[i]}" "$(linha_fpm "${P_DIR[i]}" "${P_NAME[i]}" "${acao#valor:}")" "Apache linha ${P_LINE[i]} (editado): $orig" ;;
            *)       acao=manter; pool_set "${P_NAME[i]}" "$linha" "Apache linha ${P_LINE[i]}: $orig" ;;
        esac
        env_set "$chave" "$acao"
        log "PARAM ${P_NAME[i]} -> $acao"
    done

    # ---- variáveis de ambiente (SetEnv do vhost + envvars do Apache)
    local en_n en_v
    local -a cand_n=() cand_v=() cand_o=()
    for i in "${eidx[@]}"; do cand_n+=("${E_NAME[i]}"); cand_v+=("${E_VAL[i]}"); cand_o+=("SetEnv linha ${E_LINE[i]}"); done
    for i in "${!ENVVARS_NOME[@]}"; do cand_n+=("${ENVVARS_NOME[i]}"); cand_v+=("${ENVVARS_VALOR[i]}"); cand_o+=("$APACHE_DIR/envvars"); done
    for i in "${!cand_n[@]}"; do
        en_n=${cand_n[i]}; en_v=${cand_v[i]}; en_v=${en_v%\"}; en_v=${en_v#\"}
        [[ -n ${POOL_LINHA[env:$en_n]+x} ]] && continue
        chave="${vh}ENV_$(env_id "$en_n")"
        def=n; [[ $en_n =~ $ENV_REGEX ]] && def=s
        env_get "$chave" && def=$ENV_RES
        if (( ! AUTO )); then
            echo
            printf '  Variável de ambiente (%s): env[%s] = "%s"\n' "${cand_o[i]}" "$en_n" "$en_v"
            if perguntar_sn "      Colocar no pool?" "$def"; then def=s; else def=n; fi
        fi
        [[ $def == s ]] && pool_set "env:$en_n" "env[$en_n] = \"$en_v\"" "${cand_o[i]}"
        env_set "$chave" "$def"
    done

    # ---- .htaccess com php_value (dão erro 500 sem o mod_php)
    local ht_conv=0 ht
    procurar_htaccess "$dr"
    if (( ${#HT_LISTA[@]} )); then
        echo
        warn ".htaccess com diretivas php_* no DocumentRoot (dão erro 500 sem o mod_php):"
        tbl_init ".htaccess|Diretivas"
        for ht in "${HT_LISTA[@]}"; do
            tbl_add "$ht|$(grep -Eic '^[[:space:]]*php_(admin_)?(value|flag)[[:space:]]' "$ht")"
        done
        tbl_show
        def=s; env_get "${vh}HTACCESS" && def=$ENV_RES
        if (( ! AUTO )); then
            if perguntar_sn "Converter para .user.ini na mesma pasta (o php-fpm lê-o, mantém o efeito por pasta)?" "$def"; then def=s; else def=n; fi
        fi
        [[ $def == s ]] && ht_conv=1
        env_set "${vh}HTACCESS" "$def"
    fi

    # ---- gerar o novo vhost e o pool (temporários) e mostrar
    local bloco
    bloco="# migrate-php-fpm $TS: PHP pelo php-fpm (pool $nome)
<FilesMatch \".+\\.ph(ar|p|tml)\$\">
    SetHandler \"proxy:unix:$sock|fcgi://localhost/\"
</FilesMatch>
<Files \".user.ini\">
    Require all denied
</Files>"
    local tv tp
    tv=$(mktemp); tp=$(mktemp)
    gerar_vhost "$f" "$tv" "$comentar" "$fins" "$bloco"
    {
        echo "; Pool php-fpm gerado por migrate-php-fpm em $(date '+%F %T')"
        echo "; VirtualHost: $f"
        echo "; ServerName: ${sn:--}  ServerAlias: ${sas:--}"
        echo "; DocumentRoot: ${dr:--}"
        echo "[$sec]"
        echo
        echo "user = $FPM_USER"
        echo "group = $FPM_GROUP"
        echo
        echo "listen = $sock"
        echo "listen.owner = www-data"
        echo "listen.group = www-data"
        echo "listen.mode = 0660"
        echo
        echo "pm = $PM"
        echo "pm.max_children = $PM_MAX_CHILDREN"
        echo "pm.start_servers = $PM_START_SERVERS"
        echo "pm.min_spare_servers = $PM_MIN_SPARE_SERVERS"
        echo "pm.max_spare_servers = $PM_MAX_SPARE_SERVERS"
        echo "pm.max_requests = $PM_MAX_REQUESTS"
        echo
        echo "request_terminate_timeout = $REQUEST_TERMINATE_TIMEOUT"
        local kk
        for kk in "${POOL_ORD[@]}"; do
            [[ -z ${POOL_LINHA[$kk]+x} ]] && continue
            [[ ${POOL_COM[$kk]} != padrão* ]] && echo "; ${POOL_COM[$kk]}"
            echo "${POOL_LINHA[$kk]}"
        done
    } >"$tp"

    echo
    info "Alterações no vhost ($f):"
    diff -u "$f" "$tv" | tail -n +3 | sed -e "s/^+/${G}+/" -e "s/^-/${R}-/" -e "s/\$/${N}/"
    log "DIFF $f:"$'\n'"$(diff -u "$f" "$tv")"
    echo
    info "Novo pool: $pool_file"
    sed 's/^/    /' "$tp"
    log "POOL $pool_file:"$'\n'"$(cat "$tp")"

    if (( ! AUTO )) && ! perguntar_sn "Aplicar estas alterações?" s; then
        rm -f "$tv" "$tp"; resumo_add "$fb" "$rotulo" "$nome" "ignorado" "não aplicado"; return 0
    fi
    if (( DRY_RUN )); then
        NOMES_USADOS[$nome]=1
        rm -f "$tv" "$tp"
        echo
        info "O que seria feito (simulação, nada foi alterado):"
        tbl_init "Passo|Ação"
        tbl_add "1. Backup|cp -p $f $f.bak-$TS"
        tbl_add "2. Vhost|${#pidx[@]} linha(s) php_* comentada(s), SetHandler em ${portas% }"
        tbl_add "3. Pool|criar $pool_file"
        tbl_add "4. error_log|touch $errlog; chown $FPM_USER:$FPM_GROUP; chmod 640"
        (( ht_conv )) && for ht in "${HT_LISTA[@]}"; do tbl_add "5. .htaccess|$ht → $(dirname "$ht")/.user.ini"; done
        tbl_add "6. Validar|$APACHECTL configtest; $FPM_BIN -t"
        tbl_add "7. Reload|reload $FPM_SERVICE (socket $sock)"
        tbl_show
        resumo_add "$fb" "$rotulo" "$nome" "simulado" "nada alterado"
        (( AUTO )) && { _continuar || return 2; }
        return 0
    fi

    # ---- aplicar
    local bak="$f.bak-$TS" feito=()
    cp -p "$f" "$bak" && ok "Backup: $bak" && feito+=("Backup|$bak")
    log "BACKUP $f -> $bak"
    cat "$tv" >"$f" && ok "Vhost alterado: $f" && feito+=("Vhost|${#pidx[@]} diretivas comentadas, SetHandler em ${portas% }")
    mkdir -p "$POOL_DIR"
    cp "$tp" "$pool_file" && chmod 644 "$pool_file" && ok "Pool criado: $pool_file" && feito+=("Pool|$pool_file")
    feito+=("Socket|$sock")
    if [[ ! -e $errlog ]]; then touch "$errlog"; fi
    chown "$FPM_USER:$FPM_GROUP" "$errlog" 2>/dev/null; chmod 640 "$errlog"
    feito+=("error_log|$errlog")
    rm -f "$tv" "$tp"
    NOMES_USADOS[$nome]=1
    local ht_feitos=()
    if (( ht_conv )); then
        for ht in "${HT_LISTA[@]}"; do converter_htaccess "$ht" && ht_feitos+=("$ht"); done
        feito+=(".htaccess|${#ht_feitos[@]} convertido(s) para .user.ini")
    fi
    log "APLICADO $f pool=$pool_file sock=$sock"

    # ---- validar
    echo
    local valido=1
    validar_apache || valido=0
    validar_fpm || valido=0
    if (( ! valido )); then
        if perguntar_sn "Há erros. Reverter as alterações deste virtualhost?" s AUTO_REVERTER; then
            cp -p "$bak" "$f"; rm -f "$pool_file"
            for ht in "${ht_feitos[@]}"; do
                cp -p "$ht.bak-$TS" "$ht"
                local ui; ui="$(dirname "$ht")/.user.ini"
                if [[ -e $ui.bak-$TS ]]; then cp -p "$ui.bak-$TS" "$ui"; else rm -f "$ui"; fi
            done
            warn "Revertido: $f reposto do backup e $pool_file removido"
            resumo_add "$fb" "$rotulo" "$nome" "ERRO (revertido)" "ver log"
        else
            resumo_add "$fb" "$rotulo" "$nome" "ERRO" "corrigir à mão"
        fi
        (( AUTO )) && { _continuar || return 2; }
        return 0
    fi

    if (( AUTO )) || perguntar_sn "Fazer reload do php-fpm ($FPM_SERVICE) agora?" s; then
        if recarregar "$FPM_SERVICE"; then
            sleep 1
            if [[ -S $sock ]]; then ok "Socket ativo: $sock"; feito+=("php-fpm|reload OK, socket ativo")
            else warn "O socket $sock ainda não existe"; feito+=("php-fpm|reload feito, socket não encontrado"); fi
        fi
    fi
    resumo_add "$fb" "$rotulo" "$nome" "migrado" "$sock"

    if (( AUTO )); then
        echo
        info "Feito em $rotulo:"
        tbl_init "Ação|Detalhe"; for i in "${feito[@]}"; do tbl_add "$i"; done; tbl_show
        _continuar || return 2
    fi
    return 0
}

_continuar() {
    (( NAO_INTERATIVO )) && return 0
    local op
    read -r -p "Enter = próximo virtualhost | a = abortar: " op || op=""
    [[ ${op,,} == a ]] && return 1
    return 0
}

migrar() {
    AUTO=$1
    (( NAO_INTERATIVO )) && AUTO=1
    titulo "Migração mod_php → php-fpm ($( ((AUTO)) && echo AUTO || echo um a um ))$( ((VERBOSE)) && echo ' — VERBOSE (simulação + env)' || { ((DRY_RUN)) && echo ' — SIMULAÇÃO'; } )"
    verificar_requisitos || return 1
    carregar_sites
    if (( ${#EN_LIST[@]} == 0 )); then warn "Não há nada no sites-enabled"; return 0; fi

    local i alvo en key primeiro rc=0 avr
    avr=$(readlink -f "$SITES_AVAILABLE")
    for i in "${!EN_LIST[@]}"; do
        en=${EN_LIST[i]}; alvo=${EN_ALVO[i]}
        if [[ ! -f $alvo ]]; then
            warn "sites-enabled/$en: link quebrado — ignorado"; resumo_add "$en" "-" "-" "ignorado" "link quebrado"; continue
        fi
        if [[ $(dirname "$alvo") != "$avr" ]]; then
            warn "sites-enabled/$en não aponta para o sites-available (→ $alvo)."
            perguntar_sn "Alterar diretamente $alvo?" n || { resumo_add "$en" "-" "-" "ignorado" "fora do sites-available"; continue; }
        fi
        analisar_vhost "$alvo"; agrupar
        if (( ${#GRUPOS[@]} == 0 )); then
            info "$en: sem <VirtualHost> — ignorado"; resumo_add "$en" "-" "-" "ignorado" "sem VirtualHost"; continue
        fi
        local grupos=("${GRUPOS[@]}")
        primeiro=1
        for key in "${grupos[@]}"; do
            migrar_grupo "$alvo" "$en" "$key" "$primeiro"; rc=$?
            primeiro=0
            (( rc == 2 )) && break 2
        done
    done
    (( rc == 2 )) && warn "Migração abortada pelo utilizador"
    env_gravar
    if (( VERBOSE )); then
        mostrar_resumo
        analisar_migracao
        return 0
    fi

    mostrar_resumo
    validar_tudo
    if (( ! DRY_RUN )) && [[ " ${RES_ESTADO[*]} " == *" migrado "* ]]; then
        if perguntar_sn "Fazer reload do Apache e do php-fpm agora?" s AUTO_RELOAD_FINAL; then
            recarregar "$FPM_SERVICE"
            if validar_apache >/dev/null; then recarregar apache2; else err "Apache com erros — reload não feito"; fi
        fi
        if mod_php_ativo && perguntar_sn "Desativar já o mod_php ($MOD_PHP)?" n AUTO_DESATIVAR_MODPHP; then
            desativar_mod_php
        fi
    fi
}

RES_IMPRESSO=0
mostrar_resumo() {
    RES_IMPRESSO=${#RES_FICH[@]}
    titulo "Resumo"
    if (( ${#RES_FICH[@]} == 0 )); then info "Nenhuma operação"; return; fi
    tbl_init "Ficheiro|Site|Pool|Estado|Nota"
    local i
    for i in "${!RES_FICH[@]}"; do tbl_add "${RES_FICH[i]}|${RES_SITE[i]}|${RES_POOL[i]}|${RES_ESTADO[i]}|${RES_NOTA[i]}"; done
    tbl_show
    info "Log: $LOG_FILE"
}

# ---------------------------------------------------------- análise pré-migração
# Percorre tudo sem alterar nada e diz, para o servidor e para cada virtualhost ativo:
#   ok      — está em ordem
#   auto    — o script faz sozinho
#   decisao — o script pergunta (ou usa o env / AUTO_*): convém decidir antes
#   humano  — o script não faz: precisa de intervenção humana
A_AREA=(); A_SITE=(); A_QUEM=(); A_ITEM=(); A_DET=(); A_VH=(); A_INI=(); A_ORACLE=null
ANALISE_JSON=""
a_add() { A_AREA+=("$1"); A_SITE+=("$2"); A_QUEM+=("$3"); A_ITEM+=("$4"); A_DET+=("$5"); log "ANALISE [$3] ${2:--} $4: $5"; }

js() {   # string JSON
    local s=$1
    s=${s//\\/\\\\}; s=${s//\"/\\\"}; s=${s//$'\n'/\\n}; s=${s//$'\t'/\\t}; s=${s//$'\r'/}
    printf '"%s"' "$s"
}
js_bool() { if [[ $1 == 1 || $1 == s || $1 == true ]]; then printf true; else printf false; fi; }

mem_mb() {   # 256M / 1G / 524288K / bytes / -1 -> MB
    local v=${1//[\"\' ]/}; v=${v^^}
    if [[ $v == -1 ]]; then echo -1
    elif [[ $v =~ ^([0-9]+)([KMG]?)$ ]]; then
        case ${BASH_REMATCH[2]} in
            G) echo $(( BASH_REMATCH[1] * 1024 )) ;; M) echo "${BASH_REMATCH[1]}" ;;
            K) echo $(( BASH_REMATCH[1] / 1024 )) ;; *) echo $(( BASH_REMATCH[1] / 1048576 )) ;;
        esac
    else echo 128; fi
}
ini_valor() {   # ficheiro chave
    [[ -r $1 ]] || return 0
    grep -E "^[[:space:]]*$2[[:space:]]*=" "$1" | tail -1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]+$//; s/^"(.*)"$/\1/'
}
_grep_codigo() {   # padrao docroot -> ficheiros (máx. 60 s)
    local t=(); command -v timeout >/dev/null 2>&1 && t=(timeout 60)
    "${t[@]}" grep -rlE --include='*.php' --include='*.inc' --include='*.phtml' -- "$1" "$2" 2>/dev/null | head -20
}

# ------------------------------------------------ bibliotecas do cliente Oracle (oci8)
_tem_clntsh() { compgen -G "$1/libclntsh.so*" >/dev/null; }

# O php-fpm carrega o oci8 no arranque e o systemd não lê o envvars do Apache nem o /etc/environment: a pasta da
# libclntsh.so tem de estar no ldconfig (ou no Environment= do serviço). Só lê.
# -> ORA_USA (1 = o oci8/pdo_oci está ativo), ORA_PASTA (a que o Apache usa), ORA_ORIGEM, ORA_CACHE (a que o sistema
#    encontra), ORA_CONF[] ("ficheiro|pasta|tem|falta"), ORA_FALTA (bibliotecas que o oci8.so não encontra),
#    ORA_SITUACAO (ok | sem_conf | conf_errado | outra_versao | sem_ldconfig | dependencias | sem_cliente)
verificar_oracle() {
    ORA_USA=0; ORA_PASTA=""; ORA_ORIGEM=""; ORA_CACHE=""; ORA_CONF=(); ORA_FALTA=""; ORA_SITUACAO=ok
    local f l d v i so="" sd="" res=""
    for f in "$PHP_ETC/$PHP_VER"/{apache2,fpm}/php.ini "$PHP_ETC/$PHP_VER"/{apache2,fpm}/conf.d/*.ini; do
        _ini_valores "$f" | grep -Eq $'^extension\037(php_)?(oci8|pdo_oci)' && ORA_USA=1
    done

    # pasta: LD_LIBRARY_PATH do envvars, depois do /etc/environment, depois as pastas habituais (a versão mais recente)
    v=""
    for i in "${!ENVVARS_NOME[@]}"; do [[ ${ENVVARS_NOME[i]} == LD_LIBRARY_PATH ]] && v=${ENVVARS_VALOR[i]}; done
    while IFS= read -r d; do
        [[ -n $d ]] && _tem_clntsh "$d" && { ORA_PASTA=${d%/}; ORA_ORIGEM="$APACHE_DIR/envvars"; break; }
    done < <(tr ':' '\n' <<<"$v")
    if [[ -z $ORA_PASTA && -r $ENV_SISTEMA ]]; then
        v=$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?LD_LIBRARY_PATH=//p' "$ENV_SISTEMA" | tail -1 | tr -d "\"'")
        while IFS= read -r d; do
            [[ -n $d ]] && _tem_clntsh "$d" && { ORA_PASTA=${d%/}; ORA_ORIGEM=$ENV_SISTEMA; break; }
        done < <(tr ':' '\n' <<<"$v")
    fi
    if [[ -z $ORA_PASTA ]]; then
        while IFS= read -r d; do
            [[ -n $d ]] && _tem_clntsh "$d" && { ORA_PASTA=$d; ORA_ORIGEM="encontrada no disco"; break; }
        done < <(compgen -G "/usr/lib/oracle/*/client*/lib"; compgen -G "/opt/oracle/instantclient*"; compgen -G "/u01/app/oracle/product/*/*/lib") 2>/dev/null
    fi

    # o que está no ld.so.conf.d (só as pastas do Oracle)
    for f in "$LD_CONF_DIR"/*.conf; do
        [[ -r $f ]] || continue
        while IFS= read -r l || [[ -n $l ]]; do
            l=${l%%#*}; l=$(xargs <<<"$l" 2>/dev/null)
            [[ $l == /* ]] || continue
            if _tem_clntsh "$l"; then ORA_CONF+=("$f|$l|tem")
            elif [[ ${f,,}${l,,} == *oracle* || ${l,,} == *instantclient* ]]; then ORA_CONF+=("$f|$l|falta"); fi
        done <"$f"
    done
    l=$("$LDCONFIG" -p 2>/dev/null | grep -E 'libclntsh\.so' | head -1 | sed -E 's/^.*=> *//')
    [[ -n $l ]] && ORA_CACHE=$(dirname "$l")
    sd=$(systemctl show -p Environment "$FPM_SERVICE" 2>/dev/null | grep -oE 'LD_LIBRARY_PATH=[^" ]*' | cut -d= -f2-)

    # prova real: as bibliotecas que o próprio oci8.so encontra sem o LD_LIBRARY_PATH da sessão
    if fpm_instalado; then
        d=$("$FPM_BIN" -i 2>/dev/null | sed -nE 's/^extension_dir => ([^ ]+).*/\1/p' | head -1)
        for f in oci8 pdo_oci; do [[ -z $so && -n $d && -r $d/$f.so ]] && so=$d/$f.so; done
    fi
    if [[ -n $so ]] && command -v ldd >/dev/null 2>&1; then
        res=$(env -u LD_LIBRARY_PATH ${sd:+LD_LIBRARY_PATH="$sd"} ldd "$so" 2>/dev/null)
        ORA_FALTA=$(awk '/not found/ {print $1}' <<<"$res" | sort -u | xargs)
        l=$(awk '/libclntsh\.so/ && $3 ~ /^\// {print $3; exit}' <<<"$res")
        [[ -n $l ]] && ORA_CACHE=$(dirname "$l")
    elif [[ -n $sd ]]; then
        while IFS= read -r d; do [[ -n $d ]] && _tem_clntsh "$d" && { ORA_CACHE=${d%/}; break; }; done < <(tr ':' '\n' <<<"$sd")
    fi

    local certo=0 errado=0 outra=0
    for l in "${ORA_CONF[@]}"; do
        IFS='|' read -r f d v <<<"$l"
        if [[ $v == falta ]]; then errado=1
        elif [[ $(readlink -f "$d") == "$(readlink -f "$ORA_PASTA")" ]]; then certo=1; else outra=1; fi
    done
    if [[ -n $ORA_CACHE && $ORA_FALTA != *libclntsh* ]]; then
        if [[ -n $ORA_PASTA && $(readlink -f "$ORA_CACHE") != "$(readlink -f "$ORA_PASTA")" ]]; then ORA_SITUACAO=outra_versao
        elif [[ -n $ORA_FALTA ]]; then ORA_SITUACAO=dependencias; fi
    elif [[ -z $ORA_PASTA ]]; then ORA_SITUACAO=sem_cliente
    elif (( certo )); then ORA_SITUACAO=sem_ldconfig
    elif (( errado )); then ORA_SITUACAO=conf_errado
    elif (( outra )); then ORA_SITUACAO=outra_versao
    else ORA_SITUACAO=sem_conf; fi
}

oracle_json() {
    local l f d v c=""
    for l in "${ORA_CONF[@]}"; do IFS='|' read -r f d v <<<"$l"; c+="{\"ficheiro\":$(js "$f"),\"pasta\":$(js "$d"),\"tem\":$([[ $v == tem ]] && echo true || echo false)},"; done
    printf '{"situacao":%s,"usa":%s,"pasta":%s,"origem":%s,"em_uso":%s,"falta":%s,"conf":[%s]}' "$(js "$ORA_SITUACAO")" \
        "$(js_bool "$ORA_USA")" "$(js "$ORA_PASTA")" "$(js "$ORA_ORIGEM")" "$(js "$ORA_CACHE")" "$(js "$ORA_FALTA")" "${c%,}"
}

analisar_oracle() {   # acrescenta o item à análise (só com LD_LIBRARY_PATH no envvars ou o oci8/pdo_oci ativo)
    local item="LD_LIBRARY_PATH (Oracle/oci8)" l f d v mau="" boa=""
    A_ORACLE=null
    verificar_oracle
    (( ORA_USA )) || [[ " ${ENVVARS_NOME[*]} " == *" LD_LIBRARY_PATH "* ]] || return 0
    A_ORACLE=$(oracle_json)
    for l in "${ORA_CONF[@]}"; do
        IFS='|' read -r f d v <<<"$l"
        if [[ $v == falta ]]; then mau+="${mau:+; }$f aponta para $d, que não tem a libclntsh.so"; else boa+="${boa:+; }$f aponta para $d"; fi
    done
    local usa="o Apache usa $ORA_PASTA ($ORA_ORIGEM)"
    [[ $ORA_ORIGEM == "encontrada no disco" ]] && usa="o cliente Oracle está em $ORA_PASTA"
    case $ORA_SITUACAO in
        ok)           a_add php "" ok "$item" "o php-fpm encontra as bibliotecas do cliente Oracle em $ORA_CACHE" ;;
        sem_conf)     a_add php "" humano "$item" "$usa, mas o php-fpm não encontra essa pasta: falta registá-la em $LD_CONF_DIR/oracle.conf e correr o ldconfig" ;;
        conf_errado)  a_add php "" humano "$item" "$mau; $usa: corrigir a pasta e correr o ldconfig" ;;
        outra_versao) a_add php "" humano "$item" "$usa, mas o php-fpm vai usar outro cliente: ${ORA_CACHE:-$boa}${mau:+ ($mau)}" ;;
        sem_ldconfig) a_add php "" humano "$item" "$ORA_PASTA já está em $LD_CONF_DIR mas não está em vigor: correr o ldconfig" ;;
        dependencias) a_add php "" humano "$item" "o cliente Oracle está bem ($ORA_CACHE) mas faltam bibliotecas ao oci8: $ORA_FALTA" ;;
        sem_cliente)  a_add php "" humano "$item" "não encontrei a libclntsh.so (cliente Oracle) neste servidor${mau:+; $mau}: sem ela o oci8 não carrega" ;;
    esac
}

analisar_migracao() {
    titulo "Análise pré-migração (nada é alterado)"
    A_AREA=(); A_SITE=(); A_QUEM=(); A_ITEM=(); A_DET=(); A_VH=(); A_INI=(); A_ORACLE=null
    local -A usados_antes=(); local k
    for k in "${!NOMES_USADOS[@]}"; do usados_antes[$k]=1; done
    NOMES_USADOS=()          # só contam os pools que existem (não os reservados por uma simulação anterior)

    # ---------------- sistema e dependências
    local osid="" osnome=""
    if [[ -r /etc/os-release ]]; then osid=$(. /etc/os-release; echo "${ID:-}"); osnome=$(. /etc/os-release; echo "${PRETTY_NAME:-}"); fi
    if [[ $osid == ubuntu || $osid == debian ]]; then a_add sistema "" ok "Sistema" "$osnome"
    else a_add sistema "" humano "Sistema" "${osnome:-desconhecido}: o script foi feito para Ubuntu/Debian (apt, a2enmod, /etc/apache2)"; fi

    local apache_ok=0
    if command -v "$APACHECTL" >/dev/null 2>&1; then apache_ok=1; a_add sistema "" ok "Apache" "$($APACHECTL -v 2>/dev/null | head -1 | sed 's/^Server version: //')"
    else a_add sistema "" humano "Apache" "$APACHECTL não encontrado: não há nada a migrar neste servidor"; fi

    local mpm=""
    for k in prefork worker event; do modulo_ativo "mpm_$k" && mpm=$k; done
    if mod_php_ativo; then a_add php "" ok "mod_php" "$MOD_PHP ativo (PHP $PHP_VER)$(pacote_instalado "libapache2-mod-php$PHP_VER" && echo ", pacote libapache2-mod-php$PHP_VER")"
    else a_add php "" ok "mod_php" "não está ativo (nada a desativar)"; fi

    local cli; cli=$(versao_cli)
    if [[ -n $cli && $cli != "$PHP_VER" ]]; then
        a_add php "" decisao "PHP da linha de comando" "é o $cli e o do Apache é o $PHP_VER: o php-fpm instalado/usado é o $PHP_VER (os scripts do cron continuam no $cli)"
    elif [[ -n $cli ]]; then a_add php "" ok "PHP da linha de comando" "$cli"; fi
    local outras; outras=$(ls -d "$PHP_ETC"/*/ 2>/dev/null | xargs -rn1 basename | grep -vx "$PHP_VER" | xargs)
    [[ -n $outras ]] && a_add php "" ok "Outras versões em $PHP_ETC" "$outras (não são alteradas)"

    local fpm_inst=0 cand=""
    if fpm_instalado; then
        fpm_inst=1
        local fv; fv=$("$FPM_BIN" -v 2>/dev/null | head -1)
        [[ $fv == PHP* ]] || fv=""
        a_add php "" ok "php-fpm $PHP_VER" "instalado${fv:+ (${fv%% (*})}; serviço $FPM_SERVICE $(servico is-active "$FPM_SERVICE" 2>/dev/null && echo ativo || echo 'parado (arranca no primeiro reload)')"
        [[ -n $fv && $fv != *"PHP $PHP_VER."* ]] && a_add php "" humano "Versão do php-fpm" "$FPM_BIN reporta \"$fv\" e o mod_php é $PHP_VER"
    else
        cand=$(pacote_candidato "php$PHP_VER-fpm")
        if [[ $cand == "(none)" || -z $cand ]]; then
            a_add php "" humano "php-fpm $PHP_VER" "não instalado e o pacote php$PHP_VER-fpm não existe nos repositórios: acrescentar o repositório de onde veio o PHP $PHP_VER (ex. ppa:ondrej/php) e apt-get update"
        else
            a_add php "" auto "php-fpm $PHP_VER" "não instalado: apt-get install -y php$PHP_VER-fpm${cand:+ (versão $cand)} — a mesma versão do PHP do Apache"
        fi
    fi

    local falta=()
    for k in proxy proxy_fcgi setenvif; do modulo_ativo "$k" || falta+=("$k"); done
    if (( ${#falta[@]} )); then a_add apache "" auto "Módulos do Apache" "a2enmod ${falta[*]}"
    else a_add apache "" ok "Módulos do Apache" "proxy, proxy_fcgi e setenvif ativos"; fi
    if [[ $mpm == prefork ]]; then a_add apache "" auto "MPM" "mpm_prefork (exigido pelo mod_php): passa a mpm_event ao desativar o mod_php ($(onde 7))"
    else a_add apache "" ok "MPM" "mpm_${mpm:-?}"; fi

    local fpmconf="$PHP_ETC/$PHP_VER/fpm/php-fpm.conf"
    if [[ ! -d $POOL_DIR ]]; then
        a_add php "" auto "Pasta dos pools" "$POOL_DIR não existe: $( ((fpm_inst)) && echo 'é criada' || echo 'é criada pela instalação do php-fpm')"
    elif [[ -r $fpmconf ]] && ! grep -Eq "^[[:space:]]*include[[:space:]]*=[[:space:]]*${POOL_DIR//./\\.}/" "$fpmconf"; then
        a_add php "" humano "Pasta dos pools" "$fpmconf não inclui $POOL_DIR: os pools não seriam carregados (corrigir o include= ou usar -d)"
    else a_add php "" ok "Pasta dos pools" "$POOL_DIR"; fi

    # php.ini e extensões
    local ia="$PHP_ETC/$PHP_VER/apache2/php.ini" if_="$PHP_ETC/$PHP_VER/fpm/php.ini"
    if [[ -r $ia && -r $if_ ]]; then
        ini_diferencas "$ia" "$if_"
        if (( ${#INI_K[@]} )); then
            local ex="" i
            for i in "${!INI_K[@]}"; do
                (( i < 3 )) && ex+="${INI_K[i]}: ${INI_A[i]:-(vazio)} → ${INI_F[i]:-(vazio)}; "
                A_INI+=("{\"diretiva\":$(js "${INI_K[i]}"),\"apache2\":$(js "${INI_A[i]}"),\"fpm\":$(js "${INI_F[i]}")}")
            done
            (( ${#INI_K[@]} > 3 )) && ex+="…; "
            a_add php "" decisao "php.ini" "${#INI_K[@]} diferença(s) entre apache2/php.ini e fpm/php.ini (${ex%; }): o php-fpm usa o fpm/php.ini — copiar o do apache2 ($( ((NAO_INTERATIVO)) && echo 'ação "Copiar php.ini"' || onde 5)) ou ajustar o do fpm à mão"
            (( ${#INI_EXT[@]} )) && a_add php "" decisao "Extensões do php.ini" "o apache2/php.ini carrega ${INI_EXT[*]} e o php-fpm não (nem no php.ini nem no conf.d): os sites que precisam delas falham depois de migrados"
        else a_add php "" ok "php.ini" "apache2 e fpm iguais"; fi
    elif [[ -r $ia ]]; then
        a_add php "" decisao "php.ini" "o fpm/php.ini só existe depois de instalar o php-fpm: comparar a seguir ($(onde 5))"
    fi
    local da="$PHP_ETC/$PHP_VER/apache2/conf.d" df="$PHP_ETC/$PHP_VER/fpm/conf.d" ext=()
    if [[ -d $da ]]; then
        for k in "$da"/*.ini; do [[ -e $k ]] || continue; [[ -e $df/$(basename "$k") ]] || ext+=("$(basename "$k" .ini)"); done
        if (( ${#ext[@]} )); then a_add php "" auto "Extensões" "ativas no apache2 e não no fpm: ${ext[*]} (ativar no fpm — $(onde 5))"
        else a_add php "" ok "Extensões" "as mesmas no apache2 e no fpm"; fi
    fi

    carregar_envvars >/dev/null
    if (( ${#ENVVARS_NOME[@]} )); then
        a_add php "" auto "Variáveis do envvars" "${ENVVARS_NOME[*]}: passam para env[...] nos pools"
    fi
    analisar_oracle

    # diretivas globais (fora dos vhosts) e PHP noutras extensões
    local f l
    for f in "$APACHE_DIR/apache2.conf" "$APACHE_DIR"/conf-enabled/*.conf; do
        [[ -f $f ]] || continue
        while IFS=: read -r l _; do
            a_add apache "" humano "Diretiva PHP global" "$f linha $l: $(sed -n "${l}p" "$f" | xargs) — o script só trata os vhosts; passar para os pools/php.ini e comentar"
        done < <(grep -nEi '^[[:space:]]*php_(admin_)?(value|flag)[[:space:]]' "$f")
        while IFS=: read -r l _; do
            [[ $(basename "$f") == "$MOD_PHP.conf" || $(basename "$f") == php*-fpm.conf ]] && continue
            a_add apache "" humano "PHP noutras extensões" "$f linha $l: $(sed -n "${l}p" "$f" | xargs) — acrescentar a extensão ao <FilesMatch> do php-fpm"
        done < <(grep -nEi '^[[:space:]]*(AddType|AddHandler|SetHandler)[[:space:]].*application/x-httpd-php' "$f")
    done
    if [[ -e $APACHE_DIR/conf-enabled/php$PHP_VER-fpm.conf ]]; then
        a_add apache "" ok "conf php$PHP_VER-fpm" "ativa: os sites sem pool próprio usam o pool www"
    fi

    # ---------------- virtualhosts
    carregar_sites
    carregar_pools
    local pglobal=""         # pool dos sites sem SetHandler próprio (conf phpX.Y-fpm, sem o mod_php)
    if ! mod_php_ativo && [[ -r $APACHE_DIR/conf-enabled/php$PHP_VER-fpm.conf ]]; then
        pool_do_destino "$(grep -oE 'proxy:unix:[^|" ]+' "$APACHE_DIR/conf-enabled/php$PHP_VER-fpm.conf" | head -1 | cut -d: -f3-)"
        pglobal=$PD_NOME
    fi
    local i alvo en avr key g
    avr=$(readlink -f "$SITES_AVAILABLE")
    local nao_usados=()
    for f in "${AV_LIST[@]}"; do [[ -z ${EN_MAP[$f]} ]] && nao_usados+=("$f"); done
    (( ${#nao_usados[@]} )) && a_add sites "" decisao "Não usados" "${#nao_usados[@]} no sites-available sem sites-enabled (${nao_usados[*]}): marcar como .delete ($(onde 2))"

    local total_mb=0 mem_def mem_ini
    mem_ini=$(ini_valor "$if_" memory_limit); [[ -z $mem_ini ]] && mem_ini=$(ini_valor "$ia" memory_limit)
    mem_def=$(mem_mb "${mem_ini:-128M}")
    local sem_limite=0

    for i in "${!EN_LIST[@]}"; do
        en=${EN_LIST[i]}; alvo=${EN_ALVO[i]}
        if [[ ! -f $alvo ]]; then a_add vhost "$en" humano "Link quebrado" "sites-enabled/$en → $alvo: corrigir ou a2dissite"; continue; fi
        local fora=0
        if [[ $(dirname "$alvo") != "$avr" ]]; then
            fora=1; a_add vhost "$en" decisao "Fora do sites-available" "sites-enabled/$en aponta para $alvo: as alterações seriam feitas nesse ficheiro"
        fi
        analisar_vhost "$alvo"; agrupar
        if (( ${#GRUPOS[@]} == 0 )); then a_add vhost "$en" ok "Sem <VirtualHost>" "ignorado"; continue; fi
        local inc
        inc=$(grep -nEi '^[[:space:]]*Include(Optional)?[[:space:]]' "$alvo" | head -3 | sed -E 's/^([0-9]+):[[:space:]]*/linha \1: /' | paste -sd ';' -)
        local primeiro=1
        for key in "${GRUPOS[@]}"; do
            local blocos=${G_BLOCOS[$key]} b sn="" dr="" fpm=0 portas="" sas="" dest="" pfich="" pver="" psit="" patual=""
            for b in $blocos; do
                [[ -z $sn ]] && sn=${B_SN[b]}; [[ -z $dr ]] && dr=${B_DR[b]}
                portas+="${B_ADDR[b]##*:} "; [[ ${B_FPM[b]} == 1 ]] && { fpm=1; [[ -z $dest ]] && dest=${B_DEST[b]}; }
                [[ -n ${B_SA[b]} ]] && sas+="${B_SA[b]} "
            done
            local site=${sn:-$key} vh="VH_$(env_id "${sn:-$key}")__"
            local pidx=() eidx=()
            for g in "${!P_LINE[@]}"; do
                if [[ " $blocos " == *" ${P_BLOCK[g]} "* ]] || { [[ ${P_BLOCK[g]} == 0 ]] && (( primeiro )); }; then pidx+=("$g"); fi
            done
            for g in "${!E_LINE[@]}"; do [[ " $blocos " == *" ${E_BLOCK[g]} "* ]] && eidx+=("$g"); done
            primeiro=0
            local estado="mod_php" pool="" sock="" dr_existe=0 envmig=""
            [[ -n $dr && -d $dr ]] && dr_existe=1
            env_get "${vh}MIGRAR" >/dev/null && envmig=$ENV_RES
            local jd="" je="" jh="" jx=""

            if (( fpm )); then
                estado="php-fpm"
                pool_do_destino "$dest"; pool=$PD_NOME; sock=$dest; pfich=$PD_FICH; pver=$PD_VER; psit=$PD_SIT
                a_add vhost "$site" ok "Já migrado" "usa o php-fpm: ${pool:+pool $pool, }${dest:-socket desconhecido}"
                case $psit in
                    sem_pool) a_add vhost "$site" humano "Pool do site" "o Apache envia os pedidos para $dest e nenhum pool do php-fpm atende aí" ;;
                    parado)   a_add vhost "$site" humano "Pool do site" "o pool $pool existe ($pfich) mas o socket $dest não: o php-fpm $pver está parado ou falta o reload" ;;
                esac
            elif [[ -z $dr ]] && (( ${#pidx[@]} == 0 )); then
                estado="sem DocumentRoot"; a_add vhost "$site" ok "Não precisa" "sem DocumentRoot nem diretivas PHP (redirect/proxy)"
            elif [[ $envmig == n ]]; then
                estado="não migrar (env)"; a_add vhost "$site" decisao "Não migrar" "o env tem ${vh}MIGRAR=n: fica no mod_php (e deixa de funcionar quando o mod_php for desativado)"
            else
                patual=$pglobal
                propor_nome "$site" "$vh"; pool=$NOME_PROPOSTO; NOMES_USADOS[$pool]=1
                sock="$RUN_DIR/php$PHP_VER-fpm-$pool.sock"
                a_add vhost "$site" auto "Pool" "$POOL_DIR/$pool.conf (socket $sock); SetHandler em ${portas% }; backup do ficheiro"
                [[ -n $NOME_AVISO ]] && a_add vhost "$site" decisao "Nome do pool" "$NOME_AVISO"
                if [[ -n $dr && $dr_existe == 0 ]]; then
                    a_add vhost "$site" humano "DocumentRoot" "$dr não existe neste servidor: confirmar o vhost (include_path e .htaccess não podem ser verificados)"
                fi
                (( ${#pidx[@]} )) && a_add vhost "$site" auto "Diretivas php_*" "${#pidx[@]} comentada(s) no vhost e passadas para o pool: $(for g in "${pidx[@]}"; do printf '%s ' "${P_NAME[g]}"; done)"
                # include_path
                local std="" inc_vh=""
                if (( INCLUDE_PATH_PADRAO )); then std=${INCLUDE_PATH_TEMPLATE//\{BASE\}/$(base_de_docroot "$dr")}; fi
                for g in "${pidx[@]}"; do [[ ${P_NAME[g]} == include_path ]] && inc_vh=${P_VAL[g]//\"/}; done
                if [[ -n $inc_vh && -n $std && $inc_vh != "$std" ]]; then
                    a_add vhost "$site" decisao "include_path" "o do vhost ($inc_vh) é diferente do padrão ($std): por defeito fica o do vhost"
                elif [[ -z $inc_vh && -n $std ]]; then
                    a_add vhost "$site" auto "include_path" "padrão: $std"
                fi
                # código: ini_set sobre valores que passam a php_admin_*, funções só do mod_php, PHP_AUTH_USER
                if (( dr_existe )); then
                    local nomes_admin=() fs
                    if (( CONVERTER_PARA_ADMIN )); then
                        for g in "${pidx[@]}"; do [[ ${P_DIR[g]} == php_value || ${P_DIR[g]} == php_flag ]] && nomes_admin+=("${P_NAME[g]}"); done
                    fi
                    for g in "${nomes_admin[@]}"; do
                        fs=$(_grep_codigo "ini_set[[:space:]]*\\([[:space:]]*['\"]${g//./\\.}['\"]" "$dr")
                        [[ -n $fs ]] && a_add vhost "$site" decisao "ini_set('$g')" "o código altera $g ($(head -2 <<<"$fs" | xargs)): com php_admin_value deixa de ter efeito — usar --manter-tipo ou editar o parâmetro"
                    done
                    fs=$(_grep_codigo '(^|[^>:$A-Za-z0-9_])(apache_note|apache_setenv|apache_getenv|apache_get_modules|apache_get_version|apache_lookup_uri|apache_reset_timeout|virtual)[[:space:]]*\(' "$dr")
                    [[ -n $fs ]] && a_add vhost "$site" humano "Funções do mod_php" "o código usa funções que não existem no php-fpm (apache_setenv, apache_note, virtual, ...): $(head -3 <<<"$fs" | xargs)"
                    fs=$(_grep_codigo 'PHP_AUTH_(USER|PW)' "$dr")
                    [[ -n $fs ]] && a_add vhost "$site" humano "Autenticação HTTP" "o código lê PHP_AUTH_USER/PW ($(head -2 <<<"$fs" | xargs)): no php-fpm só chega com \"CGIPassAuth On\" no <Directory $dr>"
                fi
                # .htaccess
                procurar_htaccess "$dr"
                if (( ${#HT_LISTA[@]} )); then
                    a_add vhost "$site" auto ".htaccess" "${#HT_LISTA[@]} com php_value/php_flag → .user.ini na mesma pasta (com backup): $(printf '%s ' "${HT_LISTA[@]:0:3}")"
                    local hta; hta=$(grep -lEi '^[[:space:]]*php_admin_(value|flag)' "${HT_LISTA[@]}" 2>/dev/null | xargs)
                    [[ -n $hta ]] && a_add vhost "$site" humano ".htaccess com php_admin_*" "$hta: não é permitido em .htaccess nem em .user.ini — passar para o pool"
                    for g in "${HT_LISTA[@]}"; do jh+="$(js "$g"),"; done
                fi
                # Include, AddType/AddHandler
                [[ -n $inc ]] && a_add vhost "$site" humano "Include no vhost" "$alvo ($inc): verificar se o ficheiro incluído tem diretivas php_*"
                local ad
                ad=$(grep -nEi '^[[:space:]]*(AddType|AddHandler)[[:space:]].*application/x-httpd-php' "$alvo" | head -2 | sed -E 's/^([0-9]+):[[:space:]]*/linha \1: /' | paste -sd ';' -)
                [[ -n $ad ]] && a_add vhost "$site" humano "PHP noutras extensões" "$ad — acrescentar a extensão ao <FilesMatch> do php-fpm e comentar a linha"
                # env
                for g in "${eidx[@]}"; do
                    local def=n; [[ ${E_NAME[g]} =~ $ENV_REGEX ]] && def=s
                    env_get "${vh}ENV_$(env_id "${E_NAME[g]}")" >/dev/null && def=$ENV_RES
                    je+="{\"nome\":$(js "${E_NAME[g]}"),\"valor\":$(js "${E_VAL[g]//\"/}"),\"origem\":$(js "SetEnv linha ${E_LINE[g]}"),\"defeito\":$(js "$def"),\"chave\":$(js "${vh}ENV_$(env_id "${E_NAME[g]}")")},"
                done
                for g in "${!ENVVARS_NOME[@]}"; do
                    [[ $je == *"\"nome\":$(js "${ENVVARS_NOME[g]}"),"* ]] && continue
                    local def=s; env_get "${vh}ENV_$(env_id "${ENVVARS_NOME[g]}")" >/dev/null && def=$ENV_RES
                    je+="{\"nome\":$(js "${ENVVARS_NOME[g]}"),\"valor\":$(js "${ENVVARS_VALOR[g]}"),\"origem\":$(js "$APACHE_DIR/envvars"),\"defeito\":$(js "$def"),\"chave\":$(js "${vh}ENV_$(env_id "${ENVVARS_NOME[g]}")")},"
                done
                # memória (pior caso: pm.max_children x memory_limit)
                local ml=$mem_def
                for g in "${pidx[@]}"; do [[ ${P_NAME[g]} == memory_limit ]] && ml=$(mem_mb "${P_VAL[g]}"); done
                if (( ml < 0 )); then sem_limite=1; else total_mb=$(( total_mb + PM_MAX_CHILDREN * ml )); fi
            fi
            for g in "${pidx[@]}"; do
                local acao=manter; env_get "${vh}P_$(env_id "${P_NAME[g]}")" >/dev/null && acao=$ENV_RES
                jd+="{\"linha\":${P_LINE[g]},\"diretiva\":$(js "${P_DIR[g]}"),\"nome\":$(js "${P_NAME[g]}"),\"valor\":$(js "${P_VAL[g]}"),\"fpm\":$(js "$(linha_fpm "${P_DIR[g]}" "${P_NAME[g]}" "${P_VAL[g]}")"),\"acao\":$(js "$acao"),\"chave\":$(js "${vh}P_$(env_id "${P_NAME[g]}")")},"
            done
            jx="{\"site\":$(js "$site"),\"chave\":$(js "$vh"),\"ficheiro\":$(js "$alvo"),\"enabled\":$(js "$en"),\"fora_available\":$(js_bool $fora),"
            jx+="\"aliases\":$(js "$(xargs <<<"$sas")"),\"portas\":$(js "${portas% }"),\"docroot\":$(js "$dr"),\"docroot_existe\":$(js_bool $dr_existe),"
            jx+="\"estado\":$(js "$estado"),\"migrar\":$(js "${envmig:-$([[ $estado == mod_php ]] && echo s || echo n)}"),\"pool\":$(js "$pool"),\"socket\":$(js "$sock"),"
            jx+="\"pool_ficheiro\":$(js "$pfich"),\"pool_php\":$(js "$pver"),\"pool_situacao\":$(js "$psit"),\"pool_atual\":$(js "$patual"),"
            jx+="\"diretivas\":[${jd%,}],\"env\":[${je%,}],\"htaccess\":[${jh%,}]}"
            A_VH+=("$jx")
        done
    done

    local ram_mb=0
    ram_mb=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null)
    if (( total_mb > 0 && ram_mb > 0 )); then
        if (( total_mb > ram_mb * 8 / 10 )); then
            a_add php "" decisao "Memória dos pools" "pior caso ${total_mb} MB (pm.max_children=$PM_MAX_CHILDREN × memory_limit, somado) para ${ram_mb} MB de RAM: baixar PM_MAX_CHILDREN no env/conf"
        else a_add php "" ok "Memória dos pools" "pior caso ${total_mb} MB para ${ram_mb} MB de RAM"; fi
    fi
    (( sem_limite )) && a_add php "" decisao "memory_limit -1" "há sites sem limite de memória: o pior caso dos pools não é calculável — rever pm.max_children"

    # repõe os nomes usados (a análise não reserva nomes)
    NOMES_USADOS=(); for k in "${!usados_antes[@]}"; do NOMES_USADOS[$k]=1; done

    _relatorio_mostrar
}

_relatorio_mostrar() {
    local i n_ok=0 n_auto=0 n_dec=0 n_hum=0 q
    for q in "${A_QUEM[@]}"; do case $q in ok) ((n_ok++)) ;; auto) ((n_auto++)) ;; decisao) ((n_dec++)) ;; humano) ((n_hum++)) ;; esac; done
    local -A rot=([ok]="OK" [auto]="Automático" [decisao]="Decisão" [humano]="HUMANO")

    echo
    info "Servidor e dependências:"
    tbl_init "Item|Estado|Detalhe"
    for i in "${!A_QUEM[@]}"; do [[ ${A_AREA[i]} == vhost ]] && continue; tbl_add "${A_ITEM[i]}|${rot[${A_QUEM[i]}]}|${A_DET[i]}"; done
    tbl_show

    echo
    info "VirtualHosts ativos:"
    tbl_init "Site|Automático|Decisão|Humano|Estado"
    local s vistos=() a d h e
    for i in "${!A_SITE[@]}"; do [[ ${A_AREA[i]} == vhost ]] && [[ " ${vistos[*]} " != *" ${A_SITE[i]} "* ]] && vistos+=("${A_SITE[i]}"); done
    for s in "${vistos[@]}"; do
        a=0; d=0; h=0; e="migrar"
        for i in "${!A_SITE[@]}"; do
            [[ ${A_AREA[i]} == vhost && ${A_SITE[i]} == "$s" ]] || continue
            case ${A_QUEM[i]} in auto) ((a++)) ;; decisao) ((d++)) ;; humano) ((h++)) ;; ok) e=${A_ITEM[i],,} ;; esac
        done
        (( h )) && e="migrar + intervenção"
        tbl_add "$s|$a|$d|$h|$e"
    done
    tbl_show

    local titulo_q
    for q in auto decisao humano; do
        case $q in
            auto) titulo_q="O que o script faz sozinho" ;;
            decisao) titulo_q="O que precisa de decisão (pergunta, env ou AUTO_*)" ;;
            humano) titulo_q="O que o script NÃO faz: intervenção humana" ;;
        esac
        echo
        if [[ $q == humano ]]; then warn "$titulo_q:"; else info "$titulo_q:"; fi
        tbl_init "Site|Item|Detalhe"
        local tem=0 TBL_MAX=220
        for i in "${!A_QUEM[@]}"; do [[ ${A_QUEM[i]} == "$q" ]] && { tbl_add "${A_SITE[i]:-servidor}|${A_ITEM[i]}|${A_DET[i]}"; tem=1; }; done
        if (( tem )); then tbl_show; else echo "  (nada)"; fi
    done

    local veredicto
    if (( n_hum )); then veredicto="Há $n_hum ponto(s) que precisam de intervenção humana antes (ou depois) da migração; o script faz $n_auto e pede decisão em $n_dec."
    elif (( n_dec )); then veredicto="Pode migrar: o script faz $n_auto ponto(s) sozinho e há $n_dec decisão(ões) a tomar (perguntas ou env)."
    else veredicto="Pode migrar: o script faz tudo sozinho ($n_auto ponto(s))."; fi
    echo
    if (( n_hum )); then warn "$veredicto"; else ok "$veredicto"; fi

    # ficheiros: Markdown e JSON
    local base_f="$SCRIPT_DIR/logs/relatorio_$TS"
    mkdir -p "$SCRIPT_DIR/logs" 2>/dev/null
    {
        echo "# Análise pré-migração mod_php → php-fpm"
        echo
        echo "Servidor \`$(hostname)\`, $(date '+%F %T'), PHP $PHP_VER, script $VERSION."
        echo
        echo "**$veredicto**"
        echo
        echo "| Estado | N.º |"; echo "|---|---|"
        echo "| OK | $n_ok |"; echo "| Automático | $n_auto |"; echo "| Decisão | $n_dec |"; echo "| Intervenção humana | $n_hum |"
        for q in humano decisao auto ok; do
            echo
            case $q in humano) echo "## Intervenção humana" ;; decisao) echo "## Decisões" ;; auto) echo "## Automático (o script faz)" ;; ok) echo "## Em ordem" ;; esac
            echo; echo "| Site | Item | Detalhe |"; echo "|---|---|---|"
            for i in "${!A_QUEM[@]}"; do
                [[ ${A_QUEM[i]} == "$q" ]] && echo "| ${A_SITE[i]:-servidor} | ${A_ITEM[i]} | ${A_DET[i]//|/\\|} |"
            done
        done
    } >"$base_f.md" 2>/dev/null

    local itens="" vh=""
    for i in "${!A_QUEM[@]}"; do
        itens+="{\"area\":$(js "${A_AREA[i]}"),\"site\":$(js "${A_SITE[i]}"),\"quem\":$(js "${A_QUEM[i]}"),\"item\":$(js "${A_ITEM[i]}"),\"detalhe\":$(js "${A_DET[i]}")},"
    done
    for i in "${A_VH[@]}"; do vh+="$i,"; done
    local nus=""
    for i in "${AV_LIST[@]}"; do [[ -z ${EN_MAP[$i]} ]] && nus+="$(js "$i"),"; done
    ANALISE_JSON="{\"gerado\":$(js "$(date '+%F %T')"),\"servidor\":$(js "$(hostname)"),\"versao_script\":$(js "$VERSION"),"
    ANALISE_JSON+="\"php\":{\"versao\":$(js "$PHP_VER"),\"mod_php_ativo\":$(mod_php_ativo && echo true || echo false),\"fpm_instalado\":$(fpm_instalado && echo true || echo false),"
    ANALISE_JSON+="\"cli\":$(js "$(versao_cli)"),\"pool_dir\":$(js "$POOL_DIR"),\"servico\":$(js "$FPM_SERVICE")},"
    ANALISE_JSON+="\"apache\":{\"sites_available\":$(js "$SITES_AVAILABLE"),\"sites_enabled\":$(js "$SITES_ENABLED")},"
    ANALISE_JSON+="\"totais\":{\"ok\":$n_ok,\"auto\":$n_auto,\"decisao\":$n_dec,\"humano\":$n_hum},\"veredicto\":$(js "$veredicto"),"
    local ini=""; for i in "${A_INI[@]}"; do ini+="$i,"; done
    ANALISE_JSON+="\"php_ini\":[${ini%,}],\"oracle\":${A_ORACLE:-null},"
    ANALISE_JSON+="\"itens\":[${itens%,}],\"vhosts\":[${vh%,}],\"nao_usados\":[${nus%,}]}"
    printf '%s\n' "$ANALISE_JSON" >"$base_f.json" 2>/dev/null
    info "Relatório: $base_f.md (e .json)"
    log "RELATORIO $base_f.md"
}

# JSON do resultado (portal): modo, resumo das operações e relatório da análise (se houve)
gravar_json() {
    [[ -n $JSON_FILE ]] || return 0
    local i res=""
    for i in "${!RES_FICH[@]}"; do
        res+="{\"ficheiro\":$(js "${RES_FICH[i]}"),\"site\":$(js "${RES_SITE[i]}"),\"pool\":$(js "${RES_POOL[i]}"),\"estado\":$(js "${RES_ESTADO[i]}"),\"nota\":$(js "${RES_NOTA[i]}")},"
    done
    printf '{"modo":%s,"dry_run":%s,"versao_script":%s,"log":%s,"env":%s,"resumo":[%s],"relatorio":%s}\n' \
        "$(js "$MODO")" "$( ((DRY_RUN)) && echo true || echo false)" "$(js "$VERSION")" "$(js "$LOG_FILE")" \
        "$(js "$( [[ -f $ENV_FILE ]] && echo "$ENV_FILE")")" "${res%,}" "${ANALISE_JSON:-null}" >"$JSON_FILE"
}

# ---------------------------------------------------------- 7) desativar
desativar_mod_php() {
    titulo "Desativar o mod_php ($MOD_PHP)"
    if ! mod_php_ativo; then ok "O mod_php já não está ativo"; else
    carregar_sites
    local pend=() semfpm=() i f l alvo
    # diretivas php_* ainda ativas (dão erro de sintaxe sem o mod_php)
    for alvo in "${EN_ALVO[@]}" "$APACHE_DIR"/conf-enabled/*.conf "$APACHE_DIR/apache2.conf"; do
        [[ -f $alvo ]] || continue
        while IFS=: read -r l _; do pend+=("$alvo:$l"); done < <(grep -nEi '^[[:space:]]*php_(admin_)?(value|flag)[[:space:]]' "$alvo")
    done
    # vhosts ativos com DocumentRoot sem handler do php-fpm (o código PHP seria servido como texto!)
    for i in "${!EN_ALVO[@]}"; do
        alvo=${EN_ALVO[i]}; [[ -f $alvo ]] || continue
        analisar_vhost "$alvo"
        [[ $(estado_vhost) == mod_php* ]] && semfpm+=("${EN_LIST[i]}")
    done
    if (( ${#pend[@]} )); then
        err "Ainda há diretivas php_* ativas (o Apache não arranca sem o mod_php):"
        for i in "${pend[@]}"; do mostrar_linha "${i%:*}" "${i##*:}"; done
        warn "Migre esses vhosts (opção 3/4) ou corrija à mão antes de desativar o mod_php."
        return 1
    fi
    if (( ${#semfpm[@]} )); then
        warn "VirtualHosts ativos ainda sem php-fpm: ${semfpm[*]}"
        warn "Sem mod_php, os .php destes sites seriam servidos como texto (código-fonte visível)!"
        if [[ -e $APACHE_DIR/conf-available/php$PHP_VER-fpm.conf ]] && perguntar_sn "Ativar a conf php$PHP_VER-fpm (envia-os para o pool www por defeito)?" n AUTO_CONF_FALLBACK; then
            run "$A2ENCONF" "php$PHP_VER-fpm"
        elif ! perguntar_sn "Continuar mesmo assim?" n; then
            return 1
        fi
    fi
    local htp=() dr
    for alvo in "${EN_ALVO[@]}"; do
        [[ -f $alvo ]] || continue; analisar_vhost "$alvo"
        for i in "${!B_DR[@]}"; do dr=${B_DR[i]}; procurar_htaccess "$dr"; htp+=("${HT_LISTA[@]}"); done
    done
    if (( ${#htp[@]} )); then
        warn ".htaccess ainda com php_* (erro 500 sem o mod_php):"
        printf '    %s\n' "${htp[@]}" | sort -u
        perguntar_sn "Continuar mesmo assim?" n || return 1
    fi

    run "$A2DISMOD" "$MOD_PHP" || { err "Falhou o a2dismod $MOD_PHP"; return 1; }
    local mpm=0
    if modulo_ativo mpm_prefork && perguntar_sn "Trocar mpm_prefork por mpm_event (recomendado com php-fpm)?" s AUTO_MPM_EVENT; then
        run "$A2DISMOD" mpm_prefork && run "$A2ENMOD" mpm_event && mpm=1
    fi
    modulo_ativo proxy_fcgi || run "$A2ENMOD" proxy_fcgi setenvif
    if (( ! DRY_RUN )) && ! validar_apache; then
        err "Configuração inválida — a repor o mod_php"
        (( mpm )) && { run "$A2DISMOD" mpm_event; run "$A2ENMOD" mpm_prefork; }
        run "$A2ENMOD" "$MOD_PHP"
        return 1
    fi
    if perguntar_sn "Fazer restart do Apache agora (necessário para a troca de módulos)?" s AUTO_RESTART_APACHE; then
        if (( DRY_RUN )); then info "[simulação] restart apache2"
        elif run servico restart apache2; then ok "Apache reiniciado"; else err "Falhou o restart do Apache"; fi
    fi
    resumo_add "-" "-" "-" "mod_php desativado" "$MOD_PHP$( ((mpm)) && echo ', mpm_event')"
    fi

    titulo "O que falta para desinstalar o mod_php"
    tbl_init "Passo|Comando"
    tbl_add "1. Testar os sites (php-fpm a responder)|curl -I https://<site>/  e  tail -f $PHP_LOG_DIR/<nome>.php.error.log"
    tbl_add "2. Ver o que depende do pacote|apt-cache rdepends --installed libapache2-mod-php$PHP_VER"
    tbl_add "3. Remover o mod_php|sudo apt purge libapache2-mod-php$PHP_VER libapache2-mod-php"
    tbl_add "4. Limpar dependências|sudo apt autoremove --purge"
    tbl_add "5. (opcional) php.ini do apache2|$PHP_ETC/$PHP_VER/apache2/ deixa de ser usado"
    tbl_add "6. Apagar backups antigos|$SITES_AVAILABLE/*.bak-*  e  *.delete"
    tbl_show
}

# ---------------------------------------------------------- 8) env
menu_env() {
    titulo "Ficheiro env: $ENV_FILE"
    if [[ -f $ENV_FILE ]]; then
        info "Existe: $(env_info) — $( ((ENV_USAR)) && echo 'em uso' || echo 'não está a ser usado' )"
    else
        info "Não existe. É criado com -v/--verbose ou com 'n' abaixo."
    fi
    local op
    read -r -p "v=ver | u=usar | n=criar novo | a=apagar | Enter=voltar: " op || op=""
    case "${op,,}" in
        v)  [[ -f $ENV_FILE ]] || { warn "Não existe"; return; }
            tbl_init "Chave|Valor"
            local l
            while IFS= read -r l; do [[ $l =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] && tbl_add "${BASH_REMATCH[1]}|${BASH_REMATCH[2]}"; done <"$ENV_FILE"
            tbl_show ;;
        u)  [[ -f $ENV_FILE ]] || { warn "Não existe"; return; }
            ENV_ACAO=usar; env_inicio; ok "$ENV_MSG" ;;
        n)  [[ -f $ENV_FILE ]] && mv "$ENV_FILE" "$ENV_FILE.bak-$TS" && info "Anterior guardado em $ENV_FILE.bak-$TS"
            ENV_VAL=(); ENV_USAR=0; ENV_GRAVAR=1
            ok "Novo env: as decisões da próxima migração (ou verbose) ficam gravadas em $ENV_FILE"
            log "ENV novo" ;;
        a)  if [[ -f $ENV_FILE ]] && perguntar_sn "Apagar $ENV_FILE?" n; then
                rm -f "$ENV_FILE"; ENV_VAL=(); ENV_USAR=0; ok "Ficheiro env apagado"; log "ENV apagado"
            fi ;;
    esac
}

# ---------------------------------------------------------- menu
cabecalho() {
    titulo "migrate-php-fpm $VERSION$( ((VERBOSE)) && echo '  [VERBOSE — SIMULAÇÃO]' || { ((DRY_RUN)) && echo '  [SIMULAÇÃO]'; } )"
    tbl_init "Item|Valor"
    tbl_add "sites-available|$SITES_AVAILABLE"
    tbl_add "sites-enabled|$SITES_ENABLED"
    tbl_add "Versão PHP|$PHP_VER"
    tbl_add "mod_php ($MOD_PHP)|$(mod_php_ativo && echo ativo || echo inativo)"
    tbl_add "php-fpm|$(fpm_instalado && echo "instalado ($FPM_SERVICE)" || echo 'NÃO instalado')"
    tbl_add "pool.d|$POOL_DIR"
    tbl_add "Conversão|$( ((CONVERTER_PARA_ADMIN)) && echo 'php_value → php_admin_value' || echo 'mantém o tipo')"
    tbl_add "Modo|$( ((VERBOSE)) && echo 'verbose (simulação + grava env)' || { ((DRY_RUN)) && echo 'simulação' || echo 'normal'; } )"
    tbl_add "Ficheiro env|$ENV_FILE ($( [[ -f $ENV_FILE ]] && { ((ENV_USAR)) && echo 'em uso' || echo 'existe, não usado'; } || echo 'não existe' ))"
    tbl_add "Log|$LOG_FILE"
    tbl_show
}

menu() {
    local op
    while true; do
        cabecalho
        cat <<EOF

  A) Análise pré-migração: o que o script faz, o que precisa de decisão e de intervenção humana
  1) Validar virtualhosts (sites-available vs sites-enabled)
  2) Mostrar não usados e marcar como .delete
  3) Migrar mod_php → php-fpm (um a um, com confirmação)
  4) Migrar mod_php → php-fpm (AUTO, Enter entre cada virtualhost)
  5) Comparar php.ini e extensões (apache2 vs fpm)
  6) Validar configurações (Apache + php-fpm)
  7) Desativar o mod_php e indicar o que falta para desinstalar
  8) Ficheiro env (ver / apagar / criar novo)
  0) Sair
EOF
        read -r -p "Opção: " op || op=0
        log "MENU opção $op"
        case $op in
            a|A) analisar_migracao ;;
            1) validar_vhosts ;;
            2) marcar_delete ;;
            3) migrar 0 ;;
            4) migrar 1 ;;
            5) comparar_ini ;;
            6) validar_tudo ;;
            7) desativar_mod_php ;;
            8) menu_env ;;
            0) break ;;
            *) warn "Opção inválida" ;;
        esac
        echo; read -r -p "Enter para voltar ao menu..." _ || break
    done
}

fim() {
    (( ENV_SUJO )) && env_gravar
    gravar_json
    if (( ${#RES_FICH[@]} > RES_IMPRESSO )); then mostrar_resumo; elif (( RES_IMPRESSO == 0 )); then info "Log: $LOG_FILE"; fi
    log "===== fim ====="
}
trap 'echo; warn "Interrompido"; fim; exit 130' INT

RC=0
detetar_php
if (( NAO_INTERATIVO )) && [[ -z $MODO ]]; then err "--nao-interativo exige -m <modo>"; exit 1; fi
case $MODO in
    "")        menu ;;
    analisar)  analisar_migracao ;;
    validar)   validar_vhosts ;;
    delete)    marcar_delete ;;
    migrar)    migrar 0 ;;
    auto)      migrar 1 ;;
    ini)       comparar_ini || RC=1 ;;
    testar)    validar_tudo ;;
    reload)    if validar_tudo; then recarregar "$FPM_SERVICE" || RC=1; recarregar apache2 || RC=1; else err "Configuração com erros: reload não feito"; RC=1; fi ;;
    desativar) desativar_mod_php ;;
    *) err "Modo desconhecido: $MODO"; uso; exit 1 ;;
esac
fim
exit $RC
