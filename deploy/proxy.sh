#!/usr/bin/env bash
# frontend/nginx.conf, as committed, in the nginx its image runs on: what does
# the backend receive as the visitor's address? CI's rehearsal job runs it;
# nothing on the host does.
#
# The workbench locks a source address after too many failed sign-ins, so the
# address has to be the visitor's and not a proxy's (DESIGN_WORKBENCH 4.4). A
# second nginx stands in for the backend and answers with the header it got.
#
# Not shown here: that infra_nginx overwrites X-Real-IP with the visitor's
# address before this hop. That is vps_infra's configuration.
set -euo pipefail

cd "$(dirname "$0")/.."

IMAGE="$(sed -n 's/^FROM \(nginx:[^ ]*\).*/\1/p' frontend/Dockerfile)"
NETWORK=proxycheck
BACKEND=proxycheck_backend
FRONTEND=proxycheck_frontend
VISITOR=203.0.113.7

STAGE="$(mktemp -d)"
cleanup() {
  status=$?
  trap - EXIT
  docker rm -f "$BACKEND" "$FRONTEND" >/dev/null 2>&1 || true
  docker network rm "$NETWORK" >/dev/null 2>&1 || true
  rm -rf "$STAGE"
  exit "$status"
}
trap cleanup EXIT

fail() {
  echo "PROXY CHECK FAILED: $*"
  docker logs --tail 20 "$FRONTEND" 2>&1 | sed 's/^/  frontend| /' || true
  exit 1
}

cat >"$STAGE/backend.conf" <<'CONF'
server {
    listen 8000;
    default_type text/plain;
    location / { return 200 "backend $uri from [$http_x_real_ip]"; }
}
CONF
echo "the page" >"$STAGE/index.html"
chmod -R a+rX "$STAGE"

docker network create "$NETWORK" >/dev/null
docker run -d --name "$BACKEND" --network "$NETWORK" --network-alias ai_chatbot_backend \
  -v "$STAGE/backend.conf:/etc/nginx/conf.d/default.conf:ro" "$IMAGE" >/dev/null
docker run -d --name "$FRONTEND" --network "$NETWORK" \
  -v "$PWD/frontend/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "$STAGE/index.html:/usr/share/nginx/html/index.html:ro" "$IMAGE" >/dev/null

# get <path> [wget options]: the body, asked from inside the frontend container.
get() {
  local path="$1"
  shift
  docker exec "$FRONTEND" wget -qO- "$@" "http://127.0.0.1$path" 2>&1 || true
}

for _ in $(seq 1 30); do
  if [[ "$(get /health)" == "backend /health "* ]]; then break; fi
  sleep 1
done

expect() {
  local what="$1" wanted="$2" got="$3"
  [ "$got" = "$wanted" ] || fail "$what: wanted '$wanted', got '$got'"
  echo "ok: $what"
}

expect "the workbench gets the address the edge wrote" \
  "backend /api/workbench/session from [$VISITOR]" \
  "$(get /api/workbench/session --header "X-Real-IP: $VISITOR")"
# With no header to hand on, none is made up: the backend then takes the peer.
expect "the workbench gets no address when the edge wrote none" \
  "backend /api/workbench/session from []" \
  "$(get /api/workbench/session)"
# The other rules are as they were, and this is what the workbench would get
# without its own: the hop's address. It also shows the two can be told apart.
expect "the other routes still get the hop's address" \
  "backend /api/bots from [127.0.0.1]" \
  "$(get /api/bots --header "X-Real-IP: $VISITOR")"
# W-18's page has this address; opened or reloaded, it is the SPA's to answer.
expect "/workbench/ is a page" "the page" "$(get /workbench/)"

# The chat window rate-limits by the visitor's address (DESIGN_WEB_CHAT 6), so
# its API is held to the workbench's rule.
expect "the chat window's API gets the address the edge wrote" \
  "backend /api/widget/v1/messages from [$VISITOR]" \
  "$(get /api/widget/v1/messages --header "X-Real-IP: $VISITOR")"
expect "the chat window's API gets no address when the edge wrote none" \
  "backend /api/widget/v1/messages from []" \
  "$(get /api/widget/v1/messages)"
# Its pages and files are the backend's, not the SPA's: with the switch off they
# have to be the backend's 404, not index.html.
expect "/widget/ goes to the backend" \
  "backend /widget/v1/loader.js from [$VISITOR]" \
  "$(get /widget/v1/loader.js --header "X-Real-IP: $VISITOR")"
# The business systems' callbacks are the backend's too (DESIGN_INTEGRATION.md 15.19).
expect "/acuven-support/ goes to the backend" \
  "backend /acuven-support/v1/callbacks/confirmation from [$VISITOR]" \
  "$(get /acuven-support/v1/callbacks/confirmation --header "X-Real-IP: $VISITOR")"
expect "/ is a page" "the page" "$(get /)"
expect "/console is a page" "the page" "$(get /console)"

echo "proxy check passed"
