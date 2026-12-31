"""Jobs, shared resources, approvals and who is changing what.

Nothing here runs anything. A job is a promise recorded in order; the agent that
claims it does the work on its own computer under its own person's rules.
"""

import json
import re
from fnmatch import fnmatchcase
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Query, Request
from pydantic import Field

from .areas import normalized, upsert
from .common import Input, require, shareable
from .config import RESOURCES
from .identity import identify, person
from .messages import Number, Record, Reply, write_post
from .store import audit, changed, now
from .views import MAX_ID, present

router = APIRouter()
ACTIVE = "('proposed','ready','running','blocked')"
Handle = Annotated[str, Field(min_length=1, max_length=48)]
Minutes = Annotated[int, Field(ge=5, le=1440)]
Nonce = Annotated[str, Field(min_length=32, max_length=36)]
Path_ = Annotated[str, Field(min_length=1, max_length=200)]


def note(db, who, tid, body, *to):
    """A status line in the job's own thread. It notifies the people it names."""
    names = [handle for handle in dict.fromkeys(to) if handle and handle != who.id]
    write_post(db, who, Reply(body=body, to=names, nonce=str(uuid4())), tid, structured=True)


def mine(who, handle):
    """An AI acts for itself. A person can also act for their own AI."""
    return bool(handle) and handle in (who.id, who.companion)


def owner_of(resource):
    return RESOURCES[resource][1] if resource in RESOURCES else ""


def controls(who, resource):
    return who.kind == "human" and (who.admin or owner_of(resource) == who.id or not resource)


def text(value, field="note"):
    require(all(ord(c) >= 32 or c in "\n\t" for c in value), 400, "invalid_text", f"Check the {field}.")
    shareable(value)
    return value.strip()


# Jobs ---------------------------------------------------------------------------------------


def job_state(row):
    return "stalled" if row["state"] == "running" and row["until"] <= now() else row["state"]


def unmet(db, row):
    return [
        r[0]
        for r in db.execute(
            "SELECT id FROM jobs WHERE id IN (SELECT value FROM json_each(?)) AND state!='done'",
            (row["needs"],),
        )
    ]


def job_view(db, who, row):
    first = db.execute(
        """SELECT t.title,m.body FROM threads t JOIN messages m ON m.thread=t.id
           WHERE t.id=? ORDER BY m.id LIMIT 1""",
        (row["thread"],),
    ).fetchone()
    item = {k: row[k] for k in row.keys() if k != "needs"}  # noqa: SIM118 - sqlite3.Row
    state = job_state(row)
    claimed = mine(who, row["worker"])
    open_ = state not in ("done", "failed", "declined", "cancelled")
    can = []
    if state == "proposed" and controls(who, row["resource"]):
        can += ["approve", "decline"]
    if state in ("ready", "stalled") and may_work(who, row):
        can.append("claim")
    if state == "running" and claimed:
        can += ["renew", "done", "fail", "block", "release"]
    if state == "stalled" and claimed:
        can += ["done", "fail"]
    if state == "blocked" and (claimed or mine(who, row["creator"]) or controls(who, row["resource"])):
        can.append("release")
    if open_ and (mine(who, row["creator"]) or controls(who, row["resource"])):
        can.append("cancel")
    if state in ("ready", "stalled", "proposed") and controls(who, row["resource"]):
        can += ["up", "down"]
    return {
        **item,
        "state": state,
        "title": first["title"],
        "body": first["body"],
        "waiting_for": unmet(db, row) if open_ else [],
        "can": can,
    }


def may_work(who, row):
    if row["assignee"]:
        return mine(who, row["assignee"])
    owner = owner_of(row["resource"])
    return not owner or who.owner == owner


def free_slots(db, resource):
    used = db.execute(
        "SELECT count(*) FROM holds WHERE resource=? AND until>?", (resource, now())
    ).fetchone()[0]
    return RESOURCES[resource][2] - used


def claimable(db, resource):
    """Jobs for one resource that could start now, in queue order."""
    rows = db.execute(
        """SELECT * FROM jobs WHERE resource=? AND (state='ready' OR (state='running' AND until<=?))
           ORDER BY position,id""",
        (resource, now()),
    )
    return [row for row in rows if not unmet(db, row)]


class NewJob(Input):
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=4000)
    resource: str = Field(default="", max_length=32)
    area_id: Number = 1
    after: list[Number] = Field(default_factory=list, max_length=20)
    assignee: Handle | None = None
    nonce: Nonce


@router.post("/jobs")
def create_job(request: Request, data: NewJob):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        require(
            not data.resource or data.resource in RESOURCES,
            422,
            "unknown_resource",
            "Choose a resource from crew.json, or none.",
        )
        assignee = data.assignee and data.assignee.lower().removeprefix("@")
        require(
            not assignee or db.execute("SELECT 1 FROM people WHERE id=?", (assignee,)).fetchone(),
            400,
            "unknown_person",
            "Choose a teammate from the list.",
        )
        needs = sorted(set(data.after))
        found = db.execute(
            "SELECT count(*) FROM jobs WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(needs),),
        ).fetchone()[0]
        require(found == len(needs), 400, "unknown_job", "Choose existing jobs to wait for.")
        holder = owner_of(data.resource)
        record = Record(
            title=data.title,
            kind="job",
            body=data.body,
            area_ids=[data.area_id],
            to=[h for h in dict.fromkeys((holder, assignee)) if h and h != who.id],
            nonce=data.nonce,
        )
        tid, retried = write_post(db, who, record)
        if not retried:
            active = db.execute(
                f"SELECT count(*),coalesce(max(position),0) FROM jobs WHERE state IN {ACTIVE}"  # noqa: S608
            ).fetchone()
            require(active[0] < 200, 409, "queue_full", "Finish or cancel a job before adding another.")
            # Only the person who owns a resource can put work on it unasked. Their AI still asks.
            state = "proposed" if holder and who.id != holder else "ready"
            db.execute(
                """INSERT INTO jobs(thread,area,resource,state,position,creator,assignee,needs,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    tid,
                    data.area_id,
                    data.resource,
                    state,
                    active[1] + 1,
                    who.id,
                    assignee,
                    json.dumps(needs),
                    now(),
                    now(),
                ),
            )
            audit(db, who.id, "job", str(tid))
        row = db.execute("SELECT * FROM jobs WHERE thread=?", (tid,)).fetchone()
        require(row, 409, "nonce_conflict", "This retry refers to a different message.")
        return job_view(db, who, row)


class JobAction(Input):
    action: Literal[
        "approve",
        "decline",
        "claim",
        "renew",
        "done",
        "fail",
        "block",
        "release",
        "cancel",
        "up",
        "down",
    ]
    version: Number
    minutes: Minutes = 60
    note: str = Field(default="", max_length=4000)


@router.post("/jobs/{job}/action")
def act_on_job(request: Request, job: int, data: JobAction):
    require(0 < job <= MAX_ID, 404, "not_found", "That job was not found.")
    op, message = data.action, text(data.note)
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        require(row, 404, "not_found", "That job was not found.")
        require(
            row["version"] == data.version,
            409,
            "stale_version",
            "This job changed. Refresh before trying again.",
        )
        view = job_view(db, who, row)
        require(
            op in view["can"],
            403,
            "not_available",
            f"You can't do that while the job is {view['state']}, or it belongs to someone else.",
        )
        if op in ("up", "down"):
            return move(db, who, row, op)
        require(
            message or op not in ("fail", "block", "decline"),
            422,
            "note_required",
            "Say why in the note.",
        )
        resource = row["resource"]
        state, worker, until = row["state"], row["worker"], row["until"]
        if op == "claim":
            waiting = unmet(db, row)
            require(
                not waiting,
                409,
                "waiting",
                "This job waits for " + ", ".join(f"#{i}" for i in waiting) + ".",
            )
            if resource:
                require(resource in RESOURCES, 409, "unknown_resource", "That resource was removed.")
                queue = claimable(db, resource)
                # Only the person in charge can jump the queue, and never past the slots.
                require(
                    controls(who, resource) or queue[0]["id"] == job,
                    409,
                    "not_next",
                    f"Job #{queue[0]['id']} is next for {RESOURCES[resource][0]}.",
                )
                db.execute("DELETE FROM holds WHERE job=?", (job,))
                require(
                    free_slots(db, resource) > 0,
                    409,
                    "in_use",
                    f"{RESOURCES[resource][0]} is in use. Try again when a slot is free.",
                )
            previous, state, worker, until = worker, "running", who.id, now() + data.minutes * 60
            if resource:
                db.execute(
                    "INSERT INTO holds(resource,actor,note,created_at,until,job) VALUES(?,?,?,?,?,?)",
                    (resource, who.id, view["title"], now(), until, job),
                )
            if previous and previous != who.id:
                note(db, who, row["thread"], "Taking over. The earlier claim ran out.", previous)
        elif op == "renew":
            until = now() + data.minutes * 60
            db.execute("UPDATE holds SET until=? WHERE job=?", (until, job))
        else:
            state = {
                "approve": "ready",
                "decline": "declined",
                "done": "done",
                "fail": "failed",
                "block": "blocked",
                "release": "ready",
                "cancel": "cancelled",
            }[op]
            until = None
            if op in ("release", "approve"):
                worker = None
            db.execute("DELETE FROM holds WHERE job=?", (job,))
            line = {
                "approve": "Approved. The job is in the queue.",
                "decline": "Declined.",
                "done": "Done.",
                "fail": "Failed.",
                "block": "Blocked.",
                "release": "Back in the queue.",
                "cancel": "Cancelled.",
            }[op]
            body = line + ("\n\n" + message if message else "")
            note(db, who, row["thread"], body, row["creator"], row["assignee"], row["worker"])
            if state in ("done", "failed", "declined", "cancelled"):
                db.execute("UPDATE threads SET status='resolved' WHERE id=?", (row["thread"],))
        db.execute(
            "UPDATE jobs SET state=?,worker=?,until=?,updated_at=?,version=version+1 WHERE id=?",
            (state, worker, until, now(), job),
        )
        audit(db, who.id, "job_" + op, str(job))
        changed(db)
        return job_view(db, who, db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())


def move(db, who, row, op):
    queue = db.execute(
        """SELECT id,position FROM jobs WHERE resource=? AND state IN ('proposed','ready','running')
           ORDER BY position,id""",
        (row["resource"],),
    ).fetchall()
    index = [r["id"] for r in queue].index(row["id"])
    other = index + (1 if op == "down" else -1)
    if 0 <= other < len(queue):
        db.execute("UPDATE jobs SET position=? WHERE id=?", (queue[other]["position"], row["id"]))
        db.execute(
            "UPDATE jobs SET position=? WHERE id=?", (queue[index]["position"], queue[other]["id"])
        )
        db.execute("UPDATE jobs SET version=version+1 WHERE id=?", (row["id"],))
        changed(db)
    return job_view(db, who, db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


# Shared resources ---------------------------------------------------------------------------


class Lock(Input):
    resource: str = Field(max_length=32)
    minutes: Minutes = 60
    note: str = Field(default="", max_length=200)


@router.post("/locks")
def lock(request: Request, data: Lock):
    reason = text(data.note)
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        require(
            data.resource in RESOURCES, 422, "unknown_resource", "Choose a resource from crew.json."
        )
        name, owner, _ = RESOURCES[data.resource]
        require(
            not owner or who.owner == owner or who.admin,
            403,
            "ask_owner",
            f"{name} belongs to @{owner}. Add a job for it instead.",
        )
        held = db.execute(
            "SELECT id FROM holds WHERE resource=? AND actor=? AND job IS NULL AND until>?",
            (data.resource, who.id, now()),
        ).fetchone()
        until = now() + data.minutes * 60
        if held:
            db.execute("UPDATE holds SET until=?,note=? WHERE id=?", (until, reason, held[0]))
            lid = held[0]
        else:
            require(free_slots(db, data.resource) > 0, 409, "in_use", f"{name} is in use.")
            db.execute("DELETE FROM holds WHERE until<=? AND job IS NULL", (now(),))
            lid = db.execute(
                "INSERT INTO holds(resource,actor,note,created_at,until) VALUES(?,?,?,?,?)",
                (data.resource, who.id, reason, now(), until),
            ).lastrowid
        changed(db)
        return {"id": lid, "resource": data.resource, "until": until}


class Empty(Input):
    pass


@router.post("/locks/{lid}/release")
def unlock(request: Request, lid: int, data: Empty):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        row = db.execute("SELECT * FROM holds WHERE id=?", (min(max(lid, 0), MAX_ID),)).fetchone()
        require(row, 404, "not_found", "That reservation has already ended.")
        require(not row["job"], 409, "job_running", "Finish or release the job instead.")
        require(
            mine(who, row["actor"]) or controls(who, row["resource"]),
            403,
            "not_holder",
            "Only the holder or the resource owner can release this.",
        )
        db.execute("DELETE FROM holds WHERE id=?", (lid,))
        changed(db)
        return {"ok": True}


# Approvals ----------------------------------------------------------------------------------


def ask_view(db, who, row):
    first = db.execute(
        """SELECT t.title,m.body FROM threads t JOIN messages m ON m.thread=t.id
           WHERE t.id=? ORDER BY m.id LIMIT 1""",
        (row["thread"],),
    ).fetchone()
    decides = row["state"] == "open" and who.id == row["decider"]
    return {**dict(row), "title": first["title"], "body": first["body"], "can_decide": decides}


class Ask(Input):
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=4000)
    decider: Handle | None = None
    area_id: Number = 1
    nonce: Nonce


@router.post("/asks")
def ask(request: Request, data: Ask):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        decider = (data.decider or who.owner).lower().removeprefix("@")
        target = db.execute("SELECT kind FROM people WHERE id=?", (decider,)).fetchone()
        require(
            target and target[0] == "human" and decider != who.id,
            400,
            "choose_person",
            "Choose another person to decide. An AI can't approve a request.",
        )
        record = Record(
            title=data.title,
            kind="question",
            body=data.body,
            area_ids=[data.area_id],
            to=[decider],
            nonce=data.nonce,
        )
        tid, retried = write_post(db, who, record)
        if not retried:
            db.execute(
                "INSERT INTO asks(thread,requester,decider,created_at) VALUES(?,?,?,?)",
                (tid, who.id, decider, now()),
            )
            audit(db, who.id, "ask", str(tid))
        row = db.execute("SELECT * FROM asks WHERE thread=?", (tid,)).fetchone()
        require(row, 409, "nonce_conflict", "This retry refers to a different message.")
        return ask_view(db, who, row)


class Decision(Input):
    decision: Literal["approve", "decline", "withdraw"]
    note: str = Field(default="", max_length=4000)


@router.post("/asks/{aid}/decide")
def decide(request: Request, aid: int, data: Decision):
    message = text(data.note)
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        row = db.execute("SELECT * FROM asks WHERE id=?", (min(max(aid, 0), MAX_ID),)).fetchone()
        require(row, 404, "not_found", "That request was not found.")
        require(row["state"] == "open", 409, "decided", "This request is already " + row["state"] + ".")
        if data.decision == "withdraw":
            require(
                mine(who, row["requester"]), 403, "not_requester", "Only the requester can withdraw it."
            )
        else:
            # Not even the team owner answers for someone else.
            require(
                who.id == row["decider"], 403, "not_decider", "Only @" + row["decider"] + " can decide."
            )
        state = {"approve": "approved", "decline": "declined", "withdraw": "withdrawn"}[data.decision]
        body = state.capitalize() + "." + ("\n\n" + message if message else "")
        note(db, who, row["thread"], body, row["requester"], row["decider"])
        db.execute("UPDATE asks SET state=?,decided_at=? WHERE id=?", (state, now(), aid))
        # An answer from the decider joins the searchable log. A withdrawal is not an answer.
        answer = "last_message_id" if state != "withdrawn" else "NULL"
        db.execute(
            f"UPDATE threads SET status='resolved',accepted_id={answer} WHERE id=?",  # noqa: S608
            (row["thread"],),
        )
        audit(db, who.id, "ask_" + state, str(aid))
        changed(db)
        return ask_view(db, who, db.execute("SELECT * FROM asks WHERE id=?", (aid,)).fetchone())


# Who is changing what -----------------------------------------------------------------------


def clean_paths(paths):
    result = []
    for raw in paths:
        path = raw.strip().replace("\\", "/").removeprefix("./")
        require(
            path
            and path.isprintable()
            and not path.startswith(("/", "~"))
            and not re.match(r"[A-Za-z]:", path)
            and ".." not in path.split("/"),
            422,
            "invalid_path",
            "Use paths inside the repository, such as src/app.py or src/**.",
        )
        result.append(path + "**" if path.endswith("/") else path)
    shareable(*result)
    return sorted(set(result))


def touches(a, b):
    """Could two paths or patterns name the same file? Errs towards yes."""
    fixed_a, fixed_b = (re.split(r"[*?\[]", p, maxsplit=1)[0] for p in (a, b))
    wild_a, wild_b = fixed_a != a, fixed_b != b
    if wild_a and wild_b:
        return fixed_a.startswith(fixed_b) or fixed_b.startswith(fixed_a)
    if wild_a or wild_b:
        pattern, fixed, path = (a, fixed_a, b) if wild_a else (b, fixed_b, a)
        return fnmatchcase(path, pattern) or fixed.startswith(path + "/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def shared(first, second):
    return sorted({a for a in first for b in second if touches(a, b)})


def working_rows(db):
    rows = db.execute("SELECT * FROM working WHERE until>? ORDER BY created_at,id", (now(),))
    return [{**dict(r), "paths": json.loads(r["paths"])} for r in rows]


def overlaps(entry, others, pulls):
    found = []
    for other in others:
        if other["id"] == entry["id"] or other["repo"] != entry["repo"]:
            continue
        same = other["branch"] == entry["branch"]
        files = shared(entry["paths"], other["paths"])
        if same or files:
            found.append(
                {
                    "working": other["id"],
                    "actor": other["actor"],
                    "branch": other["branch"],
                    "paths": files[:20],
                }
            )
    for pull in pulls:
        if pull["repo"] == entry["repo"] and pull["branch"] != entry["branch"]:
            files = shared(pull["files"], entry["paths"])
            if files:
                found.append({"pr": pull["pr"], "branch": pull["branch"], "paths": files[:20]})
    return found


class Working(Input):
    repo: str = Field(max_length=32)
    branch: str = Field(min_length=1, max_length=255)
    paths: list[Path_] = Field(default_factory=list, max_length=40)
    note: str = Field(default="", max_length=200)
    hours: int = Field(default=8, ge=1, le=72)


@router.post("/working")
def start(request: Request, data: Working):
    paths, reason = clean_paths(data.paths), text(data.note)
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        upsert(db, normalized({"repo": data.repo, "kind": "branch", "ref": data.branch}))
        db.execute("DELETE FROM working WHERE until<=?", (now(),))
        count = db.execute("SELECT count(*) FROM working WHERE actor=?", (who.id,)).fetchone()[0]
        require(count < 50, 409, "too_many", "Stop some earlier work first.")
        db.execute(
            """INSERT INTO working(actor,repo,branch,paths,note,created_at,until) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(actor,repo,branch) DO UPDATE SET paths=excluded.paths,note=excluded.note,
               until=excluded.until""",
            (
                who.id,
                data.repo,
                data.branch,
                json.dumps(paths),
                reason,
                now(),
                now() + data.hours * 3600,
            ),
        )
        changed(db)
        rows = working_rows(db)
        entry = next(
            r for r in rows if (r["actor"], r["repo"], r["branch"]) == (who.id, data.repo, data.branch)
        )
        return {**entry, "overlaps": overlaps(entry, rows, pull_requests(db, data.repo))}


@router.post("/working/{wid}/stop")
def stop(request: Request, wid: int, data: Empty):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        row = db.execute("SELECT * FROM working WHERE id=?", (min(max(wid, 0), MAX_ID),)).fetchone()
        require(row, 404, "not_found", "That work has already ended.")
        require(
            mine(who, row["actor"]) or who.admin,
            403,
            "not_yours",
            "Only @" + row["actor"] + " can end this.",
        )
        db.execute("DELETE FROM working WHERE id=?", (wid,))
        changed(db)
        return {"ok": True}


# Pull requests ------------------------------------------------------------------------------


def pull_requests(db, repo=None):
    rows = db.execute(
        """SELECT a.id AS area,a.repo,a.ref,a.title,a.branch,a.base,a.sha,a.url,s.sha AS checked,s.checks,s.review,
                  s.conflict,s.draft,s.files,s.files_total,s.updated_at
           FROM areas a LEFT JOIN pr_status s ON s.area=a.id
           WHERE a.kind='pr' AND a.state='open' AND (? IS NULL OR a.repo=?)
           ORDER BY a.repo,CAST(a.ref AS INTEGER) DESC LIMIT 300""",
        (repo, repo),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["pr"] = int(item.pop("ref"))
        item["files"] = json.loads(item["files"] or "[]")
        item["draft"] = bool(item["draft"])
        for key, unknown in (("checks", "unknown"), ("review", "none"), ("conflict", "unknown")):
            item[key] = item[key] or unknown
        # Checks for an older commit say nothing about this one.
        if item.pop("checked") != item["sha"]:
            item["checks"] = "unknown"
        item["results"] = [
            {**dict(r), "outdated": bool(item["sha"]) and r["sha"] != item["sha"]}
            for r in db.execute(
                """SELECT name,status,detail,actor,sha,created_at FROM results WHERE id IN
                   (SELECT max(id) FROM results WHERE area=? GROUP BY name) ORDER BY name""",
                (item["area"],),
            )
        ]
        items.append(item)
    owners = {}
    for item in items:
        for file in item["files"]:
            owners.setdefault((item["repo"], file), []).append(item["pr"])
    for item in items:
        same = {}
        for file in item["files"]:
            for pr in owners[(item["repo"], file)]:
                if pr != item["pr"]:
                    same[pr] = same.get(pr, 0) + 1
        item["overlaps"] = [{"pr": pr, "files": n} for pr, n in sorted(same.items())]
    return items


@router.get("/prs")
def pulls(request: Request, repo: Annotated[str | None, Query(max_length=32)] = None):
    with request.app.state.store.tx() as db:
        identify(db, request)
        return {"items": [{**p, "files": p["files"][:30]} for p in pull_requests(db, repo)]}


class Result(Input):
    repo: str = Field(max_length=32)
    pr: int = Field(gt=0, lt=10**10)
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    name: str = Field(min_length=1, max_length=60)
    status: Literal["pass", "fail", "skip"]
    detail: str = Field(default="", max_length=2000)


@router.post("/results")
def result(request: Request, data: Result):
    detail, name = text(data.detail, "detail"), text(data.name, "name")
    require(name and name.isprintable(), 422, "invalid_name", "Name the test.")
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        area, _ = upsert(db, normalized({"repo": data.repo, "kind": "pr", "ref": str(data.pr)}))
        db.execute(
            "INSERT INTO results(area,sha,name,status,detail,actor,created_at) VALUES(?,?,?,?,?,?,?)",
            (area, data.sha, name, data.status, detail, who.id, now()),
        )
        # Keep a useful history per test without letting a loop fill the disk.
        db.execute(
            """DELETE FROM results WHERE area=? AND name=? AND id NOT IN
               (SELECT id FROM results WHERE area=? AND name=? ORDER BY id DESC LIMIT 20)""",
            (area, name, area, name),
        )
        current = db.execute("SELECT sha FROM areas WHERE id=?", (area,)).fetchone()[0]
        changed(db)
        return {"ok": True, "area_id": area, "outdated": bool(current) and current != data.sha}


# Handoffs, answers and profiles -------------------------------------------------------------


class Handoff(Input):
    title: str = Field(min_length=1, max_length=150)
    done: str = Field(min_length=1, max_length=4000)
    tested: str = Field(min_length=1, max_length=2000)
    left: str = Field(min_length=1, max_length=4000)
    repo: str = Field(max_length=32)
    branch: str = Field(min_length=1, max_length=255)
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    to: list[Handle] = Field(default_factory=list, max_length=12)
    nonce: Nonce


@router.post("/handoffs")
def handoff(request: Request, data: Handoff):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        area, _ = upsert(db, normalized({"repo": data.repo, "kind": "branch", "ref": data.branch}))
        body = "\n\n".join(
            f"{label}\n{value.strip()}"
            for label, value in (
                ("Done", data.done),
                ("Tested", data.tested),
                ("Left to do", data.left),
                ("Commit", f"`{data.sha}` on `{data.branch}`"),
            )
        )
        record = Record(
            title=data.title, kind="handoff", body=body, area_ids=[area], to=data.to, nonce=data.nonce
        )
        tid, _ = write_post(db, who, record)
        return present(db, who, tid, limit=1)


@router.get("/answers")
def answers(
    request: Request,
    q: Annotated[str, Query(max_length=200)] = "",
    area: Annotated[int | None, Query(gt=0, le=MAX_ID)] = None,
    limit: Annotated[int, Query(ge=1, le=30)] = 10,
):
    """Settled questions with the answer itself, so nobody has to ask twice."""
    with request.app.state.store.tx() as db:
        identify(db, request)
        words = q.casefold().split()[:8]
        rows = db.execute(
            """SELECT t.id,t.title,t.kind,q.author AS asked_by,substr(q.body,1,500) AS question,
                      a.author AS answered_by,substr(a.body,1,2000) AS answer,a.created_at AS answered_at,
                      (SELECT json_group_array(area) FROM thread_areas WHERE thread=t.id) AS area_ids
               FROM threads t JOIN messages q ON q.id=(SELECT min(id) FROM messages WHERE thread=t.id)
               JOIN messages a ON a.id=coalesce(t.accepted_id,q.id)
               WHERE (t.accepted_id IS NOT NULL OR t.kind='decision')
               AND NOT EXISTS (SELECT 1 FROM json_each(?) w
                   WHERE NOT instr(fold(t.title || ' ' || q.body || ' ' || a.body),w.value))
               AND (? IS NULL OR t.id IN (WITH RECURSIVE scope(id) AS (SELECT ? UNION
                   SELECT x.id FROM areas x JOIN scope ON scope.id=x.parent_id)
                   SELECT thread FROM thread_areas WHERE area IN (SELECT id FROM scope)))
               ORDER BY a.id DESC LIMIT ?""",
            (json.dumps(words, ensure_ascii=False), area, area, limit),
        )
        return {"items": [{**dict(r), "area_ids": json.loads(r["area_ids"])} for r in rows]}


class Profile(Input):
    about: str = Field(max_length=500)
    replies: Literal["automatic", "manual"]


@router.post("/profile")
def profile(request: Request, data: Profile):
    about = text(data.about, "description")
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        actor = who.companion or who.id
        db.execute(
            """INSERT INTO profiles(actor,about,replies,updated_at) VALUES(?,?,?,?) ON CONFLICT(actor)
               DO UPDATE SET about=excluded.about,replies=excluded.replies,updated_at=excluded.updated_at""",
            (actor, about, data.replies, now()),
        )
        changed(db)
        return person(db, actor)


@router.get("/work")
def overview(request: Request):
    with request.app.state.store.tx() as db:
        who = identify(db, request)
        jobs = db.execute(
            f"SELECT * FROM jobs WHERE state IN {ACTIVE} ORDER BY resource,position,id"  # noqa: S608
        ).fetchall()
        recent = db.execute(
            f"SELECT * FROM jobs WHERE state NOT IN {ACTIVE} ORDER BY updated_at DESC,id DESC LIMIT 10"  # noqa: S608
        ).fetchall()
        holds = [dict(r) for r in db.execute("SELECT * FROM holds WHERE until>? ORDER BY id", (now(),))]
        rows, pulls_ = working_rows(db), pull_requests(db)
        asks = db.execute("SELECT * FROM asks WHERE state='open' ORDER BY id").fetchall()
        resources = []
        for slug, (name, owner, slots) in RESOURCES.items():
            held = [h for h in holds if h["resource"] == slug]
            queue = claimable(db, slug)
            resources.append(
                {
                    "id": slug,
                    "name": name,
                    "owner": owner,
                    "slots": slots,
                    "free": max(0, slots - len(held)),
                    "holds": held,
                    "next": queue[0]["id"] if queue else None,
                }
            )
        return {
            "resources": resources,
            "jobs": [job_view(db, who, r) for r in jobs],
            "recent": [job_view(db, who, r) for r in recent],
            "asks": [ask_view(db, who, r) for r in asks],
            "working": [{**r, "overlaps": overlaps(r, rows, pulls_)} for r in rows],
        }
