#!/usr/bin/env bash
# Prove a backup works: restore it into a spare database, count what's there, then remove it.
# Usage: scripts/restore-test.sh BACKUP.dump.age PRIVATE_KEY_FILE     The live data isn't touched.
set -euo pipefail
file=$(readlink -f "${1:?Give the backup file}"); key=$(readlink -f "${2:?Give the private key file}")
. "$(dirname "$(readlink -f "$0")")/common.sh"
count="SELECT (SELECT count(*) FROM users) || ' accounts, ' || (SELECT count(*) FROM shifts) || ' days, ' || (SELECT count(*) FROM shift_history) || ' changes'"
trap 'pg dropdb -U timesheet --if-exists restore_test' EXIT
pg dropdb -U timesheet --if-exists restore_test
pg createdb -U timesheet restore_test
age -d -i "$key" "$file" | pg pg_restore -U timesheet -d restore_test --exit-on-error
echo "Backup: $(pg psql -U timesheet -d restore_test -Atc "$count")"
echo "Live:   $(pg psql -U timesheet -d timesheet -Atc "$count")"
echo "Restore worked."
