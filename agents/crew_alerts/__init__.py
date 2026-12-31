"""Optional Hermes hooks. No session wakeups or team-authored text in hints."""

import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from contextlib import closing, suppress
from pathlib import Path
from time import monotonic as clock
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
WORK_TOOLS = {"read_file", "search_files", "write_file", "patch", "terminal"}


def load_origin():
    """The kit puts a crew.json in this folder. Without it the plugin stays silent."""
    path = Path(os.getenv("CREW_CONFIG") or HERE / "crew.json")
    try:
        origin = json.loads(path.read_text("utf-8-sig"))["origin"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?|http://127\.0\.0\.1:[0-9]{1,5}", origin):
        return origin
    return ""


ORIGIN = load_origin()


def project(ctx):
    if ctx.session_surface() not in {"cli", "tui", "desktop", "acp"}:
        return None
    if ctx.in_delegated_child() or ctx.fork_origin() or ctx.turn_origin():
        return None
    root = Path(os.getenv("CREW_PROJECT_ROOT", ""))
    cwd = Path(ctx.session_cwd())
    if not root.is_absolute() or not cwd.is_absolute():
        return None
    root = root.resolve(strict=True)
    # A whole drive or home folder is not a project.
    if Path.home().resolve().is_relative_to(root):
        return None
    if cwd.resolve(strict=True).is_relative_to(root):
        return root
    return None


def key():
    filename = os.getenv("CREW_AGENT_KEY_FILE")
    if not filename and os.getenv("CREW_AGENT_KEY"):
        return os.environ["CREW_AGENT_KEY"]
    if filename:
        path = Path(filename)
    else:
        # Same location as crew.py: one folder per board.
        board = urlsplit(ORIGIN).netloc.replace(":", "_")
        if os.name == "nt":
            path = Path(os.getenv("LOCALAPPDATA", "")) / "Crew" / board / "agent.key"
        else:
            path = Path.home() / ".config" / "crew" / board / "agent.key"
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        return None
    if os.name == "posix" and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()):
        return None
    with path.open(encoding="utf-8-sig") as stream:
        return stream.read(2049).strip()


def check():
    if not ORIGIN:
        return None
    token = key()
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2000}={0,2}", token):
        return None
    url = urlsplit(ORIGIN)
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    with closing(transport(url.netloc, timeout=1.5)) as conn:
        conn.request(
            "GET",
            "/crew/api/inbox?limit=8&unread=true",
            headers={"Authorization": "Bearer " + token, "X-Crew-View": "alerts"},
        )
        response = conn.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(131072))
    count = data["unread"]
    if type(count) is not int or not 0 <= count < 2**63:
        return None
    # Only these numbers survive the request. New messages on the same thread count as a change.
    pairs = []
    for item in data["items"][:8]:
        if not isinstance(item, dict) or item.get("unread") is not True:
            continue
        tid, mid = item.get("id"), item.get("last_message_id")
        if type(tid) is int and 0 < tid < 2**63:
            pairs.append((tid, mid if type(mid) is int and 0 < mid < 2**63 else 0))
    return count, tuple(pairs)


def owner_refresh(root):
    """Explicit owner-only option. No PATH-resolved interpreter, checkout module or shell."""
    key_source = "CREW_SYNC_KEY_FILE" if "CREW_SYNC_KEY_FILE" in os.environ else "CREW_SYNC_KEY"
    if os.getenv("CREW_OWNER_REFRESH") not in {"github", "github-details"} or not os.getenv(key_source):
        return None
    if HERE.is_relative_to(root) or any((p / ".git").exists() for p in (HERE, *HERE.parents)):
        return None
    for name in ("run_sync.py", "sync/refresh.py", "sync/schema.py", "sync/__init__.py"):
        file = HERE / name
        if not file.is_file() or file.resolve() != file:
            return None
    # Atomic across simultaneous desktop and CLI processes using this private install.
    with closing(sqlite3.connect(HERE / "refresh.sqlite", timeout=0.1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS throttle (last INTEGER)")
        previous = db.execute("SELECT last FROM throttle").fetchone()
        now = time.time()
        if previous and now - previous[0] < 900:
            return None
        db.execute("DELETE FROM throttle")
        db.execute("INSERT INTO throttle VALUES (?)", (now,))
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "SystemRoot",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "TEMP",
            "TMP",
            "WINDIR",
            "ProgramFiles",
            key_source,
        )
        if k in os.environ
    }
    options = ["--github", "--publish"]
    if os.getenv("CREW_OWNER_REFRESH") == "github-details":
        options.append("--details")
    process = subprocess.Popen(  # noqa: S603 - isolated host interpreter, fixed private script and args
        [sys.executable, "-I", "-S", "-B", str(HERE / "run_sync.py"), *options],
        cwd=HERE,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    threading.Thread(target=process.wait, daemon=True).start()
    return process


def register(ctx):
    state = OrderedDict()
    lock = threading.Lock()

    def hint(session_id, on_turn=False):
        try:
            root = project(ctx)
            if not session_id or not root:
                return None
            identity = (root, session_id)
            with lock:
                now = clock()
                last, seen = state.get(identity, (float("-inf"), None))
                if now - last < 60:
                    return None
                state[identity] = (now, seen)
                state.move_to_end(identity)
                if len(state) > 128:
                    state.popitem(last=False)
            if on_turn:
                with suppress(OSError, sqlite3.Error, ValueError, RuntimeError):
                    owner_refresh(root)
            current = check()
            if not current or current == seen:
                return None
            with lock:
                state[identity] = (now, current)
            count, pairs = current
            if count:
                return {"unread": count, "ids": [tid for tid, _ in pairs]}
        except (
            OSError,
            ValueError,
            RuntimeError,
            AttributeError,
            TypeError,
            KeyError,
            http.client.HTTPException,
        ):
            return None  # No logging of tokens or arbitrary network errors into a session.

    def before(session_id="", parent_session_id="", **_):
        if parent_session_id:
            return None
        alert = hint(session_id, on_turn=True)
        if alert:
            ids = ", ".join(map(str, alert["ids"]))
            suffix = "; thread IDs: " + ids if ids else ""
            return {"context": f"Crew: {alert['unread']} unread{suffix}."}

    def active(session_id="", tool_name="", result=None, status="", **_):
        if (
            status != "ok"
            or tool_name not in WORK_TOOLS
            or not isinstance(result, str)
            or len(result) > 131072
        ):
            return None
        try:
            data = json.loads(result)
            if not isinstance(data, dict) or "crew_alert" in data or data.get("error"):
                return None
            alert = hint(session_id)
            if alert:
                data["crew_alert"] = alert
                return json.dumps(data, allow_nan=False)
        except (ValueError, RecursionError):
            return None

    ctx.register_hook("pre_llm_call", before)
    ctx.register_hook("transform_tool_result", active)
