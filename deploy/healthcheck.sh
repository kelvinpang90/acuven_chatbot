#!/usr/bin/env bash
# Does this container's backend report this commit? (CHAT-025)
#
#   bash deploy/healthcheck.sh <container> <commit>
#
# For the production instance, which has no public address to ask yet. Run on the
# host by .github/workflows/deploy.yml after `up -d`, and by deploy/rehearse.sh in
# CI. It asks from inside the container, for about a minute, then exits non-zero.
#
# It never prints the container's log: the workflow's output is public, and the log
# can name customers.
set -euo pipefail

container="$1"
commit="$2"
body=""

for _ in $(seq 1 30); do
  body="$(docker exec "$container" python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).read().decode())" 2>/dev/null || true)"
  if [[ "$body" == *"\"commit\":\"$commit\""* ]]; then
    echo "$container reports commit $commit"
    exit 0
  fi
  sleep 2
done

echo "$container did not report commit $commit (last answer: ${body:0:200})"
docker inspect -f 'state: {{.State.Status}}, exit code: {{.State.ExitCode}}, restarts: {{.RestartCount}}' "$container" || true
echo "read its log on the host: docker logs --tail 50 $container"
exit 1
