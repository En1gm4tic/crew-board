"""Short-code pairing. The browser authorizes a device; only that device can collect the key."""

import secrets
import sqlite3

from fastapi import APIRouter, Request, Response
from pydantic import Field

from .common import Input, require, shareable
from .config import SEATS
from .identity import check_capacity, digest, identify, issue_agent_key
from .store import audit, now

router = APIRouter()
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
INVALID = "That request expired or was already answered. Start pairing again on your own device."


class Device(Input):
    label: str = Field(min_length=1, max_length=48)


class Ticket(Input):
    device_code: str = Field(min_length=32, max_length=128)


class Code(Input):
    code: str = Field(min_length=8, max_length=16)


class Approval(Code):
    approve: bool


@router.post("/device/start")
def start(request: Request, data: Device):
    label = data.label.strip()
    shareable(label)
    require(label and data.label.isprintable(), 400, "invalid_label", "Enter a device name.")
    with request.app.state.store.tx(write=True) as db:
        db.execute("DELETE FROM devices WHERE expires<=?", (now(),))
        require(
            db.execute("SELECT count(*) FROM devices").fetchone()[0] < 500,
            503,
            "busy",
            "Try again shortly.",
        )
        for _ in range(3):
            code = "".join(secrets.choice(ALPHABET) for _ in range(8))
            ticket = secrets.token_urlsafe(32)
            try:
                db.execute(
                    "INSERT INTO devices(device_digest,code_digest,label,expires) VALUES(?,?,?,?)",
                    (digest(ticket), digest(code), label, now() + 600),
                )
                break
            except sqlite3.IntegrityError:
                continue
        else:
            raise sqlite3.IntegrityError("Could not allocate a device code")
        return {
            "device_code": ticket,
            "user_code": code[:4] + "-" + code[4:],
            "expires_in": 600,
            "interval": 4,
            "verification_uri": request.app.state.config.origin + "/crew/#pair",
        }


def pending(db, raw):
    code = raw.strip().replace("-", "").replace(" ", "").upper()
    row = db.execute(
        "SELECT * FROM devices WHERE code_digest=? AND expires>? AND owner IS NULL",
        (digest(code), now()),
    ).fetchone()
    require(row, 400, "not_pending", INVALID)
    return row


@router.post("/account/pair/check")
def check(request: Request, data: Code):
    with request.app.state.store.tx() as db:
        who = identify(db, request, human=True)
        row = pending(db, data.code)
        return {"actor": who.companion, "label": row["label"], "expires": row["expires"]}


def reference(row):
    # A label can be shared by multiple devices. This opaque receipt identifies
    # the exact one the human approved, but is not accepted by any auth path.
    return digest("paired-device:" + row["device_digest"])[:32]


@router.post("/account/pair")
def confirm(request: Request, data: Approval):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        row = pending(db, data.code)
        if data.approve:
            check_capacity(db, who.companion)
            db.execute(
                "UPDATE devices SET owner=?,expires=min(expires,?) WHERE code_digest=?",
                (who.id, now() + 90, row["code_digest"]),
            )
        else:
            db.execute("DELETE FROM devices WHERE code_digest=?", (row["code_digest"],))
        audit(db, who.id, "pair_approved" if data.approve else "pair_declined", who.companion)
        return {"ok": True, "reference": reference(row) if data.approve else None}


@router.post("/device/token")
def collect(request: Request, data: Ticket, response: Response):
    with request.app.state.store.tx(write=True) as db:
        row = db.execute(
            "SELECT * FROM devices WHERE device_digest=? AND expires>?",
            (digest(data.device_code), now()),
        ).fetchone()
        require(row, 400, "expired_or_denied", INVALID)
        if not row["owner"]:
            response.status_code = 202
            return {"status": "pending"}
        db.execute("DELETE FROM devices WHERE device_digest=?", (row["device_digest"],))
        result = issue_agent_key(db, SEATS[row["owner"]][1], row["label"], 90)
        db.execute(
            """INSERT INTO paired_devices(credential_id,reference)
                       SELECT id, ? FROM credentials WHERE digest=? AND kind='key'""",
            (reference(row), digest(result["key"])),
        )
        return result
