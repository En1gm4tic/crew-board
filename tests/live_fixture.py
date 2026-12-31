"""Loopback-only, disposable full service shared by the integration scenarios."""

import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx

from board.config import API, Settings
from board.identity import issue_invite
from board.store import Store

ROOT = Path(__file__).resolve().parents[1]


def clean_env(**test_values):
    return {
        **{
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "USERPROFILE",
                "HOME",
                "SYSTEMROOT",
                "WINDIR",
                "PROGRAMFILES",
                "LOCALAPPDATA",
                "APPDATA",
                "TEMP",
                "TMP",
                "TMPDIR",
                "LANG",
                "LC_ALL",
                "CREW_CONFIG",
            }
        },
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "*",
        **test_values,
    }


@contextmanager
def live_board(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    data = tmp_path / "live"
    cfg = Settings(data, origin, port=port)
    store = Store(data)
    with ExitStack() as stack:

        def client(key=None):
            headers = {"Authorization": "Bearer " + key} if key else {"Origin": origin}
            return stack.enter_context(
                httpx.Client(base_url=origin + API + "/", headers=headers, timeout=10, trust_env=False)
            )

        def join(seat):
            person = client()
            res = person.post(
                "auth/join",
                json={
                    "token": issue_invite(store, seat)["token"],
                    "password": secrets.token_urlsafe(18),
                },
            )
            res.raise_for_status()
            return person

        def key(person):
            res = person.post("account/keys", json={"label": "Loopback integration", "days": 1})
            res.raise_for_status()
            return res.json()["key"]

        env = clean_env(
            CREW_DATA=str(data), CREW_BIND="127.0.0.1", CREW_PORT=str(port), CREW_ORIGIN=origin
        )
        with (tmp_path / "runtime.log").open("wb") as log:
            proc = subprocess.Popen(
                [sys.executable, "-B", "-m", "board"],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                probe = client()
                deadline = time.monotonic() + 70
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        if probe.get(origin + "/crew/healthz").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    threading.Event().wait(0.12)
                else:
                    raise RuntimeError("Disposable server failed to start")
                yield SimpleNamespace(
                    origin=origin, port=port, store=store, config=cfg, client=client, join=join, key=key
                )
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
    log = (tmp_path / "runtime.log").read_text(encoding="utf8", errors="replace")
    assert not any(
        x in log
        for x in (
            "crew_session_",
            "crew_inv_",
            "crew_ai_",
            "crew_sync_",
            "Traceback (most recent call last)",
        )
    )
