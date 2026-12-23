#!/bin/sh
# Daily dump to /backups, kept for 14 days. A partial dump never gets the final name.
while true; do
  file="/backups/jobs-$(date +%Y%m%d-%H%M%S).dump"
  if pg_dump -Fc -f "$file.part" && mv "$file.part" "$file"; then
    echo "backup ok: $file"
    find /backups -name 'jobs-*.dump' -mtime +14 -delete
    sleep 86400
  else
    echo "backup FAILED, retrying in 10 minutes" >&2
    rm -f "$file.part"
    sleep 600
  fi
done
