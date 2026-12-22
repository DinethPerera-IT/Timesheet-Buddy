#!/usr/bin/env bash
# Ask for the WhatsApp settings and save them in .env. Secrets aren't shown as you paste them.
# Press Enter to keep a value that's already set.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
[ -f .env ] || { echo "There's no .env here yet. Set up phase 1 first." >&2; exit 1; }
umask 077
put() {
  tmp=$(mktemp .env.XXXXXX)
  grep -v "^$1=" .env > "$tmp" || true
  [ -z "$(tail -c1 "$tmp")" ] || echo >> "$tmp"
  printf '%s=%s\n' "$1" "$2" >> "$tmp"
  mv "$tmp" .env
}
ask() {
  local hide=() v
  [ "${3:-}" = secret ] && hide=(-s)
  read -r "${hide[@]}" -p "$2: " v; [ "${3:-}" = secret ] && echo
  v=$(printf %s "$v" | tr -d '[:space:]')
  [ -z "$v" ] || put "$1" "$v"
  [ -n "$(setting "$1")" ] && echo "  $1 is set" || echo "  $1 is still EMPTY"
}
ask WA_NUMBER "The bot's WhatsApp number, with country code"
ask WA_PHONE_ID "Phone number ID"
ask WA_TOKEN "Permanent access token (hidden)" secret
ask WA_APP_SECRET "App secret (hidden)" secret
ask CONTACT_EMAIL "Contact email for the public privacy page"
[ -n "$(setting WA_VERIFY_TOKEN)" ] || put WA_VERIFY_TOKEN "$(openssl rand -hex 24)"
echo; echo "Paste this into Meta as the verify token:"; setting WA_VERIFY_TOKEN
