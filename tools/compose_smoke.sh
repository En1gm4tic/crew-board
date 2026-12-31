#!/bin/bash
# CI only: a real first installation on a throwaway machine, through Caddy's local certificate.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
[[ ${CI:-} == true && ! -e .env && ! -e crew.json ]] || { echo 'Run only in disposable CI.' >&2; exit 2; }
sed 's#https://crew.example.com#https://localhost#' crew.example.json >crew.json
bash deploy/initialize.sh --new-store
if bash deploy/initialize.sh --new-store; then echo 'Initialized twice.' >&2; exit 1; fi
status(){ curl -ksS -o /dev/null -w '%{http_code}' --retry 15 --retry-delay 1 --retry-all-errors "$@"; }
expect(){ local want=$1 got; shift; got=$(status "$@"); [[ $got == "$want" ]] || { echo "$* gave $got, not $want" >&2; exit 1; }; }

docker compose --profile https up -d --wait
expect 200 https://localhost/crew/healthz
expect 200 https://localhost/crew/
expect 302 https://localhost/
expect 308 http://localhost/crew/
expect 401 https://localhost/crew/api/bootstrap
expect 401 -X POST -H 'Content-Type: application/json' -d '{}' https://localhost/crew/mcp

# Join as the owner with the documented command, then read the board.
docker compose exec -T board python -m board.admin invite alex --link --out /tmp/owner.link
link=$(docker compose exec -T board cat /tmp/owner.link)
[[ $link == https://localhost/crew/#invite=crew_inv_* ]]
jar=$(mktemp)
printf '{"token":"%s","password":"disposable-%s"}' "${link#*#invite=}" "$RANDOM$RANDOM" |
    curl -ksSf -o /dev/null -c "$jar" -H 'Origin: https://localhost' -H 'Content-Type: application/json' -d @- https://localhost/crew/api/auth/join
curl -ksSf -b "$jar" https://localhost/crew/api/bootstrap | grep -q '"name":"Acme Crew"'

# Work and a signed webhook through the real proxy.
api=(curl -ksSf -b "$jar" -H 'Origin: https://localhost' -H 'Content-Type: application/json' -H 'X-Crew-Seat: alex')
"${api[@]}" -d '{"title":"Smoke","body":"Run it","resource":"test-bench","nonce":"3f0f6a52-7d0c-4c39-9d8e-0a3c1c1f1a11"}' \
    https://localhost/crew/api/jobs | grep -q '"state":"ready"'
secret=$(openssl rand -hex 32)
printf 'CREW_WEBHOOK_SECRET=%s\n' "$secret" >>.env
docker compose --profile https up -d --wait
event='{"ref":"refs/heads/smoke","after":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repository":{"full_name":"acme/app","pushed_at":1}}'
sign=$(printf %s "$event" | openssl dgst -sha256 -hmac "$secret" | sed 's/^.* //')
hook=(-X POST -H 'Content-Type: application/json' -H 'X-GitHub-Event: push' -d "$event" https://localhost/crew/api/github)
expect 200 -H "X-Hub-Signature-256: sha256=$sign" "${hook[@]}"
expect 401 -H 'X-Hub-Signature-256: sha256=00' "${hook[@]}"
curl -ksSf -b "$jar" https://localhost/crew/api/bootstrap | grep -q 'tree/smoke'

# A new member and repository in crew.json appear after a restart, with the session intact.
python3 - <<'PY'
import json
team = json.load(open("crew.json"))
team["members"].append({"id": "jo", "name": "Jo"})
team["repos"].append({"id": "docs", "name": "Docs", "github": "acme/docs"})
json.dump(team, open("crew.json", "w"))
PY
docker compose restart board
docker compose --profile https up -d --wait
curl -ksSf -b "$jar" https://localhost/crew/api/bootstrap | grep '"jo-ai"' | grep -q 'acme/docs'

# The same store behind someone else's proxy.
docker compose --profile https stop edge
docker compose -f compose.yaml -f compose.proxy.yaml up -d --wait --force-recreate board
expect 200 -H 'Host: localhost' http://127.0.0.1:8874/crew/healthz
expect 400 http://127.0.0.1:8874/crew/healthz
echo 'COMPOSE SMOKE OK'
