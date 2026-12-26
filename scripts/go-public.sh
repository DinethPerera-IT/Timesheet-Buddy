#!/usr/bin/env bash
# Move the website to a public address behind Cloudflare. Doesn't touch the tunnel itself.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
host=${1:?Give the address without https://, like timesheets.example.com}
[[ $host =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "That should look like timesheets.example.com" >&2; exit 1; }
echo "Now: $(setting PUBLIC_URL)"
put PUBLIC_URL "https://$host"
put VISITOR_IP_HEADER CF-Connecting-IP
docker compose up -d --wait web
echo "New: https://$host"
echo "To go back: put the old address in PUBLIC_URL, empty VISITOR_IP_HEADER, then docker compose up -d --wait web"
