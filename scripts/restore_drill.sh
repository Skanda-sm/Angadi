#!/usr/bin/env sh
# Quarterly backup restore + reconciliation drill
set -eu

if [ $# -lt 1 ]; then
    echo "Usage: $0 <backup_file.sql.gz[.enc]>"
    exit 1
fi

BACKUP_FILE="$1"
DRILL_DB="${DRILL_DB:-angadi_restore_drill}"
PG_HOST="${POSTGRES_HOST:-postgres}"
PG_USER="${POSTGRES_MIGRATOR_USER:-angadi_migrator}"

psql -h "$PG_HOST" -U "$PG_USER" -d postgres -c "DROP DATABASE IF EXISTS ${DRILL_DB};"
psql -h "$PG_HOST" -U "$PG_USER" -d postgres -c "CREATE DATABASE ${DRILL_DB};"

if [ "${BACKUP_FILE##*.}" = "enc" ]; then
    openssl enc -d -aes-256-cbc -pbkdf2 -in "$BACKUP_FILE" -pass env:BACKUP_PASSPHRASE \
      | gunzip | pg_restore -h "$PG_HOST" -U "$PG_USER" -d "$DRILL_DB" --no-owner
else
    gunzip -c "$BACKUP_FILE" | pg_restore -h "$PG_HOST" -U "$PG_USER" -d "$DRILL_DB" --no-owner
fi

POSTGRES_DB="$DRILL_DB" python backend/manage.py run_nightly_sync --reconcile --full
echo "Restore drill & full ledger reconciliation succeeded on ${DRILL_DB}."
