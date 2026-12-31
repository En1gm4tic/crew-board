"""Configuration invariants. CI runs the real thing with tools/compose_smoke.sh."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_container_is_unprivileged_and_never_ships_dev_tools():
    docker = (ROOT / "Dockerfile").read_text()
    assert "--require-hashes" in docker and "USER 10021" in docker and "HEALTHCHECK" in docker
    assert not re.search(r"COPY\s+\.\s", docker)
    assert "tools/" not in docker and "crew.json" not in docker
    board = (ROOT / "compose.yaml").read_text().split("  edge:", 1)[0]
    assert "ports:" not in board and "docker.sock" not in board
    assert "cap_drop: [ALL]" in board and "read_only: true" in board
    assert "unless-stopped" in board and "no-new-privileges" in board


def test_only_the_reserved_proxy_address_is_trusted():
    board, edge = (ROOT / "compose.yaml").read_text().split("  edge:", 1)
    assert "CREW_PROXY_IP: 172.29.180.2" in board and "ipv4_address: 172.29.180.3" in board
    assert "ipv4_address: 172.29.180.2" in edge and "internal: true" in edge
    assert "header_up X-Crew-Client {remote_host}" in (ROOT / "deploy/Caddyfile").read_text()
    own = (ROOT / "compose.proxy.yaml").read_text()
    assert "CREW_PROXY_IP: 172.29.180.1" in own and '"127.0.0.1:' in own


def test_production_volume_and_pin_are_explicit_and_separate_from_upgrades():
    compose = (ROOT / "compose.yaml").read_text()
    assert "${CREW_STORE_ID" in compose
    volume = compose.split("\nvolumes:\n", 1)[1].split("\nnetworks:", 1)[0]
    assert "external: true" in volume and "crew_crew-data" in volume
    init = (ROOT / "deploy/initialize.sh").read_text()
    assert "--new-store" in init and "init --fresh-store" in init and "docker volume create" in init


def test_a_private_team_file_is_never_committed_or_built_in():
    assert "/crew.json" in (ROOT / ".gitignore").read_text().splitlines()
    assert "!crew.json" not in (ROOT / ".dockerignore").read_text().splitlines()
