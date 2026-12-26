#!/usr/bin/env bash
# Update to the latest version: back up, download, test, then switch over. Stops if anything fails.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
if [ "${1:-}" != --downloaded ]; then
  scripts/backup.sh
  git pull --ff-only
  exec scripts/update.sh --downloaded   # carry on with the new version of this script
fi
for name in WEB_DB_PASSWORD BOT_DB_PASSWORD; do
  [ -n "$(setting $name)" ] || put $name "$(openssl rand -hex 24)"
done
scripts/test.sh
docker compose --profile whatsapp build
docker compose run --rm --build migrate
docker compose --profile whatsapp up -d --wait
web=$(setting PORT); bot=$(setting BOT_PORT)
curl -fsS -o /dev/null "http://127.0.0.1:${web:-3060}/healthz"
curl -fsS -o /dev/null "http://127.0.0.1:${bot:-3061}/healthz"
echo "Updated. The website and bot are both healthy."
