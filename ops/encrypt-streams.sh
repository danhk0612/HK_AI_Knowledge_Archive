#!/usr/bin/env bash
set -euo pipefail
encrypt() {
    openssl cms -encrypt -binary -stream -outform DER -aes-256-gcm \
        -out "$1" -recip "$cert" -keyopt rsa_padding_mode:oaep
}
pg_dump --no-owner --no-acl -Fc | encrypt "$stage/archive.dump.cms"
psql -XAt -v ON_ERROR_STOP=1 -c "SELECT object_key::text || '.blob' FROM attachment ORDER BY object_key" \
    | tar -C /files -cf - -T - | encrypt "$stage/files.tar.cms"
touch "$stage/complete"
