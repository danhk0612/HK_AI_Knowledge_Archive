#!/bin/sh
# Run on the operator's offline machine, using a trusted backup and empty output path.
set -eu
umask 077
test "$#" -eq 3 || { echo "usage: sh decrypt-backup.sh BACKUP_DIR PRIVATE_KEY NEW_OUTPUT_DIR" >&2; exit 2; }
src=$1
key=$2
dest=$3
test -f "$key" && test -f "$src/complete"
(cd "$src" && sha256sum -c SHA256SUMS)
mkdir "$dest"
trap 'rm -f "$dest/archive.dump" "$dest/files.tar" "$dest/SHA256SUMS"; rmdir "$dest" 2>/dev/null || :' EXIT
for item in archive.dump files.tar; do
    openssl cms -decrypt -binary -inform DER -in "$src/$item.cms" -inkey "$key" -out "$dest/$item"
done
(cd "$dest" && sha256sum archive.dump files.tar > SHA256SUMS)
trap - EXIT
