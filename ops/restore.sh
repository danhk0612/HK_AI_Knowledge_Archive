#!/bin/sh
# Only restore to an empty isolated project, before starting its web process.
set -eu
test "$#" -eq 1
case "$1" in *[!a-zA-Z0-9-]*|'') exit 2;; esac
cd "/backups/$1"
sha256sum -c SHA256SUMS
test -z "$(psql -XAt -v ON_ERROR_STOP=1 -c "SELECT tablename FROM pg_tables WHERE schemaname='public'")"
test -z "$(ls -A /files)"
tar -C /files -xf files.tar
chown 10001:10001 /files
pg_restore --exit-on-error --single-transaction --no-owner --no-acl -d "$PGDATABASE" archive.dump
psql -X -v ON_ERROR_STOP=1 -c "CREATE TABLE archive_restore_hold (restored_at timestamptz DEFAULT now())"
