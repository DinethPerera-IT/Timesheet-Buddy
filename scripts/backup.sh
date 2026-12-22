#!/usr/bin/env bash
# Back up the database, encrypted, then copy it off this server. Run nightly by cron.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
key=$(setting BACKUP_AGE_RECIPIENT); dir=$(setting BACKUP_DIR)
remote=$(setting BACKUP_REMOTE); push=$(setting BACKUP_PUSH_URL)
[ -n "$key" ] && [ -n "$dir" ] || { echo "Set BACKUP_AGE_RECIPIENT and BACKUP_DIR in .env" >&2; exit 1; }

umask 077; mkdir -p "$dir"
out="$dir/timesheet-$(date +%F-%H%M%S).dump.age"
trap 'rm -f "$out.part"' EXIT
pg pg_dump -U timesheet -Fc timesheet | age -r "$key" > "$out.part"
mv "$out.part" "$out"
find "$dir" -name 'timesheet-*.dump.age' -mtime +30 -delete
echo "Backed up to $out"

if [ -z "$remote" ]; then
  echo "WARNING: BACKUP_REMOTE isn't set, so this backup is only on this server." >&2
  exit 2
fi
rclone copy "$out" "$remote"
rclone delete "$remote" --min-age 30d --include 'timesheet-*.dump.age'
echo "Copied to $remote"
[ -z "$push" ] || curl -fsS -o /dev/null --max-time 15 "$push"
