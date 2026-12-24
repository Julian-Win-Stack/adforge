#!/usr/bin/env bash
# Builds the page, publishes it and asks the real door (deploy/compose.yml: web) for it, with no
# backend. Run by CI. It makes an empty deploy/.env and deploy/gate.caddy, and removes its
# volumes, so it refuses to run on a machine that has its own.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -e deploy/.env || -e deploy/gate.caddy ]]; then
  echo "deploy/.env or deploy/gate.caddy exists: this looks like a real machine" >&2
  exit 1
fi
export SITE_ADDRESS=http://localhost WEBSITE_ADDRESS=http://website.localhost
compose=(docker compose -p check-door -f deploy/compose.yml)
touch deploy/.env deploy/gate.caddy
trap '"${compose[@]}" down -v > /dev/null 2>&1 || true; rm -f deploy/.env deploy/gate.caddy' EXIT

"${compose[@]}" build page
"${compose[@]}" run --rm --no-deps -T page
"${compose[@]}" up -d --no-deps web

# expect <path> <host> <status> <Cache-Control>
expect() {
  local got
  got=$(curl -s --retry 10 --retry-all-errors --retry-delay 1 -o /tmp/door-body -H "Host: $2" \
    -w '%{http_code} %header{cache-control}' "http://127.0.0.1$1")
  if [[ "$got" != "$3 $4" ]]; then
    echo "$2$1 answered '$got', not '$3 $4'" >&2
    exit 1
  fi
}
expect /version.json localhost 200 no-cache
expect /chats/any localhost 200 no-cache
expect / localhost 200 no-cache
asset=$(grep -o '/assets/[^"]*\.js' /tmp/door-body | head -n 1)
[[ -n "$asset" ]]
expect "$asset" localhost 200 ""
expect / website.localhost 200 ""
expect /fonts/inter.woff2 website.localhost 200 ""
expect /login website.localhost 302 ""
expect /assets/missing.js localhost 404 ""
echo "The door serves the page, its files and the website."
