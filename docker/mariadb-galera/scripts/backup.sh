#!/bin/bash
# =============================================================================
# Backup do cluster — para o Agendador de tarefas do DSM (utilizador root).
#   bash /volume1/docker/mariadb-galera/scripts/backup.sh [--db NOME] [--keep DIAS] [--node N] [--dry-run]
#
# Corre num nó de leitura (galera3, depois galera2, por fim galera1 — o primeiro que estiver Synced) e cria
# backup/AAAA-MM-DD_HHMM/ com:
#   <base>.sql.gz   cada base de dados (mariadb-dump --single-transaction, rotinas, eventos e triggers)
#   users.sql.gz    utilizadores e permissões (mariadb-dump --system=users)
#   SHA256SUMS      somas de verificação
# Apaga as pastas com mais de BACKUP_RETENTION_DAYS dias (14 por omissão) só depois de um backup sem erros.
# Sai com código 1 se algo falhar (o DSM pode enviar email: "Enviar detalhes da execução… só quando o
# script terminar de forma anormal").
# =============================================================================
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

KEEP="${BACKUP_RETENTION_DAYS:-14}"
DEST="${BACKUP_DIR:-$BASE_DIR/backup}"
ONLY=""
DRY=0
ORDER=(3 2 1)
while [ $# -gt 0 ]; do
  case "$1" in
    --db) ONLY="${2:-}"; shift 2 ;;
    --keep) KEEP="${2:-}"; shift 2 ;;
    --node) [[ "${2:-}" =~ ^[123]$ ]] || die "--node tem de ser 1, 2 ou 3."; ORDER=("$2"); shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '3,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "opção desconhecida: $1" ;;
  esac
done
[[ "$KEEP" =~ ^[0-9]+$ ]] || die "--keep tem de ser um número de dias."
require_root

mkdir -p "$DEST" && chmod 700 "$DEST" || die "não foi possível criar $DEST."
LOG="$DEST/backup.log"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

# Uma execução de cada vez.
exec 9>"$DEST/.backup.lock"
flock -n 9 || die "já está a correr outro backup."

require_node "${ORDER[@]}"

mapfile -t DBS < <(echo "SHOW DATABASES" | sql | grep -Ev '^(information_schema|performance_schema|sys|mysql)$')
if [ -n "$ONLY" ]; then
  printf '%s\n' "${DBS[@]}" | grep -qx -- "$ONLY" || die "a base de dados '$ONLY' não existe."
  DBS=("$ONLY")
fi

STAMP="$(date +%F_%H%M)"
DIR="$DEST/$STAMP"
log "Backup $STAMP no nó galera$NODE: ${#DBS[@]} base(s) de dados (${DBS[*]:-nenhuma}) → $DIR"
if [ "$DRY" -eq 1 ]; then
  log "Simulação (--dry-run): nada foi escrito."
  exit 0
fi
mkdir -p "$DIR" && chmod 700 "$DIR" || die "não foi possível criar $DIR."

FAILED=0
dump() { # dump <ficheiro> <argumentos do mariadb-dump...>
  local file="$1"; shift
  "$DOCKER" exec "$CONTAINER" mariadb-dump -uroot --single-transaction --quick --hex-blob "$@" \
    | gzip -c > "$DIR/$file.part"
  local codes=("${PIPESTATUS[@]}")
  if [ "${codes[0]}" -ne 0 ] || [ "${codes[1]}" -ne 0 ] || ! gzip -t "$DIR/$file.part" 2>/dev/null; then
    rm -f "$DIR/$file.part"; log "FALHOU: $file"; FAILED=1; return 1
  fi
  mv "$DIR/$file.part" "$DIR/$file"
  log "ok: $file ($(du -h "$DIR/$file" | cut -f1))"
}

for db in "${DBS[@]}"; do
  dump "$db.sql.gz" --routines --events --triggers --databases "$db"
done
[ -z "$ONLY" ] && dump "users.sql.gz" --system=users

( cd "$DIR" && sha256sum -- *.sql.gz > SHA256SUMS 2>/dev/null ) || true
chmod 600 "$DIR"/* 2>/dev/null || true

if [ "$FAILED" -ne 0 ]; then
  log "Backup $STAMP com ERROS: as cópias antigas não foram apagadas."
  exit 1
fi

# Retenção: só pastas com o formato das cópias e só depois de um backup sem erros.
if [ "$KEEP" -gt 0 ]; then
  while IFS= read -r old; do
    rm -rf -- "$old" && log "apagada (mais de $KEEP dias): $(basename "$old")"
  done < <(find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9]' -mtime +"$KEEP" ! -path "$DIR")
fi
log "Backup $STAMP terminado ($(du -sh "$DIR" | cut -f1))."
