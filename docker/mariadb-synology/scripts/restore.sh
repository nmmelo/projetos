#!/bin/bash
# =============================================================================
# Repõe uma cópia feita pelo backup.sh.
#   bash restore.sh backup/AAAA-MM-DD_HHMM/<base>.sql.gz   repõe essa base de dados (substitui as tabelas)
#   bash restore.sh backup/AAAA-MM-DD_HHMM/users.sql.gz     repõe utilizadores e permissões
# Pede confirmação: escreva o nome da base de dados (ou "users").
# =============================================================================
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
require_root
FILE="${1:-}"
[ -n "$FILE" ] && [ -f "$FILE" ] || die "uso: restore.sh <ficheiro.sql.gz>"
gzip -t "$FILE" 2>/dev/null || die "o ficheiro não é um .gz válido."
SUMS="$(dirname "$FILE")/SHA256SUMS"
if [ -f "$SUMS" ]; then
  ( cd "$(dirname "$FILE")" && grep -- " $(basename "$FILE")\$" SHA256SUMS | sha256sum -c --quiet - ) || die "a soma SHA256 não confere."
fi
NAME="$(basename "$FILE" .sql.gz)"
require_container
read -r -p "Vai repor '$NAME' a partir de $FILE (substitui o que existe). Escreva '$NAME' para continuar: " answer < /dev/tty
[ "$answer" = "$NAME" ] || die "cancelado."
gunzip -c "$FILE" | sql
echo "✔ '$NAME' reposto."
