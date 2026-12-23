#!/usr/bin/env bash
# Back up the PostgreSQL database and the photos, encrypted with age. Nothing unencrypted is written to the disk.
# Usage: DATABASE_URL=... MEDIA_ROOT=... BACKUP_RECIPIENTS=/etc/spimas/backup-recipients deploy/backup.sh FOLDER
# The recipients file holds public keys (age1...). The secret keys that open the backups must not be on this server.
set -euo pipefail
umask 077
[ $# = 1 ] && [ -n "${DATABASE_URL:-}" ] && [ -d "${MEDIA_ROOT:-}" ] && [ -f "${BACKUP_RECIPIENTS:-}" ] || {
    echo "Usage: DATABASE_URL=... MEDIA_ROOT=... BACKUP_RECIPIENTS=FILE $0 FOLDER" >&2; exit 2; }
grep -qi "AGE-SECRET-KEY" "$BACKUP_RECIPIENTS" && { echo "Refused: $BACKUP_RECIPIENTS holds a secret key. Use only the public keys." >&2; exit 1; }
. "$(dirname "$0")/pg-connection.sh"
target="$1/spimas-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$1"; mkdir "$target"
trap 'rm -rf "$target"; echo "The backup failed, and its incomplete files were removed." >&2' ERR
pg_dump --format=custom | age --encrypt -R "$BACKUP_RECIPIENTS" -o "$target/database.dump.age"
tar -cz -C "$MEDIA_ROOT" . | age --encrypt -R "$BACKUP_RECIPIENTS" -o "$target/media.tgz.age"
(cd "$target" && sha256sum database.dump.age media.tgz.age > SHA256SUMS)
echo "$target"
