"""A wrong directory must cause an outage, never an apparently successful reset."""

import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from board.admin import command
from board.app import create_app
from board.config import PUBLIC_ORIGIN, Settings


def pinned(data):
    return Settings(data, PUBLIC_ORIGIN, bind="0.0.0.0", store_id=secrets.token_hex(16))


def app(cfg):
    return create_app(cfg, with_mcp=False)


def test_https_requires_an_external_store_pin_even_on_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("CREW_DATA", str(tmp_path))
    monkeypatch.setenv("CREW_ORIGIN", PUBLIC_ORIGIN)
    monkeypatch.delenv("CREW_STORE_ID", raising=False)
    with pytest.raises(ValueError, match="CREW_STORE_ID"):
        Settings.from_env()
    for malformed in (" ", "z" * 32, "a" * 31, "a" * 33, "a" * 32 + "\n"):
        monkeypatch.setenv("CREW_STORE_ID", malformed)
        with pytest.raises(ValueError, match="CREW_STORE_ID"):
            Settings.from_env()
    valid = secrets.token_hex(16)
    monkeypatch.setenv("CREW_STORE_ID", valid)
    assert Settings.from_env().store_id == valid


def test_only_explicit_init_can_create_production_data(tmp_path, capsys):
    cfg = pinned(tmp_path / "new volume # !")
    path = cfg.data / "crew.sqlite"
    out = tmp_path / "output"
    for op in (["invite", "alex"], ["sync-key"], ["backup"]):
        with pytest.raises(FileNotFoundError):
            command([*op, "--out", str(out)], cfg)
        assert not path.exists() and not out.exists()
    with pytest.raises(FileNotFoundError):
        app(cfg)
    with pytest.raises(SystemExit):
        command(["init"], cfg)
    assert "--fresh-store" in capsys.readouterr().err
    assert not path.exists()
    command(["init", "--fresh-store"], cfg)
    assert path.is_file()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        command(["init", "--fresh-store"], cfg)
    with TestClient(app(cfg), base_url=cfg.origin) as client:
        health = client.get("/crew/healthz")
        assert health.json() == {"ok": True} and cfg.store_id not in health.text
    with pytest.raises(sqlite3.DatabaseError):
        app(replace(cfg, store_id=secrets.token_hex(16)))
    with pytest.raises(sqlite3.DatabaseError):
        command(["invite", "alex", "--out", str(out)], replace(cfg, store_id=secrets.token_hex(16)))
    assert not out.exists()


def test_health_and_api_refuse_a_removed_or_swapped_store_without_reinitializing(tmp_path):
    first = pinned(tmp_path / "board")
    second = pinned(tmp_path / "different")
    for cfg in (first, second):
        command(["init", "--fresh-store"], cfg)
    path = first.data / "crew.sqlite"
    with TestClient(app(first), base_url=first.origin) as client:
        path.rename(first.data / "safe-copy")
        assert client.get("/crew/healthz").status_code == 503
        assert not path.exists()
        (second.data / "crew.sqlite").rename(path)
        assert client.get("/crew/healthz").status_code == 503
        assert client.get("/crew/api/bootstrap").status_code == 503
        assert client.get("/crew/healthz").json()["error"] == "storage_unavailable"
    with pytest.raises(sqlite3.DatabaseError):
        app(first)


def test_refuse_bootstrap_on_orphaned_wal_or_unrecognized_data(tmp_path):
    cfg = pinned(tmp_path)
    sidecar = tmp_path / "crew.sqlite-wal"
    sidecar.write_bytes(b"not an empty mount")
    with pytest.raises(FileExistsError):
        command(["init", "--fresh-store"], cfg)
    assert not (tmp_path / "crew.sqlite").exists()
    sidecar.unlink()
    path = tmp_path / "crew.sqlite"
    path.touch()
    with pytest.raises(sqlite3.DatabaseError):
        app(cfg)
    assert path.stat().st_size == 0
    path.unlink()
    command(["init", "--fresh-store"], cfg)
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE messages")
    with pytest.raises(sqlite3.DatabaseError):
        app(cfg)
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone()


def test_recovery_requires_identity_of_the_selected_backup(tmp_path):
    original = pinned(tmp_path / "original")
    command(["init", "--fresh-store"], original)
    dest = tmp_path / "saved.sqlite"
    command(["backup", "--out", str(dest)], original)
    restore = ["restore", "--from-file", str(dest), "--fresh-store"]
    recovered = pinned(tmp_path / "restored")
    with pytest.raises(sqlite3.DatabaseError):
        command(restore, recovered)
    assert not (recovered.data / "crew.sqlite").exists()
    correct = replace(recovered, store_id=original.store_id)
    command(restore, correct)
    with TestClient(app(correct), base_url=correct.origin) as client:
        assert client.get("/crew/healthz").status_code == 200
