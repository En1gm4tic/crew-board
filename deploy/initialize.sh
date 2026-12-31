#!/bin/bash
# First installation only. Creates the private store; starts and publishes nothing.
set -Eeuo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ ${1:-} == --new-store && $# == 1 ]] || { echo 'Use --new-store only on first installation.' >&2; exit 2; }
[[ -f crew.json ]] || { echo 'Copy crew.example.json to crew.json and edit it first.' >&2; exit 2; }
if [[ -e .env || -L .env || -n ${CREW_STORE_ID+set} ]]; then
    echo 'Refusing to initialize over an existing Crew configuration.' >&2
    exit 2
fi
volume=crew_crew-data
existing=$(docker volume ls -q --filter "name=^${volume}$")
if [[ -n $existing ]]; then echo 'Crew volume exists. Check its backup and identity.' >&2; exit 2; fi
# The container runs as its own user and must be able to read this file. It holds no secrets.
chmod 0644 crew.json
docker compose build board
once=(docker run --rm --network none -v "$PWD/crew.json:/srv/crew/crew.json:ro" "crew-board:${CREW_TAG:-local}")
host=$("${once[@]}" python -m board.config)
id=$("${once[@]}" python -c 'import secrets; print(secrets.token_hex(16))')
[[ -n $host && $id =~ ^[0-9a-f]{32}$ ]]
# This pin lives outside the database and the build context. An interrupted
# initialization must be inspected, not "fixed" by silently starting over.
(set -C; printf 'CREW_STORE_ID=%s\nCREW_HOST=%s\n' "$id" "$host" >.env)
docker volume create --label app=crew "$volume" >/dev/null
docker compose run --rm --no-deps -T board python -m board.admin init --fresh-store
echo 'New Crew store initialized. Back up .env separately, then start the board.'
