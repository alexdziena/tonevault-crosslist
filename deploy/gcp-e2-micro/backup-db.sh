#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${CROSSLIST_DB_PATH:-/var/lib/tonevault/gear_crosslist.db}"
BACKUP_DIR="${TONEVAULT_BACKUP_DIR:-/var/lib/tonevault/backups}"
RETENTION_DAYS="${TONEVAULT_BACKUP_RETENTION_DAYS:-14}"

if [[ ! -f "$DB_PATH" ]]; then
  echo "Database not found at $DB_PATH; skipping backup."
  exit 0
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$BACKUP_DIR/gear_crosslist-${STAMP}.db"

# Use SQLite online backup API (WAL-safe, no extra sqlite3 binary required)
python3 - "$DB_PATH" "$DEST" <<'PY'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=30.0)
dst = sqlite3.connect(dst_path)
try:
    with dst:
        src.backup(dst)
finally:
    dst.close()
    src.close()
PY

chmod 600 "$DEST"
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'gear_crosslist-*.db' -mtime "+${RETENTION_DAYS}" -delete
echo "Backup written: $DEST"
