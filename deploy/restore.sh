#!/usr/bin/env bash
# Restore a backup into an EMPTY database and an EMPTY photo folder, so it can never overwrite data.
# Usage: DATABASE_URL=<empty database> MEDIA_ROOT=<empty folder> BACKUP_IDENTITY=<secret key file> deploy/restore.sh BACKUP
# Only check a backup: BACKUP_IDENTITY=... deploy/restore.sh --check BACKUP
set -euo pipefail
umask 027
check=; [ "${1:-}" = --check ] && { check=1; shift; }
[ $# = 1 ] && [ -f "${BACKUP_IDENTITY:-}" ] && { [ -n "$check" ] || { [ -n "${DATABASE_URL:-}" ] && [ -n "${MEDIA_ROOT:-}" ]; }; } || {
    echo "Usage: DATABASE_URL=... MEDIA_ROOT=... BACKUP_IDENTITY=FILE $0 BACKUP   or   BACKUP_IDENTITY=FILE $0 --check BACKUP" >&2; exit 2; }
unlock() { age --decrypt -i "$BACKUP_IDENTITY" "$1"; }
(cd "$1" && sha256sum --check --quiet SHA256SUMS)
# Read everything once before anything is written: age also detects a changed or shortened file.
unlock "$1/database.dump.age" | { pg_restore --list > /dev/null; cat > /dev/null; }  # --list stops after the table of contents
unlock "$1/media.tgz.age" | tar -tz > /dev/null
[ -z "$check" ] || { echo "The backup is complete and can be opened."; exit; }
. "$(dirname "$0")/pg-connection.sh"
tables=$(psql -XAtc "select count(*) from pg_tables where schemaname = 'public'")
[ "$tables" = 0 ] || { echo "Refused: this database already has $tables tables. Create a new one." >&2; exit 1; }
mkdir -p "$MEDIA_ROOT"
[ -z "$(ls -A "$MEDIA_ROOT")" ] || { echo "Refused: $MEDIA_ROOT is not empty." >&2; exit 1; }
unlock "$1/database.dump.age" | pg_restore --exit-on-error --single-transaction --no-owner --dbname="$PGDATABASE"
unlock "$1/media.tgz.age" | tar -xz -C "$MEDIA_ROOT"
echo "Restored. Run 'manage.py migrate --check', then point the site at the new database and folder."
