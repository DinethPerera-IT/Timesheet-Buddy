cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.."
setting() { sed -n "s/^$1=//p" .env | tail -1; }
pg() { docker compose exec -T db "$@"; }
