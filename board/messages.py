"""A post, its routing, and all resulting notifications commit or roll back together."""

import json
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, field_validator

from .common import Input, require, shareable
from .identity import digest, identify
from .store import audit, changed, now
from .views import MAX_ID, after_write

router = APIRouter()
MENTION = re.compile(r"(?<![\w@./-])@([a-zA-Z0-9_-]{1,48})(?![\w-])")
Number = Annotated[int, Field(gt=0, le=MAX_ID)]


class Reply(Input):
    body: str = Field(min_length=1, max_length=16000)
    to: list[Annotated[str, Field(min_length=1, max_length=48)]] = Field(
        default_factory=list, max_length=12
    )
    nonce: str = Field(min_length=32, max_length=36)

    @field_validator("nonce")
    @classmethod
    def valid_nonce(cls, value):
        return str(UUID(value))

    @field_validator("body")
    @classmethod
    def valid_text(cls, value):
        if not value.strip() or any(ord(c) < 32 and c not in "\n\t\r" for c in value):
            raise ValueError("Enter a message")
        return value.replace("\r\n", "\n").strip("\r\n")


class Topic(Reply):
    title: str = Field(min_length=1, max_length=160)
    kind: Literal["question", "note", "decision"]
    area_ids: list[Number] = Field(default_factory=lambda: [1], min_length=1, max_length=8)

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("Enter a short title")
        return value.strip()


class Record(Topic):
    """Threads the board opens for a job or handoff. Not accepted by POST /threads."""

    kind: Literal["question", "job", "handoff"]


class Receipt(Input):
    through: Number


def recipients(db, data):
    people = {r["id"]: r["owner"] for r in db.execute("SELECT id,owner FROM people")}
    explicit = [handle.lower().removeprefix("@") for handle in data.to]
    require(
        all(handle in people for handle in explicit),
        400,
        "unknown_person",
        "Select a teammate from the list.",
    )
    # Pasted code and quoted email addresses must not ping a teammate.
    text = re.sub(r"```.*?(?:```|$)|`[^`\n]*`", " ", data.body, flags=re.DOTALL)
    mentions = [name.lower() for name in MENTION.findall(text) if name.lower() in people]
    return people, list(dict.fromkeys(explicit + mentions))


def deliver(db, who, tid, mid, targets, people):
    # Followers opt out explicitly; an @mention still gets through, but never re-subscribes them.
    db.executemany(
        "INSERT OR IGNORE INTO subscriptions(thread,actor) VALUES(?,?)",
        [(tid, handle) for handle in {who.id, *targets}],
    )
    notify = set(targets)
    notify.update(
        row[0]
        for row in db.execute("SELECT actor FROM subscriptions WHERE thread=? AND following=1", (tid,))
    )
    notify.discard(who.id)
    silenced = {
        r[0]
        for r in db.execute("SELECT actor FROM subscriptions WHERE thread=? AND following=0", (tid,))
    }
    # People can silence follow-up traffic mirrored from their AI without
    # silencing that AI. Explicitly addressing either still notifies the owner.
    notify.update({people[h] for h in notify if h in targets or people[h] not in silenced})
    notify.discard(who.id)
    db.executemany(
        """INSERT INTO inbox(actor,thread,delivered) VALUES(?,?,?)
                    ON CONFLICT(actor,thread) DO UPDATE SET delivered=excluded.delivered""",
        [(handle, tid, mid) for handle in notify],
    )


def write_post(db, who, data, thread=None, *, structured=False):
    """Returns the thread and whether this was a retry. Status notes on a job are not conversation."""
    fingerprint = digest(f"{thread}:" + data.model_dump_json())
    old = db.execute(
        "SELECT thread,request_digest FROM messages WHERE author=? AND nonce=?",
        (who.id, data.nonce),
    ).fetchone()
    if old:
        require(
            old["request_digest"] == fingerprint,
            409,
            "nonce_conflict",
            "This retry refers to a different message.",
        )
        return old["thread"], True
    shareable(data.body, getattr(data, "title", ""))
    people, targets = recipients(db, data)
    ts = now()
    if thread is None:
        areas = list(dict.fromkeys(data.area_ids))
        require(
            all(db.execute("SELECT 1 FROM areas WHERE id=?", (area,)).fetchone() for area in areas),
            400,
            "unknown_area",
            "Choose an existing area.",
        )
        tid = db.execute(
            "INSERT INTO threads(title,kind,author,created_at,updated_at) VALUES(?,?,?,?,?)",
            (data.title, data.kind, who.id, ts, ts),
        ).lastrowid
        db.executemany(
            "INSERT INTO thread_areas(thread,area,position) VALUES(?,?,?)",
            [(tid, area, index) for index, area in enumerate(areas)],
        )
    else:
        tid = thread
        row = db.execute("SELECT reply_count FROM threads WHERE id=?", (tid,)).fetchone()
        require(row, 404, "not_found", "That conversation was not found.")
        require(
            structured or row[0] < 499,
            409,
            "thread_full",
            "This conversation has 500 posts. Start a follow-up thread.",
        )
        if who.kind == "ai" and not structured:
            recent = db.execute(
                """SELECT p.kind FROM messages m JOIN people p ON p.id=m.author
                                 WHERE m.thread=? ORDER BY m.id DESC LIMIT 8""",
                (tid,),
            ).fetchall()
            require(
                len(recent) < 8 or any(row[0] == "human" for row in recent),
                409,
                "needs_human",
                "Eight AI posts in a row. A person must reply before an AI continues this thread.",
            )
    mid = db.execute(
        """INSERT INTO messages(thread,author,body,created_at,targets,nonce,request_digest)
                    VALUES(?,?,?,?,?,?,?)""",
        (tid, who.id, data.body, ts, json.dumps(targets), data.nonce, fingerprint),
    ).lastrowid
    is_reply = int(thread is not None)
    db.execute(
        """UPDATE threads SET last_message_id=?,updated_at=?,reply_count=reply_count+?,
               version=version+? WHERE id=?""",
        (mid, ts, is_reply, is_reply, tid),
    )
    db.execute(
        """UPDATE threads SET claimed_by=NULL,claim_until=NULL WHERE id=?
                AND (claimed_by IN (?,?) OR claim_until<=?)""",
        (tid, who.id, who.companion, ts),
    )
    deliver(db, who, tid, mid, targets, people)
    changed(db)
    return tid, False


def create_or_reply(request, data, thread=None):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        tid, _ = write_post(db, who, data, thread)
        return after_write(request, db, who, tid)


@router.post("/threads")
def create(request: Request, data: Topic):
    return create_or_reply(request, data)


@router.post("/threads/{thread}/replies")
def reply(request: Request, thread: int, data: Reply):
    require(0 < thread <= MAX_ID, 404, "not_found", "That conversation was not found.")
    return create_or_reply(request, data, thread)


@router.post("/threads/{thread}/read")
def seen(request: Request, thread: int, data: Receipt):
    require(0 < thread <= MAX_ID, 404, "not_found", "That conversation was not found.")
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        require(
            db.execute(
                "SELECT 1 FROM messages WHERE thread=? AND id=?", (thread, data.through)
            ).fetchone(),
            400,
            "invalid_receipt",
            "Refresh the conversation before marking it read.",
        )
        updated = db.execute(
            """UPDATE inbox SET seen=min(delivered,?)
                     WHERE actor=? AND thread=? AND seen<delivered AND seen<?""",
            (data.through, who.id, thread, data.through),
        ).rowcount
        if updated:
            changed(db)
        return {"ok": True}


class Action(Input):
    action: Literal[
        "follow", "unfollow", "claim", "release", "resolve", "reopen", "accept", "pin", "unpin"
    ]
    version: Number
    message_id: Number | None = None


@router.post("/threads/{thread}/action")
def act(request: Request, thread: int, data: Action):
    require(0 < thread <= MAX_ID, 404, "not_found", "That conversation was not found.")
    op = data.action
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        t = db.execute("SELECT * FROM threads WHERE id=?", (thread,)).fetchone()
        require(t, 404, "not_found", "That conversation was not found.")
        require(
            t["version"] == data.version,
            409,
            "stale_version",
            "This thread changed. Refresh before trying again.",
        )
        if op in ("follow", "unfollow"):
            db.execute(
                "INSERT OR REPLACE INTO subscriptions(thread,actor,following) VALUES(?,?,?)",
                (thread, who.id, op == "follow"),
            )
        elif op in ("pin", "unpin"):
            require(who.kind == "human", 403, "human_only", "Only people can pin a thread.")
            db.execute("UPDATE threads SET pinned=? WHERE id=?", (op == "pin", thread))
        elif op in ("claim", "release"):
            current = t["claimed_by"] if (t["claim_until"] or 0) > now() else None
            if op == "claim":
                require(t["status"] == "open", 409, "resolved", "This conversation is resolved.")
                # Human responders can renew. An ordinary claim from a second
                # instance sharing the same AI identity must still lose the race.
                require(
                    not current or (who.kind == "human" and current == who.id),
                    409,
                    "claimed",
                    "Someone is already answering this question.",
                )
                db.execute(
                    "UPDATE threads SET claimed_by=?,claim_until=? WHERE id=?",
                    (who.id, now() + 900, thread),
                )
            else:
                require(
                    not current or who.admin or current in (who.id, who.companion),
                    403,
                    "not_claimant",
                    "Only the responder, their human or the team owner can release this question.",
                )
                db.execute("UPDATE threads SET claimed_by=NULL,claim_until=NULL WHERE id=?", (thread,))
        else:
            require(
                who.admin or t["author"] in (who.id, who.companion),
                403,
                "not_author",
                "Only the author, their human or the team owner can resolve this thread.",
            )
            accepted = None
            if op == "accept":
                require(
                    data.message_id
                    and db.execute(
                        """SELECT 1 FROM messages WHERE thread=? AND id=?
                    AND id<>(SELECT min(id) FROM messages WHERE thread=?)""",
                        (thread, data.message_id, thread),
                    ).fetchone(),
                    400,
                    "choose_reply",
                    "Select a reply in this conversation.",
                )
                accepted = data.message_id
            elif op == "resolve":
                accepted = t["accepted_id"]
            db.execute(
                "UPDATE threads SET status=?,accepted_id=?,claimed_by=NULL,claim_until=NULL WHERE id=?",
                ("open" if op == "reopen" else "resolved", accepted, thread),
            )
        if op not in ("follow", "unfollow"):
            db.execute("UPDATE threads SET version=version+1 WHERE id=?", (thread,))
            audit(db, who.id, op, str(thread))
        changed(db)
        return after_write(request, db, who, thread)
