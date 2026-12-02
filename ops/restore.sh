#!/bin/sh
# Only restore to an empty isolated project, before starting its web process.
set -eu
test "$#" -eq 1
case "$1" in *[!a-zA-Z0-9-]*|'') exit 2;; esac
cd "/backups/$1"
test -s archive.dump && test -s files.tar || { echo "오프라인에서 복호화한 백업을 지정하세요." >&2; exit 1; }
sha256sum -c SHA256SUMS
exec 9</files
flock -n 9 || { echo "다른 복원이 진행 중입니다." >&2; exit 1; }
checksum=$(sha256sum SHA256SUMS)
marker="/files/.restore-${checksum%% *}"
tables=$(psql -XAt -v ON_ERROR_STOP=1 -c "SELECT tablename FROM pg_tables WHERE schemaname='public'")
if [ -d "$marker" ]; then
    # Only our unfinished restore of these exact backup contents can resume.
    test -z "$tables" || test "$tables" = archive_restore_hold
else
    test -z "$tables"
    contents=$(ls -A /files)
    test -z "$contents"
    mkdir "$marker"
fi
if [ -z "$tables" ]; then
    psql -X -v ON_ERROR_STOP=1 -c "CREATE TABLE archive_restore_hold (restored_at timestamptz DEFAULT now())"
fi
tar -C /files -xf files.tar
chown 10001:10001 /files
pg_restore --exit-on-error --single-transaction --no-owner --no-acl -d "$PGDATABASE" archive.dump
rmdir "$marker"
