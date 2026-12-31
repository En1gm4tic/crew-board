"""Host-only provisioning and consistent backups. Nothing here is exposed as an HTTP tool."""

import os
import sqlite3
import sys
import tempfile
from argparse import ArgumentParser
from contextlib import closing, contextmanager
from pathlib import Path

from .common import Problem
from .config import DAY, OWNER, SEATS, Settings
from .identity import issue_invite, manage, mint
from .store import (
    SCHEMA,
    Store,
    audit,
    changed,
    check_identity,
    check_layout,
    initialize,
    schema_version,
)


@contextmanager
def reserve(path):
    """Refuse overwrite before changing credentials. A failed snapshot is not a backup."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf8") as output:
            if os.name == "posix" and os.fstat(handle).st_mode & 0o077:
                raise PermissionError("Choose a private filesystem supporting mode 0600.")
            yield output
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def snapshot(store, path):
    with reserve(path), closing(store.connect()) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target, pages=256)
        target.execute("PRAGMA journal_mode=DELETE")
        if (
            target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or target.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise RuntimeError("Backup failed its integrity check")


def restore(config, source):
    """Restore a trusted single-file snapshot into a *fresh*, offline volume.

    Never revive canceled invites, disabled devices, stale passwords or sessions
    from the past. An administrator must reissue invitations after recovery.
    """
    src = source.resolve(strict=True)
    dest = config.data / "crew.sqlite"
    if any(config.data.glob("crew.sqlite*")):
        raise FileExistsError("Restore only into a new, unused Crew data directory.")
    config.data.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=config.data, prefix=".restore-") as stage:
        copy = Path(stage) / "snapshot.sqlite"
        with closing(sqlite3.connect(src.as_uri() + "?mode=ro&immutable=1", uri=True)) as old:
            old.execute("PRAGMA trusted_schema=OFF")
            if schema_version(old) not in (1, SCHEMA) or old.execute(
                "PRAGMA integrity_check"
            ).fetchall() != [("ok",)]:
                raise ValueError("Not a supported, intact Crew snapshot.")
            check_identity(old, config.store_id, older=True)
            check_layout(old)
            with closing(sqlite3.connect(copy)) as db:
                old.backup(db, pages=256)
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("PRAGMA secure_delete=ON")
                db.execute("PRAGMA foreign_keys=ON")
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Snapshot failed its board consistency check.")
                with db:
                    db.execute("DELETE FROM credentials")
                    db.execute("DELETE FROM devices")
                    db.execute("DELETE FROM invitations")
                    db.execute("UPDATE seats SET password_hash=NULL,joined_at=NULL")
                    db.execute("UPDATE people SET last_seen=0")
                    db.execute(
                        "UPDATE threads SET claimed_by=NULL,claim_until=NULL,version=version+1 WHERE claimed_by IS NOT NULL"
                    )
                    if schema_version(db) == SCHEMA:
                        db.execute("DELETE FROM holds")
                        db.execute("DELETE FROM working")
                        db.execute(
                            "UPDATE jobs SET state='ready',worker=NULL,until=NULL,version=version+1 WHERE state='running'"
                        )
                    audit(db, "console", "restored", "fresh-store")
                    changed(db)
                if (
                    db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or db.execute("PRAGMA foreign_key_check").fetchone()
                ):
                    raise ValueError("Restore did not pass verification.")
        copy.chmod(0o600)
        # link() publishes atomically without replacing a database that appeared mid-copy.
        os.link(copy, dest)


def command(argv, config):
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    for name in ("invite", "sync-key", "backup", "recover-owner", "revoke-sync", "audit"):
        cmd = commands.add_parser(name)
        if name == "invite":
            cmd.add_argument("seat", choices=list(SEATS))
        if name in ("invite", "recover-owner"):
            cmd.add_argument("--link", action="store_true", help="Write the full invitation link")
        if name == "recover-owner":
            cmd.add_argument("--invalidate-owner-credentials", action="store_true", required=True)
        if name not in {"audit", "revoke-sync"}:
            cmd.add_argument(
                "--out", type=Path, required=True, help="Create a new private file (no overwrite)"
            )
    cmd = commands.add_parser(
        "restore", help="Restore to a fresh, unused volume; invalidates all credentials"
    )
    cmd.add_argument("--from-file", type=Path, required=True)
    cmd.add_argument("--fresh-store", action="store_true", required=True)
    init = commands.add_parser("init", help="Initialize a brand-new, pinned store once")
    init.add_argument("--fresh-store", action="store_true", required=True)
    args = parser.parse_args(argv)
    if args.op == "init":
        if not config.store_id:
            raise ValueError("Set CREW_STORE_ID before initializing a production board.")
        initialize(config.data, config.store_id)
        return
    if args.op == "restore":
        restore(config, args.from_file)
        return
    if not (config.data / "crew.sqlite").is_file():
        raise FileNotFoundError("No board here. Check CREW_DATA before continuing.")
    store = Store(config.data, config.store_id)
    if args.op == "backup":
        snapshot(store, args.out)
        return
    if args.op == "audit":
        with store.tx() as db:
            for line in db.execute(
                "SELECT ts,actor,event,target FROM audit ORDER BY id DESC LIMIT 100"
            ):
                print(*line)
        return
    if args.op == "revoke-sync":
        with store.tx(write=True) as db:
            db.execute("DELETE FROM credentials WHERE kind='sync'")
            audit(db, "console", "revoke", "sync")
        return
    with reserve(args.out) as out:
        if args.op in ("invite", "recover-owner"):
            if args.op == "recover-owner":
                with store.tx(write=True) as db:
                    manage(db, OWNER, "reset", "console")
                args.seat = OWNER
            raw = issue_invite(store, args.seat)["token"]
            if args.link:
                raw = config.origin + "/crew/#invite=" + raw
        else:
            with store.tx(write=True) as db:
                db.execute("DELETE FROM credentials WHERE kind='sync'")
                raw, _ = mint(db, OWNER, "sync", "Repository metadata", 365 * DAY)
        out.write(raw + "\n")
        out.flush()
        os.fsync(out.fileno())


def main():
    os.umask(0o077)
    try:
        command(sys.argv[1:], Settings.from_env())
    except (OSError, ValueError, Problem, sqlite3.Error, RuntimeError) as exc:
        print("Crew admin:", str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
