#!/bin/sh
set -eu
id=$(psql -XAt -v ON_ERROR_STOP=1 -c "SELECT max(id) FROM backup_request WHERE completed_at IS NULL")
if [ -n "$id" ]; then
    sh /ops/backup.sh
    psql -Xq -v ON_ERROR_STOP=1 -c "UPDATE backup_request SET completed_at=now() WHERE completed_at IS NULL AND id <= $id"
fi
