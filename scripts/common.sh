cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.."
setting() { sed -n "s/^$1=//p" .env | tail -1; }
pg() { docker compose exec -T db "$@"; }
# Set one value in .env. In a subshell, so its clean-up can't affect the script using it.
put() (
  umask 077
  tmp=$(mktemp .env.XXXXXX)
  trap 'rm -f "$tmp"' EXIT   # don't leave secrets behind if interrupted
  grep -v "^$1=" .env > "$tmp" || true
  [ -z "$(tail -c1 "$tmp")" ] || echo >> "$tmp"
  printf '%s=%s\n' "$1" "$2" >> "$tmp"
  mv "$tmp" .env
)
