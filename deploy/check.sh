#!/usr/bin/env bash
# The check of every deploy, the last step before it switches containers.
#
# Run on the host by .github/workflows/deploy.yml from the deploy directory,
# once the new images are pulled and after deploy/migrate.sh (or in its place,
# with the workflow's migrate input off), before any container is switched,
# with BACKEND_IMAGE and FRONTEND_IMAGE exported. deploy/rehearse.sh runs it the
# same way in CI.
#
# The new image checks, in a one-off container, that it would start on the
# database as it is, and that the database is not one its migrations have yet
# to reach (app/switch_check.py). A non-zero exit stops the deploy before
# `up -d`: the containers that were serving keep serving, and the workflow
# goes red. `compose run --rm -T --no-deps` for the reasons migrate.sh gives.
#
# Which instance: the Demo's compose file and service unless CHATBOT_COMPOSE_FILE and
# CHATBOT_SERVICE name the production instance's (CHAT-025).
set -euo pipefail

compose_file="${CHATBOT_COMPOSE_FILE:-docker-compose.prod.yml}"
service="${CHATBOT_SERVICE:-backend}"

if ! docker compose -f "$compose_file" run --rm -T --no-deps "$service" python -m app.switch_check; then
  echo "the check before switching failed: the new image would not start on this database; no container has been switched, and what was serving still is"
  echo "(if this run migrated, what is serving now runs on the migrated database, as it would after any later step failing)"
  echo "if it says the migrations have not reached the database, run this deploy again with migrate on; otherwise fix what it names, then run this deploy again"
  exit 1
fi
