"""Short, isolated SQLite transactions. Writers serialize *before* validating state."""

import asyncio
import os
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from .config import REPOS, SEATS


def now():
    return int(time.time())


def changed(db):
    db.execute("UPDATE board_meta SET revision=revision+1 WHERE id=1")


def revision(db):
    record = db.execute("SELECT revision FROM board_meta WHERE id=1").fetchone()
    if not record:
        raise sqlite3.DatabaseError("Missing board revision.")
    return record[0]


def audit(db, actor, event, target):
    db.execute(
        "INSERT INTO audit(ts,actor,event,target) VALUES(?,?,?,?)", (now(), actor, event, target)
    )


class Connection(sqlite3.Connection):
    touch: tuple[int, str, int] | None = None


class Signals:
    """One uvicorn process. Register before reading so a commit cannot fall into the gap."""

    def __init__(self):
        self.lock = threading.Lock()
        self.waiting = set()

    @contextmanager
    def watch(self):
        future = asyncio.get_running_loop().create_future()
        with self.lock:
            if len(self.waiting) >= 256:
                from .common import Problem

                raise Problem(503, "busy", "Too many open watches. Try again in a moment.")
            self.waiting.add(future)
        try:
            yield future
        finally:
            with self.lock:
                self.waiting.discard(future)

    def notify(self):
        def wake(future):
            if not future.done():
                future.set_result(None)

        with self.lock:
            listeners, self.waiting = self.waiting, set()
        for future in listeners:
            with suppress(RuntimeError):
                future.get_loop().call_soon_threadsafe(wake, future)


SCHEMA = 2
REQUIRED = {
    "store_identity",
    "board_meta",
    "seats",
    "people",
    "invitations",
    "credentials",
    "audit",
    "devices",
    "paired_devices",
    "repositories",
    "areas",
    "threads",
    "thread_areas",
    "messages",
    "subscriptions",
    "inbox",
}
REQUIRED_WORK = {
    "jobs",
    "asks",
    "working",
    "holds",
    "pr_status",
    "results",
    "profiles",
    "outbox",
}


def schema_version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def check_identity(db, expected, *, older=False):
    if schema_version(db) not in ((1, SCHEMA) if older else (SCHEMA,)):
        raise sqlite3.DatabaseError("Unsupported or empty Crew database. Check the data mount.")
    record = db.execute("SELECT value FROM store_identity WHERE id=1").fetchone()
    if not record or (expected and record[0] != expected):
        raise sqlite3.DatabaseError("Wrong Crew store. Check the volume and CREW_STORE_ID.")
    return record[0]


def check_layout(db):
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    required = REQUIRED if schema_version(db) == 1 else REQUIRED | REQUIRED_WORK
    if not required.issubset(names) or not db.execute("SELECT 1 FROM board_meta WHERE id=1").fetchone():
        raise sqlite3.DatabaseError("Incomplete Crew database. Restore a verified snapshot.")
    # New members are added on startup. One with history can be disabled, never dropped.
    seats = {r[0] for r in db.execute("SELECT id FROM seats")}
    if not seats or seats - set(SEATS):
        raise sqlite3.DatabaseError(
            "This board has members missing from crew.json. Restore them and disable the seat instead."
        )


def sql(name):
    return Path(__file__).with_name(name).read_text("utf8")


def upgrade(path, expected):
    """Add the version 2 tables to an intact version 1 store. Existing rows are not touched."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=30)) as db:
        db.isolation_level = None
        if schema_version(db) != 1:
            return
        check_identity(db, expected, older=True)
        check_layout(db)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.executescript("BEGIN IMMEDIATE;\n" + sql("schema_work.sql") + "COMMIT;")
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise


def reconcile(db):
    """Add what is new in crew.json. Ids are permanent, and people choose their own names later."""
    before = db.total_changes
    for seat, (name, ai, ai_name) in SEATS.items():
        db.execute("INSERT OR IGNORE INTO seats(id) VALUES(?)", (seat,))
        for handle, label, kind in ((seat, name, "human"), (ai, ai_name, "ai")):
            row = db.execute("SELECT id FROM people WHERE owner=? AND kind=?", (seat, kind)).fetchone()
            taken = db.execute("SELECT owner FROM people WHERE id=?", (handle,)).fetchone()
            if (row and row[0] != handle) or (taken and not row):
                raise sqlite3.DatabaseError(
                    f"The id {handle} conflicts with an earlier one. Ids in crew.json are permanent."
                )
            if not row:
                db.execute(
                    "INSERT INTO people(id,owner,name,kind) VALUES(?,?,?,?)",
                    (handle, seat, label, kind),
                )
    if {r[0] for r in db.execute("SELECT id FROM repositories")} - set(REPOS):
        raise sqlite3.DatabaseError("This board has repositories missing from crew.json. Restore them.")
    for slug, (name, github) in REPOS.items():
        url = "https://github.com/" + github
        db.execute("INSERT OR IGNORE INTO repositories(id,name,url) VALUES(?,?,?)", (slug, name, url))
        db.execute(
            "INSERT OR IGNORE INTO areas(repo,kind,ref,title,url) VALUES(?,'repo','',?,?)",
            (slug, name, url),
        )
        values = (name, url, slug, name, url)
        db.execute("UPDATE repositories SET name=?,url=? WHERE id=? AND (name<>? OR url<>?)", values)
        db.execute(
            "UPDATE areas SET title=?,url=? WHERE repo=? AND kind='repo' AND (title<>? OR url<>?)",
            values,
        )
    if db.total_changes != before:
        changed(db)


def initialize(data: Path, identity: str):
    """Create offline only. Never truncate a volume, replace a file or adopt an orphaned WAL."""
    data.mkdir(mode=0o700, exist_ok=True, parents=True)
    if any(data.glob("crew.sqlite*")):
        raise FileExistsError("Initialize only a new, unused Crew data directory.")
    with tempfile.TemporaryDirectory(dir=data, prefix=".init-") as stage:
        new = Path(stage) / "new.sqlite"
        with closing(sqlite3.connect(new, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript("BEGIN IMMEDIATE;\n" + sql("schema.sql") + sql("schema_work.sql"))
            db.execute("INSERT INTO store_identity(id,value) VALUES(1,?)", (identity,))
            reconcile(db)
            db.commit()
            check_identity(db, identity)
            check_layout(db)
        new.chmod(0o600)
        os.link(new, data / "crew.sqlite")


class Store:
    def __init__(self, data: Path, expected_id: str = ""):
        self.signals = Signals()
        self.path = data / "crew.sqlite"
        self.expected_id = expected_id
        if not self.path.is_file():
            if expected_id:
                raise FileNotFoundError("No board here. Check the Crew volume and CREW_DATA.")
            # Only loopback HTTP development can omit the pin.
            initialize(data, secrets.token_hex(16))
        upgrade(self.path, expected_id)
        self.uri = self.path.resolve().as_uri() + "?mode=rw"
        with closing(self.connect()) as db:
            self.expected_id = check_identity(db, expected_id)
            check_layout(db)
            if (
                db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                or db.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise sqlite3.DatabaseError("The board database failed its integrity check.")
            with db:
                db.execute("BEGIN IMMEDIATE")
                reconcile(db)
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise sqlite3.DatabaseError("Crew requires SQLite WAL support.")

    def connect(self):
        # Never let SQLite recreate an empty file, even if the mount changes
        # while the process is running. Check identity before every transaction.
        db = sqlite3.connect(self.uri, uri=True, isolation_level=None, timeout=4, factory=Connection)
        try:
            db.row_factory = sqlite3.Row
            db.create_function("fold", 1, str.casefold, deterministic=True)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA busy_timeout=4000")
            check_identity(db, self.expected_id)
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def tx(self, *, write=False):
        with closing(self.connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                before = revision(db) if write else None
                yield db
                notify = write and revision(db) != before
            if notify:
                self.signals.notify()
            if db.touch:
                # Presence is best-effort; it must never lose an otherwise successful write,
                # cause a new board revision, or hold open a long-poll snapshot.
                cid, actor, ts = db.touch
                with suppress(sqlite3.Error), db:
                    db.execute("PRAGMA busy_timeout=50")
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute(
                        "UPDATE credentials SET last_used=? WHERE id=? AND last_used<?",
                        (ts, cid, ts - 29),
                    ).rowcount:
                        db.execute(
                            "UPDATE people SET last_seen=max(last_seen,?) WHERE id=?", (ts, actor)
                        )
