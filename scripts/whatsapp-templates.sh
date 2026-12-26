#!/usr/bin/env bash
# Ask WhatsApp to approve the reminder and timesheet wording, or see if it has yet. Safe to run again.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
docker compose --profile whatsapp exec -T bot python -m app.cli templates
