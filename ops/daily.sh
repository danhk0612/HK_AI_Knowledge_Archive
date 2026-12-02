#!/bin/sh
set -eu
while true; do
    if [ ! -s /backup-public/recipient.pem ]; then
        sleep 60
        continue
    fi
    hour=$(date +%H)
    today=$(date +%F)
    if [ "$hour" -ge "$BACKUP_HOUR" ] && [ ! -f "/backups/.done-$today" ]; then
        sh /ops/backup.sh && touch "/backups/.done-$today"
    fi
    sh /ops/requested.sh
    sleep 60
done
