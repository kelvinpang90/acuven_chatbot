#!/usr/bin/env bash
# The database migrations of a deploy (CHAT-007).
#
# Run on the host by .github/workflows/deploy.yml, from the deploy directory,
# once the new images are pulled and before any container is switched, with
# BACKEND_IMAGE and FRONTEND_IMAGE exported. deploy/rehearse.sh runs it the same
# way in CI.
#
# A non-zero exit is what stops the deploy before `up -d`: the containers that
# were serving keep serving, and the workflow goes red.
#
# The migrations run from the new image, in a container of their own:
# - `compose run` rather than `docker run`, so the env_file and the networks are
#   the service's own and the migrations cannot be reading a different MYSQL_URL
#   or CHATBOT_ENV from the app that starts next;
# - a one-off container has a generated name and none of the service's network
#   aliases, so nothing is proxied to it and the running backend is not touched;
# - -T because the deploy's SSH session has no terminal; --no-deps because the
#   backend service depends on nothing here, and must never start anything.
#
# Which instance: the Demo's compose file and service unless CHATBOT_COMPOSE_FILE and
# CHATBOT_SERVICE name the production instance's (CHAT-025).
set -euo pipefail

compose_file="${CHATBOT_COMPOSE_FILE:-docker-compose.prod.yml}"
service="${CHATBOT_SERVICE:-backend}"

if ! docker compose -f "$compose_file" run --rm -T --no-deps "$service" alembic upgrade head; then
  echo "the migrations failed; no container has been switched, and what was serving still is"
  echo "fix what the error above names, then run this deploy again"
  # Worded against the wrong reading on purpose: with migrate off, deploy/check.sh
  # refuses a database the migrations have not reached, so the deploy stays red
  # either way; only a commit from before check.sh would switch unchecked.
  echo "do not turn the workflow's migrate input off to get past this: that is only for rolling back to a commit older than the database's schema"
  exit 1
fi
