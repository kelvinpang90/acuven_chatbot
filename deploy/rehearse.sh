#!/usr/bin/env bash
# A rehearsal of the deploy's migrate-check-switch step (CHAT-007), on this
# machine's Docker. CI's rehearsal job runs it; nothing on the host does.
#
# What is real: docker-compose.prod.yml, deploy/migrate.sh and deploy/check.sh
# exactly as committed, and the backend image built from this checkout. What
# stands in: a throwaway MySQL on a network called data_net, and a stock nginx
# as the frontend, which is not what is being rehearsed.
#
# What it shows, starting from the database as Demo had it before CHAT-007 (the
# audit tables the app made for itself, with rows, and no alembic_version):
# 1. the image refuses to serve on a database nobody migrated;
# 2. a first deploy migrates that database, keeps its rows, and comes up -- with
#    the industry demo tenant written by `demo seed` (CHAT-011) in a one-off
#    container in between, as the operator did on Demo: from CHAT-028 on, the
#    Demo app refuses to start without it; every switch here follows the
#    deploy's order: migrate.sh, then check.sh, then `up -d`;
# 3. when the migrations are refused, migrate.sh exits non-zero and the backend
#    that was serving is the same container, still running, still the old version;
# 4. once they pass, the switch brings up the new version;
# 5. when the migrations pass but the app would refuse to start (the industry
#    demo tenant has no active bot), check.sh exits non-zero and nothing is
#    switched;
# 6. with migrate off (check.sh alone), a database the image's migrations have
#    not reached is refused and nothing is switched;
# 7. and one newer than the image -- the rollback migrate off is for -- passes,
#    and the switch brings the old version back.
#
# 8. the production instance (CHAT-025) comes up beside the Demo from its own compose
#    file: refused on the Demo's database with nothing started, then migrated, checked
#    and serving on its own -- with no channel, so a customer's message is answered
#    with nothing done, and none of the Demo's routes -- while the Demo's container is
#    left alone.
#
# Along the way, the Demo runs with its usage report on (DESIGN_BILLING_USAGE.md 4.4)
# and a billing address that does not exist: one record waiting to be sent before
# step 2's containers is still waiting in the one step 4 replaces them with.
#
# Not shown here: a migration that fails halfway through its statements (both
# images carry the same migrations, so step 3's failure is the instance check
# refusing before any of them runs); a migration filing old rows under the
# industry demo tenant (this migrates before it seeds, so CHAT-017's 0003 finds
# no such tenant and its backfill branch is never reached: only the integration
# tests cover it); and
# what only the real deploy has -- the SSH action ending the remote script at
# the failed line, the host's own compose version, and the real database
# account's privileges.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO="$PWD"

BACKEND=ai_chatbot_backend
FRONTEND=ai_chatbot_frontend
MYSQL=rehearsal_mysql
UNMIGRATED=rehearsal_unmigrated
PRODUCTION=acuven_chatbot_backend
PRODUCTION_PROJECT=acuven_chatbot
OLD_IMAGE=rehearsal-backend:old
NEW_IMAGE=rehearsal-backend:new
NETWORKS=(proxy_net data_net)

# Never on a machine that has the real thing: everything below is created here
# and removed at the end, by name.
for name in "$BACKEND" "$FRONTEND" "$MYSQL" "$UNMIGRATED" "$PRODUCTION"; do
  if docker container inspect "$name" >/dev/null 2>&1; then
    echo "refusing to run: a container named $name already exists on this machine"
    exit 1
  fi
done
for network in "${NETWORKS[@]}"; do
  if docker network inspect "$network" >/dev/null 2>&1; then
    echo "refusing to run: a network named $network already exists on this machine"
    exit 1
  fi
done

# The deploy directory, as the host has it: the compose file, the script, and a
# backend/.env. A copy, so a developer's own backend/.env is never written over.
STAGE="$(mktemp -d)"
DEMO_PROJECT=rehearsal
export COMPOSE_PROJECT_NAME="$DEMO_PROJECT"

cleanup() {
  status=$?
  trap - EXIT
  cd "$REPO"
  docker rm -f "$BACKEND" "$FRONTEND" "$MYSQL" "$UNMIGRATED" "$PRODUCTION" >/dev/null 2>&1 || true
  # A one-off migration container that outlived its run, if there is one.
  docker ps -aq --filter label=com.docker.compose.project="$DEMO_PROJECT" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker ps -aq --filter label=com.docker.compose.project="$PRODUCTION_PROJECT" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker network rm "${NETWORKS[@]}" "${DEMO_PROJECT}_default" "${PRODUCTION_PROJECT}_default" >/dev/null 2>&1 || true
  for project in "$DEMO_PROJECT" "$PRODUCTION_PROJECT"; do
    docker volume rm "${project}_coexistence_data" "${project}_billing_data" >/dev/null 2>&1 || true
  done
  rm -rf "$STAGE"
  exit "$status"
}
trap cleanup EXIT

step() { printf '\n== %s\n' "$*"; }

fail() {
  echo "REHEARSAL FAILED: $*"
  docker logs --tail 40 "$BACKEND" 2>&1 | sed 's/^/  backend| /' || true
  exit 1
}

compose() { docker compose -f docker-compose.prod.yml "$@"; }

sql() { docker exec -e MYSQL_PWD=rehearsal "$MYSQL" mysql -uchatbot ai_chatbot -N -s -e "$1"; }

health() {
  docker exec "$BACKEND" python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).read().decode())" 2>/dev/null || true
}

serves() { [[ "$(health)" == *"\"commit\":\"$1\""* ]]; }

wait_until_serving() {
  for _ in $(seq 1 30); do
    if serves "$1"; then return 0; fi
    sleep 1
  done
  fail "the backend did not report commit $1 within 30s (last answer: $(health))"
}

backend_id() { docker inspect -f '{{.Id}}' "$BACKEND"; }

# record_waits <event id>: the serving backend has its usage report on and has
# opened the outbox itself, and this record is in it, not yet delivered. The app
# opens it on a thread of its own, so its log is given a few seconds. The record is
# read beside the app: the client's own command line would be refused the outbox.
record_waits() {
  local logs found
  for _ in $(seq 1 15); do
    logs="$(docker logs "$BACKEND" 2>&1)"
    if grep -q "outbox store opened" <<<"$logs"; then break; fi
    sleep 1
  done
  grep -q "usage report on" <<<"$logs" || fail "the backend did not start its usage report"
  grep -q "outbox store opened" <<<"$logs" || fail "the backend did not open its outbox"
  if grep -q "running degraded" <<<"$logs"; then fail "the backend could not use its outbox"; fi
  found="$(docker exec "$BACKEND" python -c "
import sqlite3, sys
outbox = sqlite3.connect('file:/data/billing/outbox.db?mode=ro', uri=True)
print(outbox.execute(\"SELECT COUNT(*) FROM usage_outbox WHERE event_id = ? AND status IN ('PENDING', 'SENDING')\", sys.argv[1:]).fetchone()[0])
" "$1" 2>&1)" || fail "the outbox could not be read: $(tail -3 <<<"$found")"
  [ "$found" = "1" ] || fail "the usage record is not waiting in the backend's outbox (found: $found)"
}

step "the Docker this runs on"
docker version --format 'engine {{.Server.Version}}'
docker compose version

step "build the backend image twice, as an old and a new commit"
docker build -q --build-arg GIT_SHA=old -t "$OLD_IMAGE" backend
docker build -q --build-arg GIT_SHA=new -t "$NEW_IMAGE" backend

step "stand in for the host: the two shared networks, a MySQL, the deploy directory"
for network in "${NETWORKS[@]}"; do docker network create "$network" >/dev/null; done
docker run -d --name "$MYSQL" --network data_net \
  -e MYSQL_ROOT_PASSWORD=rehearsal -e MYSQL_DATABASE=ai_chatbot \
  -e MYSQL_USER=chatbot -e MYSQL_PASSWORD=rehearsal mysql:8.0 >/dev/null
mkdir -p "$STAGE/backend" "$STAGE/deploy"
cp docker-compose.prod.yml "$STAGE/"
cp deploy/migrate.sh deploy/check.sh "$STAGE/deploy/"
# The master key and the demo number's settings are what `demo seed` reads.
# The key is made fresh for each run; the rest are short, obviously fake values.
printf '%s\n' "CHATBOT_ENV=demo" "MYSQL_URL=mysql://chatbot:rehearsal@$MYSQL:3306/ai_chatbot" \
  "CHATBOT_SECRETS_KEY=$(head -c 32 /dev/urandom | base64)" \
  "WHATSAPP_APP_SECRET=rehearsal-secret" "WHATSAPP_VERIFY_TOKEN=rehearsal-verify" \
  "WHATSAPP_ACCESS_TOKEN=rehearsal-token" "WHATSAPP_PHONE_NUMBER_ID=100000000000001" >"$STAGE/backend/.env"
# The usage report, on, as the Demo will have it; .invalid is a name that never resolves.
printf '%s\n' "BILLING_REPORT_ENABLED=true" "ACUVEN_BILLING_BASE_URL=http://billing.invalid" \
  "ACUVEN_BILLING_API_KEY=rehearsal-key" "ACUVEN_BILLING_KEY_VERSION=1" "ACUVEN_BILLING_API_SECRET=rehearsal-secret" \
  "ACUVEN_BILLING_TENANT_ID=rehearsal-tenant" "ACUVEN_BILLING_PROJECT_ID=rehearsal-project" \
  "ACUVEN_BILLING_OUTBOX_PATH=/data/billing/outbox.db" >>"$STAGE/backend/.env"
# Over TCP: the image's first start runs a temporary server that only listens
# on its socket, and answering there does not mean the real one is up.
for _ in $(seq 1 60); do
  if docker exec "$MYSQL" mysqladmin ping -h 127.0.0.1 -uchatbot -prehearsal --silent >/dev/null 2>&1; then break; fi
  sleep 2
done
docker exec "$MYSQL" mysqladmin ping -h 127.0.0.1 -uchatbot -prehearsal --silent >/dev/null 2>&1 || fail "MySQL did not come up"

cd "$STAGE"
export FRONTEND_IMAGE=nginx:1.27-alpine

step "the database as Demo had it: the audit log's own tables, with a row"
# The running app made these for itself before it had migrations. Migration 0001
# keeps a frozen copy of those statements; running them by hand, not through
# Alembic, gives the tables with no alembic_version beside them, whatever the
# app and the later migrations have become since.
docker run --rm -i --network data_net --env-file backend/.env "$OLD_IMAGE" python - <<'PY'
import os
import runpy

from app.services.mysql_url import connect, dsn

connection = connect(dsn(os.environ["MYSQL_URL"], feature="the rehearsal"))
with connection.cursor() as cursor:
    for statement in runpy.run_path("migrations/versions/0001_baseline.py")["SCHEMA"]:
        cursor.execute(statement)
connection.close()
PY
sql "INSERT INTO chat_messages (conversation_id, key_id, channel, bot_id, role, content, created_at) VALUES ('rehearsal', 'whatsapp:60100000000', 'whatsapp', 'retail', 'user', 'hello', NOW(3))"
[ "$(sql 'SELECT COUNT(*) FROM chat_messages')" = "1" ] || fail "the audit row was not written"

step "1. on a database nobody migrated, the image refuses to serve"
if output="$(timeout 60 docker run --name "$UNMIGRATED" --network data_net --env-file backend/.env "$OLD_IMAGE" 2>&1)"; then
  fail "the app ran to a clean exit on an unmigrated database"
fi
grep -q "migrations have not run" <<<"$output" || fail "the app did not stop for the reason expected: $(tail -5 <<<"$output")"
docker rm -f "$UNMIGRATED" >/dev/null 2>&1 || true
echo "refused: $(grep -o 'this database has no .*' <<<"$output" | head -1)"

step "2. a first deploy: migrate that database, then start"
export BACKEND_IMAGE="$OLD_IMAGE"
bash deploy/migrate.sh
[ "$(sql 'SELECT env FROM chatbot_instance')" = "demo" ] || fail "the migrations left no demo instance record"
[ "$(sql 'SELECT content FROM chat_messages')" = "hello" ] || fail "the audit row did not survive the migrations"
docker run --rm --network data_net --env-file backend/.env "$OLD_IMAGE" \
  python -m app.tenancy.cli demo seed --actor rehearsal --app-id 100000000000002 \
  --app-name "Rehearsal App" --waba-id 100000000000003 --display-number "+60 10-000 0000" \
  || fail "demo seed did not write the industry demo tenant"
bots="$(ls "$REPO"/backend/app/bots/data/*.json | wc -l)"
[ "$(sql "SELECT COUNT(*) FROM bot b JOIN tenant t ON t.id = b.tenant_id WHERE t.slug = 'industry-demo' AND b.status = 'active'")" -eq "$bots" ] \
  || fail "the industry demo tenant does not have the $bots bots of backend/app/bots/data"
bash deploy/check.sh
# One record written by a container that is gone before the app starts.
record="$(compose run --rm -T --no-deps backend python -c "
from acuven_billing_client import BillingClient, BillingClientConfig
client = BillingClient(BillingClientConfig.from_env())
print(client.record_llm_usage(provider='anthropic', model='rehearsal', usage_type='LLM_TOKEN', input_tokens=1, output_tokens=1, cache_creation_input_tokens=0, cache_read_input_tokens=0, request_id='rehearsal'))
client.close(3)
" | tail -1)"
[ -n "$record" ] || fail "no usage record was written"
compose up -d
wait_until_serving old
record_waits "$record"
echo "serving commit old, with a usage record waiting to be sent"

step "3. the next deploy's migrations are refused: nothing is switched"
serving="$(backend_id)"
# The record now says this is the other instance's database: what a deploy
# pointed at the wrong database by its connection string would find.
sql "UPDATE chatbot_instance SET env = 'production'"
export BACKEND_IMAGE="$NEW_IMAGE"
if output="$(bash deploy/migrate.sh 2>&1)"; then
  fail "migrate.sh exited 0 although the migrations were refused"
fi
grep -m1 "belongs to the production instance" <<<"$output" | sed 's/^/  migrate| /' || fail "migrate.sh failed, but not for the reason staged: $(tail -8 <<<"$output")"
[ "$(backend_id)" = "$serving" ] || fail "the backend container was replaced by a failed migration"
[ "$(docker inspect -f '{{.State.Running}}' "$BACKEND")" = "true" ] || fail "the backend is no longer running"
serves old || fail "the backend no longer reports commit old (answer: $(health))"
leftover="$(docker ps -aq --filter label=com.docker.compose.project="$COMPOSE_PROJECT_NAME" --filter label=com.docker.compose.oneoff=True)"
[ -z "$leftover" ] || fail "the migration's one-off container was left behind"
echo "migrate.sh exited non-zero; the same container still serves commit old"

step "4. the migrations pass: the switch brings up the new version"
sql "UPDATE chatbot_instance SET env = 'demo'"
bash deploy/migrate.sh
bash deploy/check.sh
compose up -d
wait_until_serving new
[ "$(backend_id)" != "$serving" ] || fail "the backend container was not replaced by the switch"
record_waits "$record"
echo "serving commit new, the usage record still waiting"

step "5. the migrations pass, but the app would refuse to start: nothing is switched"
serving="$(backend_id)"
# Nothing the migrations look at: a Demo whose industry demo tenant has no
# active bot, which only the app's own startup checks refuse.
sql "UPDATE bot b JOIN tenant t ON t.id = b.tenant_id SET b.status = 'disabled' WHERE t.slug = 'industry-demo'"
bash deploy/migrate.sh || fail "migrate.sh refused a database it had already migrated"
if output="$(bash deploy/check.sh 2>&1)"; then
  fail "check.sh exited 0 on a database the app would refuse to start on"
fi
grep -m1 "is missing or has no active bot" <<<"$output" | sed 's/^/  check| /' || fail "check.sh failed, but not for the reason staged: $(tail -8 <<<"$output")"
[ "$(backend_id)" = "$serving" ] || fail "the backend container was replaced although the check refused"
serves new || fail "the backend no longer reports commit new (answer: $(health))"
leftover="$(docker ps -aq --filter label=com.docker.compose.project="$COMPOSE_PROJECT_NAME" --filter label=com.docker.compose.oneoff=True)"
[ -z "$leftover" ] || fail "the check's one-off container was left behind"
sql "UPDATE bot b JOIN tenant t ON t.id = b.tenant_id SET b.status = 'active' WHERE t.slug = 'industry-demo'"
echo "check.sh exited non-zero after migrations that passed; the same container still serves commit new"

step "6. migrate off on a database the migrations have not reached: nothing is switched"
serving="$(backend_id)"
# Both images carry the same migrations, so the database is made to say it is
# behind them: what a deploy run with migrate off by mistake would find.
sql "UPDATE alembic_version SET version_num = '0001'"
export BACKEND_IMAGE="$OLD_IMAGE"
if output="$(bash deploy/check.sh 2>&1)"; then
  fail "check.sh exited 0 on a database the migrations have not reached"
fi
grep -m1 "this image's migrations go on to" <<<"$output" | sed 's/^/  check| /' || fail "check.sh failed, but not for the reason staged: $(tail -8 <<<"$output")"
[ "$(backend_id)" = "$serving" ] || fail "the backend container was replaced although the check refused"
serves new || fail "the backend no longer reports commit new (answer: $(health))"
leftover="$(docker ps -aq --filter label=com.docker.compose.project="$COMPOSE_PROJECT_NAME" --filter label=com.docker.compose.oneoff=True)"
[ -z "$leftover" ] || fail "the check's one-off container was left behind"
echo "check.sh exited non-zero; the same container still serves commit new"

step "7. migrate off for a rollback past the image's migrations: the check passes, the old version is back"
# A revision the image has never heard of: the database a later commit migrated.
sql "UPDATE alembic_version SET version_num = '9999_later'"
bash deploy/check.sh || fail "check.sh refused a database newer than the image"
compose up -d
wait_until_serving old
echo "serving commit old"

step "8. the production instance, beside the Demo"
demo="$(backend_id)"
mkdir -p "$STAGE/production/backend" "$STAGE/production/deploy"
cp "$REPO/docker-compose.production.yml" "$STAGE/production/"
cp "$REPO/deploy/migrate.sh" "$REPO/deploy/check.sh" "$REPO/deploy/healthcheck.sh" "$STAGE/production/deploy/"
docker exec -e MYSQL_PWD=rehearsal "$MYSQL" mysql -uroot -e \
  "CREATE DATABASE acuven_chatbot CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL PRIVILEGES ON acuven_chatbot.* TO 'chatbot'@'%'"
# From deploy/production.env.example itself, so a line there that the app refuses
# fails here. The first database is the Demo's: the mistake most easily made.
production_env() {
  sed -e "s#^MYSQL_URL=.*#MYSQL_URL=mysql://chatbot:rehearsal@$MYSQL:3306/$1#" \
    -e "s#^CHATBOT_SECRETS_KEY=.*#CHATBOT_SECRETS_KEY=$(head -c 32 /dev/urandom | base64)#" \
    "$REPO/deploy/production.env.example" >backend/.env
}
# The project's name comes from the compose file here, as on the host.
cd "$STAGE/production"
unset COMPOSE_PROJECT_NAME
export BACKEND_IMAGE="$NEW_IMAGE" CHATBOT_COMPOSE_FILE=docker-compose.production.yml CHATBOT_SERVICE=production_backend

# Step 7 left the Demo's database at a revision no image knows; put it back, so that
# what refuses is the instance check.
sql "UPDATE alembic_version SET version_num = '$(docker run --rm "$NEW_IMAGE" python -c "from app.switch_check import image_migrations; print(image_migrations().get_current_head())")'"
production_env ai_chatbot
if output="$(bash deploy/migrate.sh 2>&1)"; then
  fail "the production instance migrated the Demo's database"
fi
grep -m1 "belongs to the demo instance" <<<"$output" | sed 's/^/  migrate| /' || fail "migrate.sh failed, but not for the reason staged: $(tail -8 <<<"$output")"
if docker container inspect "$PRODUCTION" >/dev/null 2>&1; then fail "a production container was started although its migrations were refused"; fi

production_env acuven_chatbot
bash deploy/migrate.sh
bash deploy/check.sh
docker compose -f docker-compose.production.yml up -d
if ! bash deploy/healthcheck.sh "$PRODUCTION" new; then
  docker logs --tail 40 "$PRODUCTION" 2>&1 | sed 's/^/  production| /' || true
  fail "the production instance did not come up"
fi
if bash "$REPO/deploy/healthcheck.sh" "$PRODUCTION" another >/dev/null 2>&1; then fail "healthcheck.sh passed a commit the container does not run"; fi

# status <path> [body]: what the production instance answers, asked from inside it.
status() {
  docker exec "$PRODUCTION" python -c "
import sys, urllib.error, urllib.request
body = sys.argv[2].encode() if len(sys.argv) > 2 else None
request = urllib.request.Request('http://127.0.0.1:8000' + sys.argv[1], data=body)
try:
    print(urllib.request.urlopen(request, timeout=5).status)
except urllib.error.HTTPError as error:
    print(error.code)
" "$@"
}
message='{"entry":[{"changes":[{"field":"messages","value":{"metadata":{"phone_number_id":"100000000000001"},"messages":[{"from":"60100000000","id":"wamid.rehearsal","type":"text","text":{"body":"hello"}}]}}]}]}'
mounts="$(docker inspect -f '{{range .Mounts}}{{println .Name .Destination}}{{end}}' "$PRODUCTION")"
grep -qx "${PRODUCTION_PROJECT}_billing_data /data/billing" <<<"$mounts" ||
  fail "the production instance has no volume of its own at /data/billing"
[ "$(status /webhook/whatsapp "$message")" = "200" ] || fail "a message for a number with no channel was not taken as nothing to do"
[ "$(status /webhook/whatsapp)" = "403" ] || fail "the webhook's subscription check did not refuse a call with no token"
# By its name on proxy_net alone, as the shared nginx reaches it.
docker run --rm --network proxy_net "$NEW_IMAGE" python -c \
  "import urllib.request; urllib.request.urlopen('http://$PRODUCTION:8000/health', timeout=5)" ||
  fail "the production instance cannot be reached on proxy_net"
for path in /api/bots /console/tools; do
  [ "$(status "$path")" = "404" ] || fail "the production instance serves the Demo's $path"
done
rows="$(docker exec -e MYSQL_PWD=rehearsal "$MYSQL" mysql -uchatbot acuven_chatbot -N -s -e "SELECT (SELECT COUNT(*) FROM channel) + (SELECT COUNT(*) FROM chat_messages) + (SELECT COUNT(*) FROM customer_conversation)")"
[ "$rows" = "0" ] || fail "the production database has $rows channels, messages and conversations, not none"
[ "$(backend_id)" = "$demo" ] || fail "the Demo's container was replaced by the production instance's deploy"
[ "$(docker inspect -f '{{.State.Running}}' "$BACKEND")" = "true" ] || fail "the Demo's backend is no longer running"
serves old || fail "the Demo no longer reports commit old (answer: $(health))"
cd "$STAGE"
export COMPOSE_PROJECT_NAME="$DEMO_PROJECT"
echo "the production instance serves commit new; the Demo's container still serves commit old"

step "rehearsal passed"
