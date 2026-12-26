#!/usr/bin/env bash
# Prove a backup works: restore it into a spare database, count what's there, then remove it.
# Usage: scripts/restore-test.sh BACKUP.dump.age PRIVATE_KEY_FILE     The live data isn't touched.
# Use - as the key file to paste the key instead, so it's never saved on this server.
set -euo pipefail
file=$(readlink -f "${1:?Give the backup file}"); key=${2:?Give the private key file, or - to paste it}
[ "$key" = - ] || key=$(readlink -f "$key")
. "$(dirname "$(readlink -f "$0")")/common.sh"
count="SELECT (SELECT count(*) FROM users) || ' accounts, ' || (SELECT count(*) FROM shifts) || ' days, ' || (SELECT count(*) FROM shift_history) || ' changes'"
trap 'pg dropdb -U timesheet --if-exists restore_test' EXIT
pg dropdb -U timesheet --if-exists restore_test
pg createdb -U timesheet restore_test
age -d -i "$key" "$file" | pg pg_restore -U timesheet -d restore_test --exit-on-error --no-privileges
# Set apart from echo, so a failed query stops the script.
backup=$(pg psql -U timesheet -d restore_test -v ON_ERROR_STOP=1 -Atc "$count")
live=$(pg psql -U timesheet -d timesheet -v ON_ERROR_STOP=1 -Atc "$count")
echo "Backup: $backup"
echo "Live:   $live"
case "$backup" in
  "0 accounts"*|*", 0 days,"*) echo "FAILED: the backup opens, but there's no data in it." >&2; exit 1 ;;
esac
echo "Restore worked. Check the two lines are close. The backup can be a day behind."
