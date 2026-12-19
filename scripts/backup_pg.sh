#!/usr/bin/env sh
# Daily encrypted PostgreSQL backup (run via cron or container timer)
set -eu

BACKUP_DIR="${BACKUP_DIR:-/var/backups/angadi}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FILE="${BACKUP_DIR}/angadi_${TIMESTAMP}.sql.gz"

mkdir -p "$BACKUP_DIR"

pg_dump -h "${POSTGRES_HOST:-postgres}" \
        -U "${POSTGRES_MIGRATOR_USER:-angadi_migrator}" \
        -d "${POSTGRES_DB:-angadi_ledger}" \
        --format=custom --no-owner \
  | gzip > "$FILE"

if [ -n "${BACKUP_PASSPHRASE:-}" ]; then
    openssl enc -aes-256-cbc -pbkdf2 -salt -in "$FILE" -out "${FILE}.enc" -pass env:BACKUP_PASSPHRASE
    rm -f "$FILE"
    echo "Encrypted backup created: ${FILE}.enc"
else
    echo "Backup created: ${FILE} (set BACKUP_PASSPHRASE for AES-256 encryption)"
fi
