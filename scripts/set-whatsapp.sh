#!/usr/bin/env bash
# Ask for the WhatsApp settings and save them in .env. Secrets aren't shown as you paste them.
# Press Enter to keep a value that's already set.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
[ -f .env ] || { echo "There's no .env here yet. Set up phase 1 first." >&2; exit 1; }
umask 077
tmp=
trap '[ -z "$tmp" ] || rm -f "$tmp"' EXIT   # don't leave secrets behind if interrupted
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
  if [ -n "$v" ] && ! [[ $v =~ ${4:-.} ]]; then
    echo "  That doesn't look right, so it wasn't saved. ${5:-}"
  elif [ -n "$v" ]; then
    put "$1" "$v"
  fi
  [ -n "$(setting "$1")" ] && echo "  $1 is set" || echo "  $1 is still EMPTY"
}
ask WA_NUMBER "The bot's WhatsApp number, with country code" "" '^\+?([0-9]{8,14}|[0-9]+[()-][0-9()-]+)$' "It should look like +1 555 000 0000. A 15 or 16 digit number is one of Meta's IDs."
ask WA_ACCOUNT_ID "WhatsApp Business Account ID" "" '^[0-9]{12,20}$' "It should be a long number with no +."
ask WA_PHONE_ID "Phone number ID" "" '^[0-9]{12,20}$' "It should be a long number with no +."
ask WA_TOKEN "Permanent access token (hidden)" secret '^EAA' "The token starts with EAA. You may have pasted the app secret."
ask WA_APP_SECRET "App secret (hidden)" secret '^[0-9a-f]{32}$' "The app secret is 32 letters and numbers. You may have pasted the token."
ask CONTACT_EMAIL "Contact email for the public privacy page"
[ -n "$(setting WA_VERIFY_TOKEN)" ] || put WA_VERIFY_TOKEN "$(openssl rand -hex 24)"
echo; echo "Paste this into Meta as the verify token:"; setting WA_VERIFY_TOKEN
