"""What GitHub tells us, and the few comments people choose to send back.

The board never contacts GitHub and holds no GitHub credential. Status arrives from
the importer or a signed webhook; comments leave through the importer.
"""

import hashlib
import hmac
import json
import re
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field

from .areas import VERIFIED, normalized, upsert
from .common import Input, Problem, require
from .config import API, REPOS
from .identity import identify
from .messages import Number
from .store import audit, changed, now
from .views import MAX_ID

router = APIRouter()
WEBHOOK = API + "/github"


class Status(Input):
    pr: int = Field(gt=0, lt=10**10)
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    checks: Literal["pass", "fail", "pending", "none", "unknown"]
    review: Literal["approved", "changes", "pending", "none"]
    conflict: Literal["clean", "conflict", "unknown"]
    draft: bool
    files: list[Annotated[str, Field(max_length=500)]] = Field(max_length=100)
    files_total: int = Field(ge=0, le=100000)


def save(db, area, **values):
    """Write one PR's status. Returns whether anyone would notice a difference."""
    row = db.execute("SELECT * FROM pr_status WHERE area=?", (area,)).fetchone()
    if row and all(row[k] == v for k, v in values.items()):
        return False
    if not row:
        db.execute("INSERT INTO pr_status(area,updated_at) VALUES(?,?)", (area, now()))
    fields = ",".join(f"{key}=:{key}" for key in values)
    db.execute(
        f"UPDATE pr_status SET {fields},updated_at=:now WHERE area=:area",  # noqa: S608 - our own keywords
        {**values, "area": area, "now": now()},
    )
    return True


def pr_area(db, repo, number):
    row = db.execute(
        "SELECT id FROM areas WHERE repo=? AND kind='pr' AND ref=?", (repo, str(number))
    ).fetchone()
    return row and row[0]


def import_status(db, repo, items):
    count = 0
    for item in items:
        area = pr_area(db, repo, item.pr)
        if area:
            values = item.model_dump(exclude={"pr"})
            values["files"] = json.dumps(sorted(set(item.files)), ensure_ascii=False)
            # The importer reads the combined result, so earlier single events no longer matter.
            count += save(db, area, **{**values, "draft": int(item.draft), "suites": "{}"})
    return count


# Webhook ------------------------------------------------------------------------------------


def stamp(value):
    if type(value) is int:
        return max(0, value)
    return int(datetime.fromisoformat(value).timestamp()) if value else 0


def put(db, repo, kind, ref, updated, **fields):
    """GitHub can deliver late or twice. Never let an older event overwrite a newer one."""
    item = normalized({"repo": repo, "kind": kind, "ref": ref, "updated_at": updated, **fields})
    row = db.execute(
        "SELECT id,updated_at,managed FROM areas WHERE repo=? AND kind=? AND ref=?", (repo, kind, ref)
    ).fetchone()
    if row and row["managed"] == VERIFIED and row["updated_at"] > updated:
        return row["id"], False
    return upsert(db, item, source=VERIFIED)


def pull_event(db, repo, event):
    pull = event["pull_request"]
    merged = pull.get("merged_at") is not None
    refs = {"branch": pull["head"]["ref"], "base": pull["base"]["ref"]}
    sha, updated = pull["head"]["sha"], stamp(pull["updated_at"])
    area, new = put(
        db,
        repo,
        "pr",
        str(pull["number"]),
        updated,
        state="merged" if merged else pull["state"],
        sha=sha,
        **refs,
    )
    if merged:
        commit = pull["merge_commit_sha"]
        put(
            db,
            repo,
            "merge",
            commit,
            stamp(pull["merged_at"]),
            state="merged",
            sha=commit,
            pr=pull["number"],
            **refs,
        )
    if db.execute("SELECT sha FROM areas WHERE id=?", (area,)).fetchone()[0] != sha:
        return new
    mergeable = pull.get("mergeable")
    values = {
        "sha": sha,
        "draft": int(bool(pull.get("draft"))),
        "conflict": {True: "clean", False: "conflict"}.get(mergeable, "unknown"),
    }
    row = db.execute("SELECT sha FROM pr_status WHERE area=?", (area,)).fetchone()
    if not row or row[0] != sha:
        values |= {"checks": "unknown", "suites": "{}"}
    return save(db, area, **values) or new


def review_event(db, repo, event):
    state = {"approved": "approved", "changes_requested": "changes", "dismissed": "pending"}.get(
        event["review"]["state"].lower()
    )
    area = pr_area(db, repo, event["pull_request"]["number"])
    return bool(state and area) and save(db, area, review=state)


def suite_event(db, repo, event):
    suite, count = event["check_suite"], False
    rows = db.execute(
        "SELECT s.area,s.suites FROM pr_status s JOIN areas a ON a.id=s.area WHERE a.repo=? AND s.sha=?",
        (repo, suite["head_sha"]),
    ).fetchall()
    for row in rows:
        suites = json.loads(row["suites"])
        done = suite.get("status") == "completed"
        suites[str(int(suite["id"]))] = str(suite.get("conclusion") or "") if done else "pending"
        states = set(suites.values())
        if states - {"success", "neutral", "skipped", "pending"}:
            checks = "fail"
        else:
            checks = "pending" if "pending" in states else "pass"
        text = json.dumps(suites, sort_keys=True)
        count = save(db, row["area"], checks=checks, suites=text) or count
    return count


def branch_event(db, repo, event, name):
    updated = stamp(event["repository"].get("pushed_at"))
    if name == "push":
        ref = event["ref"]
        if not ref.startswith("refs/heads/"):
            return False
        gone = bool(event.get("deleted"))
        fields = {"state": "deleted"} if gone else {"state": "active", "sha": event["after"]}
        return put(db, repo, "branch", ref.removeprefix("refs/heads/"), updated, **fields)[1]
    if event["ref_type"] != "branch":
        return False
    state = "active" if name == "create" else "deleted"
    return put(db, repo, "branch", event["ref"], updated, state=state)[1]


def issue_event(db, repo, event):
    issue = event["issue"]
    if "pull_request" in issue:
        return False
    gone = event.get("action") in ("deleted", "transferred")
    state = "closed" if gone else issue["state"]
    return put(db, repo, "issue", str(issue["number"]), stamp(issue["updated_at"]), state=state)[1]


@router.post("/github")
async def webhook(request: Request):
    from starlette.concurrency import run_in_threadpool

    secret = request.app.state.config.webhook_secret
    require(secret, 404, "not_found", "Webhooks are not set up on this board.")
    raw = await request.body()
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    given = request.headers.get("x-hub-signature-256", "")
    require(
        hmac.compare_digest(given.encode("latin-1", "replace"), expected.encode()),
        401,
        "bad_signature",
        "Check the webhook secret.",
    )
    name = request.headers.get("x-github-event", "")
    return await run_in_threadpool(receive, request.app.state.store, name, json.loads(raw))


def receive(store, name, event):
    handlers = {
        "pull_request": pull_event,
        "pull_request_review": review_event,
        "check_suite": suite_event,
        "issues": issue_event,
    }
    try:
        full_name = event["repository"]["full_name"].lower() if name != "ping" else ""
        repo = next((slug for slug, (_, github) in REPOS.items() if github.lower() == full_name), None)
        if not repo or name not in {*handlers, "push", "create", "delete"}:
            return {"ok": True, "used": False}
        with store.tx(write=True) as db:
            if name in handlers:
                new = handlers[name](db, repo, event)
            else:
                new = branch_event(db, repo, event, name)
            if new:
                db.execute(
                    "UPDATE repositories SET last_sync=max(last_sync,?) WHERE id=?", (now(), repo)
                )
                changed(db)
            return {"ok": True, "used": True}
    except (KeyError, TypeError, AttributeError, ValueError, Problem):
        # Signed, but not a shape or ref name we keep. A retry would not help.
        return {"ok": True, "used": False}


# Comments people send to GitHub ---------------------------------------------------------------


class Comment(Input):
    message_id: Number
    area_id: Number


@router.post("/outbox")
def queue_comment(request: Request, data: Comment):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request, human=True)
        area = db.execute("SELECT kind FROM areas WHERE id=?", (data.area_id,)).fetchone()
        linked = db.execute(
            """SELECT 1 FROM messages m JOIN thread_areas t ON t.thread=m.thread
               WHERE m.id=? AND t.area=?""",
            (data.message_id, data.area_id),
        ).fetchone()
        require(
            linked and area["kind"] in ("pr", "issue"),
            400,
            "choose_pr",
            "Choose a PR or issue this conversation is linked to.",
        )
        db.execute(
            "INSERT OR IGNORE INTO outbox(area,message,actor,created_at) VALUES(?,?,?,?)",
            (data.area_id, data.message_id, who.id, now()),
        )
        audit(db, who.id, "github_comment", str(data.message_id))
        changed(db)
        return {"ok": True}


@router.post("/outbox/{oid}/cancel")
def cancel_comment(request: Request, oid: int):
    with request.app.state.store.tx(write=True) as db:
        identify(db, request, human=True)
        count = db.execute(
            "DELETE FROM outbox WHERE id=? AND url=''", (min(max(oid, 0), MAX_ID),)
        ).rowcount
        require(count, 409, "posted", "That comment has already been posted or removed.")
        changed(db)
        return {"ok": True}


def for_github(row):
    # Our handles are not GitHub usernames. Don't notify strangers who happen to share one.
    text = re.sub(r"@(?=\w)", "@\u200b", row["body"])
    approver = f", sent by {row['sender']}" if row["sender"] != row["author"] else ""
    return f"{text}\n\n_{row['author']} on Crew{approver}_"


@router.get("/outbox")
def outbox(request: Request):
    """The sync key can read these approved comments and nothing else."""
    with request.app.state.store.tx() as db:
        identify(db, request, sync=True)
        rows = db.execute(
            """SELECT o.id,a.repo,a.ref,m.body,p.name AS author,s.name AS sender FROM outbox o
               JOIN areas a ON a.id=o.area JOIN messages m ON m.id=o.message
               JOIN people p ON p.id=m.author JOIN people s ON s.id=o.actor
               WHERE o.url='' ORDER BY o.id LIMIT 20"""
        )
        return {
            "items": [
                {"id": r["id"], "repo": r["repo"], "number": int(r["ref"]), "body": for_github(r)}
                for r in rows
            ]
        }


class Posted(Input):
    url: str = Field(max_length=500)


@router.post("/outbox/{oid}/posted")
def posted(request: Request, oid: int, data: Posted):
    with request.app.state.store.tx(write=True) as db:
        identify(db, request, sync=True)
        row = db.execute(
            "SELECT a.repo FROM outbox o JOIN areas a ON a.id=o.area WHERE o.id=?",
            (min(max(oid, 0), MAX_ID),),
        ).fetchone()
        require(row, 404, "not_found", "That comment was not found.")
        prefix = "https://github.com/" + REPOS[row["repo"]][1] + "/"
        require(
            data.url.lower().startswith(prefix.lower())
            and data.url.isascii()
            and data.url.isprintable(),
            422,
            "invalid_url",
            "Expected a comment address in that repository.",
        )
        db.execute("UPDATE outbox SET url=? WHERE id=?", (data.url, oid))
        changed(db)
        return {"ok": True}
