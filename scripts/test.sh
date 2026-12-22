#!/usr/bin/env bash
# Run the tests in a separate database. Your real data isn't touched.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
docker compose up -d --wait db
trap 'pg dropdb -U timesheet --if-exists timesheet_test' EXIT
pg dropdb -U timesheet --if-exists timesheet_test
pg createdb -U timesheet timesheet_test
docker compose --profile test run --rm --build test
