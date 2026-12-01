#!/bin/sh
set -eu
while true; do
    hour=$(date +%H)
    today=$(date +%F)
    if [ "$hour" = "$BACKUP_HOUR" ] && [ ! -f "/backups/.done-$today" ]; then
        sh /ops/backup.sh && touch "/backups/.done-$today"
    fi
    sleep 60
done
