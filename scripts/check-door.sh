#!/usr/bin/env bash
# Builds the page, publishes it and asks the real door (deploy/compose.yml: web) for it, then for
# the API of two stand-in backends, one after the other. Run by CI. It makes an empty deploy/.env and deploy/gate.caddy, and removes its
# volumes, so it refuses to run on a machine that has its own.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -e deploy/.env || -e deploy/gate.caddy ]]; then
  echo "deploy/.env or deploy/gate.caddy exists: this looks like a real machine" >&2
  exit 1
fi
export SITE_ADDRESS=http://localhost WEBSITE_ADDRESS=http://website.localhost
# Only the ports asked below: CI's machine sometimes has 443 taken, and then the door can't start.
ports=$(mktemp --suffix=.yml)
cat > "$ports" <<'YAML'
services:
  web:
    ports: !override
      - "80:80"
      - "127.0.0.1:8000:8001"
YAML
compose=(docker compose -p check-door -f deploy/compose.yml -f "$ports")
touch deploy/.env deploy/gate.caddy
trap 'docker rm -f check-door-old check-door-new > /dev/null 2>&1; "${compose[@]}" down -v > /dev/null 2>&1 || true; rm -f deploy/.env deploy/gate.caddy "$ports"' EXIT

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

# Which backend answers is the name in /etc/caddy/backend, read for every request: that is how
# deploy.sh moves the visitors with no reload.
caddy=$(docker inspect -f '{{.Config.Image}}' "$("${compose[@]}" ps -q web)")
for name in old new; do
  docker run -d --name "check-door-$name" --network check-door_default "$caddy" \
    caddy respond --listen :8000 --body "$name" > /dev/null
done
for name in old new; do
  "${compose[@]}" exec -T web sh -c "echo check-door-$name > /etc/caddy/backend"
  for address in http://127.0.0.1/api/x http://127.0.0.1:8000/api/x; do
    got=$(curl -s -m 40 -H "Host: localhost" "$address")
    if [[ "$got" != "$name" ]]; then
      echo "$address answered '$got', not the $name backend" >&2
      exit 1
    fi
  done
done
echo "The door serves the page, its files, the website and the backend it is pointed at."
