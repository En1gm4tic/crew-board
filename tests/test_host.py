"""Optional: exercise Hermes's own plugin dispatcher only inside an empty QA home."""

import os
import subprocess
import uuid
from pathlib import Path

import pytest
from live_fixture import ROOT, clean_env, live_board


@pytest.mark.skipif(
    not os.getenv("CREW_TEST_HERMES_PYTHON"),
    reason="set CREW_TEST_HERMES_PYTHON to an installed Hermes Python",
)
def test_hermes_runtime_in_project_only(tmp_path):
    with live_board(tmp_path) as board:
        home = tmp_path / "qa-home"
        home.mkdir()
        scope = tmp_path / "project"
        checkout = scope / "builders" / "worktree"
        checkout.mkdir(parents=True)
        owner = board.join("alex")
        sam = board.join("sam")
        key = board.key(owner)
        ticket = sam.post(
            "threads",
            json={
                "title": "Only on the team board",
                "body": "NO-TRANSCRIPT-CONTENT",
                "to": ["atlas"],
                "kind": "question",
                "nonce": str(uuid.uuid4()),
            },
        )
        ticket.raise_for_status()
        tid = ticket.json()["id"]
        probe = Path(__file__).with_name("host_probe.py")
        env = clean_env(CREW_AGENT_KEY=key, CREW_PROJECT_ROOT=str(scope), HERMES_OFFLINE="1")
        env.update(
            dict.fromkeys(
                [
                    "HERMES_HOME",
                    "HOME",
                    "LOCALAPPDATA",
                    "APPDATA",
                    "USERPROFILE",
                    "TMPDIR",
                    "TMP",
                    "TEMP",
                ],
                str(home),
            )
        )
        proc = subprocess.run(
            [
                os.environ["CREW_TEST_HERMES_PYTHON"],
                "-I",
                "-B",
                str(probe),
                str(ROOT / "agents" / "crew_alerts"),
                board.origin,
                str(tid),
            ],
            cwd=checkout,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        output = proc.stdout + proc.stderr
        assert not any(x in output for x in (key, "NO-TRANSCRIPT-CONTENT", "Only on the team board"))
        if proc.returncode or "SCOPED HOST ALERTS OK" not in proc.stdout:
            raise AssertionError(output[-1500:])
        print(proc.stdout.strip())
        assert board.client(key).get("inbox").json()["unread"] == 1
