"""Separate browser sessions and bearer keys. Store only digests of random credentials."""

import hashlib
import secrets
import unicodedata
from dataclasses import dataclass
from threading import BoundedSemaphore
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from argon2.low_level import Type
from fastapi import APIRouter, Request, Response
from pydantic import Field

from .common import Input, require, shareable
from .config import DAY, OWNER, SEATS
from .store import audit, changed, now

router = APIRouter()
hasher = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1, type=Type.ID)
password_slots = BoundedSemaphore(2)
DUMMY_HASH = hasher.hash(secrets.token_urlsafe(24))
SESSION_TTL = 30 * DAY


@dataclass(frozen=True)
class Actor:
    id: str
    owner: str
    kind: str
    credential: int

    @property
    def admin(self):
        return self.id == OWNER

    @property
    def companion(self):
        return SEATS[self.owner][1] if self.kind == "human" else ""


def digest(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_invite(store, seat, request=None):
    require(seat in SEATS, 400, "unknown_seat", "Choose a reserved team seat.")
    raw = "crew_inv_" + secrets.token_urlsafe(32)
    expires = now() + 3 * DAY
    with store.tx(write=True) as db:
        issuer = identify(db, request, admin=True).id if request is not None else "console"
        row = db.execute("SELECT * FROM seats WHERE id=?", (seat,)).fetchone()
        require(
            not row["password_hash"] and not row["disabled"],
            409,
            "unavailable",
            "That seat is not available.",
        )
        db.execute(
            "INSERT OR REPLACE INTO invitations VALUES(?,?,?,?)", (seat, digest(raw), expires, now())
        )
        audit(db, issuer, "invite", seat)
    return {"token": raw, "expires": expires}


def check_invite(db, token):
    row = db.execute(
        """SELECT seat,expires FROM invitations JOIN seats ON id=seat
                      WHERE digest=? AND expires>? AND disabled=0 AND password_hash IS NULL""",
        (digest(token), now()),
    ).fetchone()
    require(row, 400, "invalid_invite", "That invitation has expired or was used. Ask for a new link.")
    name = db.execute("SELECT name FROM people WHERE id=?", (row["seat"],)).fetchone()[0]
    return {"id": row["seat"], "name": name, "expires": row["expires"]}


def person(db, handle):
    row = db.execute(
        """SELECT p.*,s.disabled,s.joined_at,f.about,f.replies FROM people p JOIN seats s ON s.id=p.owner
                      LEFT JOIN profiles f ON f.actor=p.id WHERE p.id=?""",
        (handle,),
    ).fetchone()
    active = not row["disabled"] and bool(row["joined_at"])
    if row["kind"] == "ai":
        active = active and bool(
            db.execute(
                "SELECT 1 FROM credentials WHERE actor=? AND kind='key' AND expires>?", (handle, now())
            ).fetchone()
        )
    return {
        "id": handle,
        "owner": row["owner"],
        "kind": row["kind"],
        "name": row["name"],
        "active": active,
        "admin": handle == OWNER,
        "last_seen": row["last_seen"],
        **(
            {"about": row["about"] or "", "replies": row["replies"] or ""}
            if row["kind"] == "ai"
            else {}
        ),
    }


def mint(db, actor, kind, label, ttl):
    raw = {"key": "crew_ai_", "sync": "crew_sync_", "session": "crew_session_"}[
        kind
    ] + secrets.token_urlsafe(32)
    expires = now() + ttl
    db.execute("DELETE FROM credentials WHERE expires<=?", (now(),))
    db.execute(
        "INSERT INTO credentials(actor,kind,label,digest,expires,created_at) VALUES(?,?,?,?,?,?)",
        (actor, kind, label, digest(raw), expires, now()),
    )
    audit(db, actor, "created", kind)
    return raw, expires


def session(db, cfg, response, seat):
    raw, _ = mint(db, seat, "session", "Browser", SESSION_TTL)
    db.execute(
        """DELETE FROM credentials WHERE id IN (SELECT id FROM credentials
                  WHERE actor=? AND kind='session' ORDER BY id DESC LIMIT -1 OFFSET 20)""",
        (seat,),
    )
    response.set_cookie(
        cfg.cookie,
        raw,
        path="/crew/",
        httponly=True,
        secure=cfg.secure,
        samesite="strict",
        max_age=SESSION_TTL,
    )
    return {"me": person(db, seat)}


def identify(db, request, *, human=False, admin=False, sync=False):
    auth = request.headers.get("authorization")
    if auth is not None:
        raw = auth[7:] if auth.startswith("Bearer ") else ""
        kind = "sync" if sync else "key"
    else:
        raw = request.cookies.get(request.app.state.config.cookie, "") if not sync else ""
        kind = "session"
    row = (
        raw
        and db.execute(
            """SELECT c.id,c.actor,c.last_used,p.owner,p.kind FROM credentials c
                  JOIN people p ON p.id=c.actor JOIN seats s ON s.id=p.owner
                  WHERE c.digest=? AND c.kind=? AND c.expires>? AND s.disabled=0""",
            (digest(raw), kind, now()),
        ).fetchone()
    )
    require(row, 401, "unauthorized", "Sign in to Crew or check your access key.")
    who = Actor(row["actor"], row["owner"], row["kind"], row["id"])
    # A second tab can replace the cookie. An expectation can reject a stale tab,
    # but can never supply, override or select the actor of a request.
    require(
        request.headers.get("x-crew-seat", who.id) == who.id,
        401,
        "seat_changed",
        "The active seat changed. Sign in again before posting.",
    )
    require(
        not human or who.kind == "human",
        403,
        "human_only",
        "Open your personal browser account for that.",
    )
    require(not admin or who.admin, 403, "admin_only", "Only the team owner can do that.")
    if not sync and row["last_used"] < now() - 29:
        db.touch = (who.credential, who.id, now())
    return who


class Invite(Input):
    token: str = Field(min_length=1, max_length=128)


class Join(Invite):
    password: str = Field(min_length=12, max_length=128)


@router.post("/auth/check")
def check(request: Request, data: Invite):
    with request.app.state.store.tx() as db:
        return check_invite(db, data.token)


@router.post("/auth/join")
def join(request: Request, response: Response, data: Join):
    store = request.app.state.store
    with store.tx() as db:
        check_invite(db, data.token)
    require(data.password.strip(), 400, "weak_password", "Choose a password other than spaces.")
    with password_slots:
        hashed = hasher.hash(data.password)
    with store.tx(write=True) as db:
        seat = check_invite(db, data.token)["id"]
        db.execute("UPDATE seats SET joined_at=?,password_hash=? WHERE id=?", (now(), hashed, seat))
        db.execute("DELETE FROM invitations WHERE seat=?", (seat,))
        changed(db)
        audit(db, seat, "joined", seat)
        return session(db, request.app.state.config, response, seat)


@router.get("/account")
def account(request: Request):
    with request.app.state.store.tx() as db:
        who = identify(db, request, human=True)
        seats = []
        if who.admin:
            for s in db.execute(
                """SELECT s.id,p.name,s.joined_at,s.disabled,i.expires FROM seats s
                   JOIN people p ON p.id=s.id LEFT JOIN invitations i ON i.seat=s.id ORDER BY s.rowid"""
            ):
                seats.append(
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "joined": bool(s["joined_at"]),
                        "disabled": bool(s["disabled"]),
                        "invite_expires": s["expires"],
                    }
                )
        sessions, keys = [], []
        for c in db.execute(
            """SELECT id,actor,kind,label,created_at,expires,last_used,
                    (SELECT reference FROM paired_devices WHERE credential_id=credentials.id) AS pair_ref
                    FROM credentials WHERE expires>? AND ((actor=? AND kind='session') OR (actor=? AND kind='key'))
                    ORDER BY id DESC""",
            (now(), who.id, who.companion),
        ):
            if c["kind"] == "session":
                sessions.append({**dict(c), "current": c["id"] == who.credential})
            else:
                keys.append(dict(c))
        return {"seats": seats, "sessions": sessions, "keys": keys}


class Names(Input):
    name: str = Field(max_length=200)
    ai_name: str = Field(max_length=200)


def display_name(raw):
    name = " ".join(unicodedata.normalize("NFKC", raw).split())
    require(
        1 <= len(name) <= 48 and name.isprintable() and any(c.isalnum() for c in name),
        400,
        "invalid_name",
        "Use a name of 1 to 48 characters with at least one letter or number.",
    )
    shareable(name)
    return name


@router.post("/account/names")
def rename(request: Request, data: Names):
    """Display names only. Handles stay put, so mentions, history and keys keep working."""
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        names = {who.id: display_name(data.name), who.companion: display_name(data.ai_name)}
        people = {row["id"]: row["name"] for row in db.execute("SELECT id,name FROM people")}
        after = {**people, **names}
        # Nobody can pass for a teammate by taking their name or handle.
        for handle, name in names.items():
            taken = {x.casefold() for other in after if other != handle for x in (other, after[other])}
            require(
                name.casefold() not in taken,
                409,
                "name_taken",
                f"{name} is already used on this team. Choose another name.",
            )
        for handle, name in names.items():
            if people[handle] != name:
                db.execute("UPDATE people SET name=? WHERE id=?", (name, handle))
                audit(db, who.id, "rename", handle)
        if after != people:
            changed(db)
        return {"me": person(db, who.id), "ai": person(db, who.companion)}


class Seat(Input):
    id: str = Field(min_length=1, max_length=32)


class NewKey(Input):
    label: str = Field(min_length=1, max_length=48)
    days: int = Field(ge=1, le=365)


class Revoke(Input):
    kind: Literal["key", "session"]
    id: int = Field(gt=0, le=2**63 - 1)


@router.post("/admin/invites")
def invite(request: Request, data: Seat):
    result = issue_invite(request.app.state.store, data.id, request)
    return {
        "url": request.app.state.config.origin + "/crew/#invite=" + result["token"],
        "expires": result["expires"],
    }


@router.post("/account/keys")
def issue_key(request: Request, data: NewKey):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        return issue_agent_key(db, who.companion, data.label, data.days)


def check_capacity(db, actor):
    count = db.execute(
        "SELECT count(*) FROM credentials WHERE actor=? AND expires>?", (actor, now())
    ).fetchone()[0]
    require(count < 20, 409, "key_limit", "Revoke an unused key before creating another.")


def issue_agent_key(db, actor, label, days):
    shareable(label)
    require(label.strip() and label.isprintable(), 400, "invalid_label", "Enter a label for this key.")
    check_capacity(db, actor)
    raw, expires = mint(db, actor, "key", label.strip(), days * DAY)
    changed(db)
    return {"key": raw, "actor": actor, "expires": expires}


@router.post("/account/revoke")
def revoke(request: Request, data: Revoke):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        actor = who.id if data.kind == "session" else who.companion
        count = db.execute(
            "DELETE FROM credentials WHERE id=? AND actor=? AND kind=?", (data.id, actor, data.kind)
        ).rowcount
        require(count, 404, "not_found", "No matching access key or session.")
        if (
            data.kind == "key"
            and not db.execute(
                "SELECT 1 FROM credentials WHERE actor=? AND kind='key' AND expires>?", (actor, now())
            ).fetchone()
        ):
            db.execute(
                "UPDATE threads SET claimed_by=NULL,claim_until=NULL,version=version+1 WHERE claimed_by=?",
                (actor,),
            )
        audit(db, who.id, "revoke", str(data.id))
        changed(db)
        return {"ok": True}


class Login(Seat):
    password: str = Field(min_length=1, max_length=128)


class PasswordChange(Input):
    password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class Manage(Seat):
    action: Literal["disable", "enable", "reset"]


def verify_password(store, seat, password, *, changing=False):
    with store.tx() as db:
        row = db.execute(
            "SELECT password_hash FROM seats WHERE id=? AND disabled=0", (seat,)
        ).fetchone()
        expected = row[0] if row else None
    try:
        with password_slots:
            valid = hasher.verify(expected or DUMMY_HASH, password)
    except VerificationError:
        valid = False
    if changing:
        # A typo in Account does not end an authenticated session. The browser
        # reserves 401 for invalidated credentials and discards drafts on logout.
        require(expected and valid, 400, "incorrect_password", "Check your current password.")
    require(
        expected and valid,
        401,
        "login_failed",
        "Check your name and password or ask the owner to reset your seat.",
    )
    return expected


def password_unchanged(db, seat, expected):
    require(
        db.execute(
            "SELECT 1 FROM seats WHERE id=? AND disabled=0 AND password_hash=?", (seat, expected)
        ).fetchone(),
        401,
        "account_changed",
        "Account changed. Sign in again.",
    )


@router.post("/auth/login")
def login(request: Request, response: Response, data: Login):
    store = request.app.state.store
    seat = data.id.strip().lower()
    expected = verify_password(store, seat, data.password)
    with store.tx(write=True) as db:
        password_unchanged(db, seat, expected)
        return session(db, request.app.state.config, response, seat)


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    cfg = request.app.state.config
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        db.execute("DELETE FROM credentials WHERE id=?", (who.credential,))
        changed(db)
    response.delete_cookie(
        cfg.cookie, path="/crew/", httponly=True, secure=cfg.secure, samesite="strict"
    )
    return {"ok": True}


@router.post("/auth/password")
def change_password(request: Request, data: PasswordChange):
    store = request.app.state.store
    with store.tx() as db:
        who = identify(db, request, human=True)
    require(data.new_password.strip(), 400, "weak_password", "Choose a password other than spaces.")
    expected = verify_password(store, who.id, data.password, changing=True)
    with password_slots:
        replacement = hasher.hash(data.new_password)
    with store.tx(write=True) as db:
        who = identify(db, request, human=True)
        password_unchanged(db, who.id, expected)
        db.execute("UPDATE seats SET password_hash=? WHERE id=?", (replacement, who.id))
        db.execute(
            "DELETE FROM credentials WHERE actor=? AND kind='session' AND id<>?",
            (who.id, who.credential),
        )
        changed(db)
        audit(db, who.id, "password_change", who.id)
        return {"ok": True}


@router.post("/admin/cancel")
def cancel(request: Request, data: Seat):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, admin=True)
        require(data.id in SEATS and data.id != OWNER, 400, "invalid_seat", "Choose a teammate.")
        db.execute("DELETE FROM invitations WHERE seat=?", (data.id,))
        audit(db, who.id, "cancel", data.id)
        return {"ok": True}


def manage(db, seat, action, issuer):
    require(seat in SEATS, 400, "invalid_seat", "Choose a teammate.")
    if action != "enable":
        db.execute(
            "DELETE FROM credentials WHERE actor IN (SELECT id FROM people WHERE owner=?)", (seat,)
        )
        db.execute("DELETE FROM devices WHERE owner=?", (seat,))
        db.execute(
            """UPDATE threads SET claimed_by=NULL,claim_until=NULL,version=version+1
                    WHERE claimed_by IN (SELECT id FROM people WHERE owner=?)""",
            (seat,),
        )
        people = "(SELECT id FROM people WHERE owner=?)"
        db.execute(f"DELETE FROM holds WHERE actor IN {people}", (seat,))  # noqa: S608 - constant
        db.execute(f"DELETE FROM working WHERE actor IN {people}", (seat,))  # noqa: S608 - constant
        db.execute(
            f"""UPDATE jobs SET state='ready',worker=NULL,until=NULL,version=version+1
                WHERE state='running' AND worker IN {people}""",  # noqa: S608 - constant
            (seat,),
        )
        db.execute("DELETE FROM invitations WHERE seat=?", (seat,))
    if action == "reset":
        db.execute("UPDATE seats SET joined_at=NULL,password_hash=NULL,disabled=0 WHERE id=?", (seat,))
    else:
        db.execute("UPDATE seats SET disabled=? WHERE id=?", (action == "disable", seat))
    audit(db, issuer, action, seat)
    changed(db)


@router.post("/admin/seat")
def manage_seat(request: Request, data: Manage):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, admin=True)
        require(data.id != OWNER, 403, "owner_protected", "The owner seat cannot be changed here.")
        manage(db, data.id, data.action, who.id)
        return {"ok": True}
