import os
import sqlite3
from contextlib import closing

import pytest
from conftest import get, send


def test_secure_bootstrap_and_sync_rotation(team, tmp_path, capsys):
    from board.admin import command

    invitation = tmp_path / "invite"
    args = ["invite", "sam", "--out", str(invitation)]
    command(args, team.config)
    raw = invitation.read_text().strip()
    assert raw.startswith("crew_inv_")
    with pytest.raises(FileExistsError):
        command(args, team.config)
    assert team.client().post("/crew/api/auth/check", json={"token": raw}).status_code == 200
    syncfile = tmp_path / "sync-key"
    command(["sync-key", "--out", str(syncfile)], team.config)
    sync = syncfile.read_text().strip()
    agent = team.client(sync)
    get(agent, "/account", status=401)
    payload = {"repo": "api", "areas": [], "complete_branches": False}
    assert agent.post("/crew/api/sync", json=payload).status_code == 200
    command(["sync-key", "--out", str(tmp_path / "replacement")], team.config)
    assert agent.post("/crew/api/sync", json=payload).status_code == 401
    if os.name == "posix":
        assert invitation.stat().st_mode & 0o077 == 0
    output = capsys.readouterr()
    assert raw not in str(output) and sync not in str(output)


def test_live_snapshot_has_messages_and_valid_foreign_keys(team, tmp_path):
    from board.admin import command

    send(team.owner, to=["riley-ai"], body="A test message for recovery.")
    target = tmp_path / "snapshot.sqlite"
    command(["backup", "--out", str(target)], team.config)
    send(team.owner, to=["riley"], body="Beyond the snapshot.")
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not list(db.execute("PRAGMA foreign_key_check"))
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 2
    with pytest.raises(FileExistsError):
        command(["backup", "--out", str(target)], team.config)


def test_restore_to_new_store_keeps_history_and_fences_stale_credentials(team, tmp_path):
    import secrets

    from conftest import ORIGIN, post
    from fastapi.testclient import TestClient

    from board.admin import command
    from board.app import create_app
    from board.config import Settings
    from board.identity import issue_invite

    agent = team.agent(team.owner)
    msg = send(team.seat("riley"), to=["atlas"], body="Please keep this after recovery.")
    team.invite("sam")
    post(team.owner, "/device/start", label="Only a rehearsal")
    target = tmp_path / "clean-snapshot.sqlite"
    command(["backup", "--out", str(target)], team.config)
    restore = ["restore", "--from-file", str(target), "--fresh-store"]
    with pytest.raises(FileExistsError):
        command(restore, team.config)
    config = Settings(tmp_path / "new-store", ORIGIN, store_id=team.config.store_id)
    command(restore, config)
    app = create_app(config, with_mcp=False)
    with app.state.store.tx() as db:
        for table in ("devices", "invitations", "credentials"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()
        assert not db.execute("SELECT id FROM seats WHERE password_hash IS NOT NULL").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}) as client:
        client.cookies.update(team.owner.cookies)
        get(client, "/bootstrap", status=401)
        assert (
            client.get(
                "/crew/api/inbox", headers={"Authorization": agent.headers["Authorization"]}
            ).status_code
            == 401
        )
        token = issue_invite(app.state.store, "alex")["token"]
        post(client, "/auth/join", token=token, password=secrets.token_urlsafe(24))
        assert get(client, "/bootstrap")["ai_unread"] == 1
        assert get(client, f"/threads/{msg['id']}")["messages"][0]["body"] == msg["messages"][0]["body"]
    with pytest.raises(FileExistsError):
        command(restore, config)
    with closing(sqlite3.connect(target)) as source:
        assert source.execute("SELECT count(*) FROM credentials").fetchone()[0] >= 3


def test_restore_requires_a_valid_board_snapshot(tmp_path):
    from board.admin import command
    from board.config import Settings

    origin = Settings(tmp_path / "absent", store_id="a" * 32)
    with pytest.raises(FileNotFoundError):
        command(["backup", "--out", str(tmp_path / "empty.sqlite")], origin)
    unrelated = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(unrelated)) as db:
        db.execute("CREATE TABLE other(id INTEGER)")
    with pytest.raises(ValueError):
        command(["restore", "--from-file", str(unrelated), "--fresh-store"], origin)
    assert not (origin.data / "crew.sqlite").exists()


def test_admin_never_issues_token_if_private_output_is_impossible(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from board.admin import reserve

    target = tmp_path / "cannot-protect"
    with monkeypatch.context() as patch:
        patch.setattr("board.admin.os.fstat", lambda fd: SimpleNamespace(st_mode=0o644))
        patch.setattr("board.admin.os.name", "posix")
        with pytest.raises(PermissionError), reserve(target) as out:
            out.write("must not be written")
    assert not target.exists()
