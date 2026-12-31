"""The authenticated Windows ZIP must work through real pairing, not just open."""

import importlib.util
import io
import json
import os
import subprocess
import time
import uuid
import zipfile
from pathlib import Path

import pytest
from live_fixture import clean_env, live_board


@pytest.mark.skipif(os.name != "nt", reason="Windows Tk kit")
def test_wizard_to_browser_approval_to_offline_inbox_without_real_profile(tmp_path, monkeypatch):
    import tkinter as tk

    with live_board(tmp_path) as board:
        owner = board.join("alex")
        person = board.join("riley")
        ticket = owner.post(
            "threads",
            json={
                "title": "Awaiting the first pairing",
                "kind": "question",
                "to": ["riley-ai"],
                "body": "What should we check?",
                "nonce": str(uuid.uuid4()),
            },
        )
        ticket.raise_for_status()
        tid = ticket.json()["id"]
        kit = person.get(board.origin + "/crew/download/agent-kit.zip")
        kit.raise_for_status()
        install = tmp_path / "Crew ! Agent (test)"
        with zipfile.ZipFile(io.BytesIO(kit.content)) as z:
            z.extractall(install)
        path = tmp_path / "device" / "agent.key"
        monkeypatch.setenv("CREW_AGENT_KEY_FILE", str(path))
        monkeypatch.setenv("CREW_TEST_ORIGIN", board.origin)
        monkeypatch.delenv("CREW_AGENT_KEY", raising=False)
        profile = install / "Crew"
        spec = importlib.util.spec_from_file_location("downloaded_crew", profile / "desktop.py")
        ui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ui)
        root = tk.Tk()
        root.withdraw()
        wizard = ui.Wizard(root)

        def until(state):
            deadline = time.monotonic() + 18
            while time.monotonic() < deadline and wizard.state not in (state, "failed"):
                root.update()
                time.sleep(0.02)
            assert not root.winfo_ismapped()
            assert wizard.state == state

        try:
            opened, copied = [], []
            monkeypatch.setattr(os, "startfile", opened.append)
            monkeypatch.setattr(root, "clipboard_clear", copied.clear)
            monkeypatch.setattr(root, "clipboard_append", copied.append)
            wizard.buttons["Other MCP"].invoke()
            wizard.buttons["Get pairing code"].invoke()
            until("waiting")
            assert not opened and not path.exists()
            wizard.buttons["Open Crew"].invoke()
            assert opened == [board.origin + "/crew/#pair"]
            # Exercise the real approval endpoints. No personal browser or clipboard.
            check = person.post("account/pair/check", json={"code": wizard.code})
            assert check.json()["actor"] == "riley-ai" and not path.exists()
            authorization = person.post("account/pair", json={"code": wizard.code, "approve": True})
            authorization.raise_for_status()
            ref = authorization.json()["reference"]
            until("paired")
            wizard.buttons["Copy JSON"].invoke()
            server = json.loads(copied[0])["mcpServers"]["crew"]
            assert Path(server["args"][2]).resolve() == (profile / "crew.py").resolve()
            assert server["args"][-3:] == ["--key-file", str(path), "mcp"]
            assert path.is_file() and "crew_ai_" not in copied[0]

            def check_alerts():
                return subprocess.run(
                    [server["command"], *server["args"][:-1], "alerts"],
                    check=False,
                    env=clean_env(CREW_TEST_ORIGIN=board.origin),
                    cwd=tmp_path,
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )

            run = check_alerts()
            assert run.returncode == 0 and json.loads(run.stdout)["ids"] == [tid]
            device = next(k for k in person.get("account").json()["keys"] if k["pair_ref"] == ref)
            assert device["actor"] == "riley-ai" and device["last_used"] > 0
            person.post("account/revoke", json={"kind": "key", "id": device["id"]}).raise_for_status()
            denied = check_alerts()
            assert denied.returncode != 0 and b"401" in denied.stderr and not denied.stdout
            print(
                "PASS: downloaded wizard -> Riley approves -> queued item received -> confirmed device revoked"
            )
        finally:
            wizard.close()
