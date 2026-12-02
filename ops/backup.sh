#!/bin/sh
set -eu
umask 077
cert=/backup-public/recipient.pem
test -s "$cert" || { echo "백업 공개 인증서가 필요합니다." >&2; exit 1; }
days=${BACKUP_RETENTION_DAYS:-90}
case "$days" in ''|*[!0-9]*) exit 2;; esac
test "$days" -ge 1 && test "$days" -le 36500 || exit 2
mkdir -p /backups
stage=$(mktemp -d /backups/.pending.XXXXXXXX)
export stage cert
trap 'rm -f "$stage/archive.dump.cms" "$stage/files.tar.cms" "$stage/SHA256SUMS" "$stage/complete"; rmdir "$stage" 2>/dev/null || :' EXIT
# The outer transaction holds the archive lock across both encrypted streams.
psql -X -q -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
SELECT pg_advisory_xact_lock(897663);
\! bash /ops/encrypt-streams.sh
COMMIT;
SQL
test -f "$stage/complete"
(cd "$stage" && sha256sum archive.dump.cms files.tar.cms > SHA256SUMS)
dest="/backups/cms-$(date -u +%Y%m%dT%H%M%SZ)-${stage##*.}"
mv "$stage" "$dest"
trap - EXIT
echo "$dest"
# Only prune completed backups created in this format. Legacy backups are retained.
find /backups -regextype posix-extended -mindepth 1 -maxdepth 1 -type d \
    -regex '/backups/cms-[0-9]{8}T[0-9]{6}Z-[[:alnum:]]{8}' -mmin "+$((days * 1440))" \
    -exec sh -ec 'for d do
        if test -f "$d/complete" && test -f "$d/SHA256SUMS"; then
            rm -f "$d/archive.dump.cms" "$d/files.tar.cms" "$d/SHA256SUMS" "$d/complete"
            rmdir "$d"
        fi
    done' sh {} +
