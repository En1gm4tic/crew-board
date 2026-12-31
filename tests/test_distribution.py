"""Integration between the board, server container and downloaded client."""

import io
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from conftest import get

ROOT = Path(__file__).resolve().parents[1]
KIT = {
    "crew.py",
    "desktop.py",
    "WINDOWS.md",
    "Connect Crew.cmd",
    "README.md",
    "crew_alerts/__init__.py",
    "crew_alerts/plugin.yaml",
    "crew_alerts/run_sync.py",
}

GENERATED = {"crew.json", "crew_alerts/crew.json"}


def test_signed_in_download_includes_only_the_public_client(team):
    client = team.seat("sam")
    ai = team.agent(client)
    url = "/crew/download/agent-kit.zip"
    assert ai.get(url).status_code == 403
    assert team.client().get(url).status_code == 401
    res = client.get(url)
    assert res.status_code == 200 and "no-store" in res.headers["cache-control"]
    with zipfile.ZipFile(io.BytesIO(res.content)) as package:
        assert package.testzip() is None
        assert set(package.namelist()) == {"Crew/" + x for x in KIT | GENERATED}
        for member in KIT:
            raw = (ROOT / "agents" / member).read_bytes().replace(b"\r\n", b"\n")
            if member.endswith(".cmd"):
                raw = raw.replace(b"\n", b"\r\n")
            assert package.read("Crew/" + member) == raw
        for member in GENERATED:
            settings = json.loads(package.read("Crew/" + member))
            assert settings["origin"] == team.config.origin
            assert set(settings) == {"name", "origin", "owner", "members", "repos", "resources"}
    assert client.get("/crew/download/credentials.env").status_code == 404
    assert get(ai, "/bootstrap")["me"]["id"] == "sam-ai"


def test_docker_includes_all_schema_dependencies_not_metadata_importer():
    docker = (ROOT / "Dockerfile").read_text()
    allow = (ROOT / ".dockerignore").read_text().splitlines()
    for name in ("sync/__init__.py", "sync/model.py", "sync/schema.py"):
        assert name in docker and "!" + name in allow
    assert all("!agents/" + x in allow for x in KIT)
    assert "refresh.py" not in docker and "!sync/refresh.py" not in allow


@pytest.mark.skipif(os.name != "nt", reason="cmd and Tk from a Windows installation")
def test_extracted_download_launches_actual_wizard_with_no_setup_side_effects(team, tmp_path):
    raw = team.owner.get("/crew/download/agent-kit.zip").content
    private = tmp_path / "AI tools ! and spaces"
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        package.extractall(private)
    launcher = private / "Crew" / "Connect Crew.cmd"
    cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
    result = subprocess.run(
        f'"{cmd}" /d /v:off /c call "{launcher}" --setup-only',
        check=False,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=20,
    )
    assert result.returncode == 0 and "Crew desktop ready" in result.stdout
    assert {
        p.relative_to(launcher.parent).as_posix() for p in launcher.parent.rglob("*") if p.is_file()
    } == KIT | GENERATED
