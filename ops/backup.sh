#!/bin/sh
set -eu
umask 077
mkdir -p /backups
stage=$(mktemp -d /backups/.pending.XXXXXXXX)
export stage
# All source-file writes, removals and garbage collection take the same lock.
# pg_dump supplies the consistent database snapshot while the file set is stable.
psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
SELECT pg_advisory_xact_lock(897663);
\! pg_dump --no-owner --no-acl -Fc -f "$stage/archive.dump" && psql -XAt -v ON_ERROR_STOP=1 -c "SELECT object_key FROM attachment ORDER BY object_key" > "$stage/objects" && sed "s/$/.blob/" "$stage/objects" > "$stage/paths" && tar -C /files -cf "$stage/files.tar" -T "$stage/paths" && touch "$stage/complete"
COMMIT;
SQL
test -f "$stage/complete"
(cd "$stage" && sha256sum archive.dump files.tar > SHA256SUMS)
dest="/backups/$(date -u +%Y%m%dT%H%M%SZ)-${stage##*.}"
mv "$stage" "$dest"
echo "$dest"
