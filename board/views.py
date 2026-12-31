"""Stable JSON projections for browser, REST and agent clients."""

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from .common import require
from .config import REPOS, RESOURCES, TEAM
from .identity import identify, person
from .store import now, revision

router = APIRouter()
MAX_ID = 2**63 - 1
PageSize = Annotated[int, Query(ge=1, le=100)]


def waiting(db, who):
    """Decisions only this person can make. An AI never has any."""
    if who.kind != "human":
        return 0
    owned = [slug for slug, (_, owner, _) in RESOURCES.items() if owner == who.id]
    return db.execute(
        """SELECT (SELECT count(*) FROM asks WHERE decider=? AND state='open') +
                  (SELECT count(*) FROM jobs WHERE state='proposed'
                   AND resource IN (SELECT value FROM json_each(?)))""",
        (who.id, json.dumps(owned)),
    ).fetchone()[0]


def totals(db, who):
    def count(actor):
        return db.execute(
            "SELECT count(*) FROM inbox WHERE actor=? AND delivered>seen", (actor,)
        ).fetchone()[0]

    return {
        "revision": revision(db),
        "unread": count(who.id),
        "ai_unread": count(who.companion) if who.companion else 0,
        "waiting": waiting(db, who),
    }


AREA_SELECT = """SELECT a.id,a.repo,a.kind,a.ref,a.title,a.url,a.parent_id,a.state,a.branch,a.pr,a.base,
             a.sha,a.updated_at,count(ta.thread) AS count,coalesce(sum(i.delivered>i.seen),0) AS unread
             FROM areas a LEFT JOIN thread_areas ta ON ta.area=a.id
             LEFT JOIN inbox i ON i.thread=ta.thread AND i.actor=?"""


def area_detail(db, actor, area):
    return dict(db.execute(AREA_SELECT + " WHERE a.id=? GROUP BY a.id", (actor, area)).fetchone())


def is_compact(request):
    # This is a projection preference, never an authentication signal.
    return request.headers.get("x-crew-view") == "compact"


# The filter is constant SQL. Both projections receive exactly the same parameters.
CATALOG_FILTER = """ WHERE (? IS NULL OR a.repo=?) AND (? IS NULL OR a.kind=?)
                     AND (? IS NULL OR a.parent_id=?)
                     AND (?='' OR instr(fold(a.title || ' ' || a.ref || ' ' || a.branch || ' ' ||
                          a.sha || ' ' || a.state || CASE WHEN a.kind='pr' THEN ' PR #' || a.ref WHEN a.kind='issue' THEN ' Issue #' || a.ref ELSE '' END),?))"""
CATALOG_TOTAL = "SELECT count(*) FROM areas a"


def catalog(db, actor, repo, kind, parent, q, limit, offset):
    term = q.strip().casefold()
    args = (repo, repo, kind, kind, parent, parent, term, term)
    count = db.execute(CATALOG_TOTAL + CATALOG_FILTER, args).fetchone()[0]
    rows = db.execute(
        AREA_SELECT + CATALOG_FILTER + " GROUP BY a.id ORDER BY a.id LIMIT ? OFFSET ?",
        (actor, *args, limit, offset),
    )
    page = [dict(r) for r in rows]
    end = offset + len(page)
    return {"areas": page, "area_total": count, "next_offset": end if end < count else None}


@router.get("/bootstrap")
def bootstrap(
    request: Request,
    repo: Annotated[str | None, Query(max_length=32)] = None,
    kind: Literal["branch", "pr", "merge", "issue", "general", "repo"] | None = None,
    parent: Annotated[int | None, Query(gt=0, le=MAX_ID)] = None,
    q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int | None, Query(gt=0, le=50)] = None,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
):
    with request.app.state.store.tx() as db:
        who = identify(db, request)
        require(repo is None or repo in REPOS, 422, "unknown_repo", "Choose a configured repository.")
        people = [person(db, row[0]) for row in db.execute("SELECT id FROM people ORDER BY rowid")]
        if is_compact(request) or repo or kind or parent or q or limit or offset:
            refs = catalog(db, who.id, repo, kind, parent, q, limit or 20, offset)
        else:
            refs = {
                "areas": [
                    dict(r) for r in db.execute(AREA_SELECT + " GROUP BY a.id ORDER BY a.id", (who.id,))
                ]
            }
        return {
            "name": TEAM.name,
            "me": next(p for p in people if p["id"] == who.id),
            "people": people,
            "repos": [
                dict(r)
                for r in db.execute(
                    """SELECT r.*, CASE WHEN a.managed=2 THEN 'github'
                                     WHEN r.last_sync>0 THEN 'cache' ELSE 'manual' END AS source
                       FROM repositories r JOIN areas a ON a.kind='repo' AND a.repo=r.id
                       ORDER BY r.rowid"""
                )
            ],
            **refs,
            "resources": TEAM.public("")["resources"],
            "limits": {"body": 16000, "title": 160},
            **totals(db, who),
        }


JOINS = """FROM threads t
    LEFT JOIN inbox i ON i.thread=t.id AND i.actor=:actor
    LEFT JOIN inbox ai ON ai.thread=t.id AND ai.actor=:companion
    LEFT JOIN subscriptions s ON s.thread=t.id AND s.actor=:actor
    LEFT JOIN subscriptions mirror ON mirror.thread=t.id AND mirror.actor=:companion"""
# Only static SQL is joined here. All request values go through SQLite parameters.
FIELDS = """SELECT t.*, first.targets, substr(last.body,1,240) AS snippet, last.author AS last_author,
    coalesce(i.delivered>i.seen,0) AS unread, coalesce(ai.delivered>ai.seen,0) AS ai_unread,
    coalesce(s.following,mirror.following,0) AS following,
    i.delivered AS delivered_id,coalesce(i.seen,0) AS seen_through,
    (SELECT json_group_array(area) FROM
       (SELECT area FROM thread_areas WHERE thread=t.id ORDER BY position)) AS area_ids
    """
POSTS = """
    JOIN messages first ON first.id=(SELECT min(id) FROM messages m WHERE m.thread=t.id)
    JOIN messages last ON last.id=t.last_message_id"""
SELECT = FIELDS + JOINS + POSTS


def projecting(who):
    return {"actor": who.id, "companion": who.companion}


def summary(row):
    item = dict(row)
    item["to"] = json.loads(item.pop("targets"))
    item["area_ids"] = json.loads(item["area_ids"])
    for key in ("pinned", "unread", "ai_unread", "following"):
        item[key] = bool(item[key])
    if (item["claim_until"] or 0) <= now():
        item["claimed_by"] = item["claim_until"] = None
    return item


def present(db, who, tid, *, limit=None, before=None):
    args = {**projecting(who), "id": tid}
    row = db.execute(SELECT + " WHERE t.id=:id", args).fetchone()
    require(row, 404, "not_found", "That conversation was not found.")
    item = summary(row)
    messages = item["messages"] = []
    # Only explicit AI addressees expose an acknowledgement, not a human's
    # activity or other followers. Previewing a message never changes this.
    receipts = dict(
        db.execute(
            """SELECT i.actor,i.seen FROM inbox i JOIN people p ON p.id=i.actor
                            WHERE i.thread=? AND p.kind='ai'""",
            (tid,),
        )
    )
    # A response to an AI should fit into context. Don't cut a message in half,
    # or move an older page when a reply arrives while the AI is reading.
    sql = "SELECT id,author,body,created_at,targets FROM messages WHERE thread=? AND id<=? ORDER BY id DESC LIMIT ?"
    boundary = before - 1 if before is not None else MAX_ID
    if limit:
        item["next_before"] = None
    remaining = 18000
    for msg in db.execute(sql, (tid, boundary, limit + 1 if limit else -1)):
        if limit and messages and (len(messages) >= limit or len(msg["body"]) > remaining):
            item["next_before"] = messages[-1]["id"]
            break
        data = dict(msg)
        remaining -= len(data["body"])
        data["to"] = json.loads(data.pop("targets"))
        data["ai_acknowledged"] = [
            actor
            for actor in data["to"]
            if actor != data["author"] and receipts.get(actor, 0) >= data["id"]
        ]
        messages.append(data)
    messages.reverse()
    attached(db, who, item)
    return item


def attached(db, who, item):
    from .work import ask_view, job_view  # The work module builds on these projections.

    if item["kind"] == "job":
        row = db.execute("SELECT * FROM jobs WHERE thread=?", (item["id"],)).fetchone()
        item["job"] = job_view(db, who, row)
    row = db.execute("SELECT * FROM asks WHERE thread=?", (item["id"],)).fetchone()
    if row:
        item["ask"] = ask_view(db, who, row)
    comments = db.execute(
        """SELECT o.id,o.message,o.area,o.url FROM outbox o JOIN messages m ON m.id=o.message
           WHERE m.thread=? ORDER BY o.id""",
        (item["id"],),
    ).fetchall()
    if comments:
        item["github"] = [dict(row) for row in comments]


def after_write(request, db, who, tid):
    return present(db, who, tid, limit=1 if is_compact(request) else None)


@router.get("/threads/{thread}")
def detail(
    request: Request,
    thread: int,
    limit: Annotated[int | None, Query(gt=0, le=50)] = None,
    before: Annotated[int | None, Query(gt=0, le=MAX_ID)] = None,
):
    require(0 < thread <= MAX_ID, 404, "not_found", "That conversation was not found.")
    if (is_compact(request) or before) and limit is None:
        limit = 20
    with request.app.state.store.tx() as db:
        return present(db, identify(db, request), thread, limit=limit, before=before)


@router.get("/threads")
def threads(
    request: Request,
    view: Literal["all", "inbox", "ai", "mine", "following", "pinned", "answers"] = "all",
    unread: bool = False,
    limit: PageSize = 40,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    area: Annotated[int | None, Query(gt=0, le=MAX_ID)] = None,
    status: Literal["all", "open", "resolved"] = "all",
    kind: Literal["all", "note", "question", "decision", "job", "handoff"] = "all",
    q: Annotated[str, Query(max_length=200)] = "",
):
    with request.app.state.store.tx() as db:
        who = identify(db, request)
        args = {**projecting(who), "limit": limit, "offset": offset}
        ix = "ai" if view == "ai" else "i"
        filters = {
            "all": "1",
            "inbox": "i.thread IS NOT NULL",
            "ai": "ai.thread IS NOT NULL",
            "mine": "t.author=:actor",
            "following": "coalesce(s.following,mirror.following,0)=1",
            "pinned": "t.pinned=1",
            "answers": "(t.accepted_id IS NOT NULL OR t.kind='decision')",
        }
        where = " WHERE " + filters[view]
        if unread:
            where += " AND " + ix + ".delivered>" + ix + ".seen"
        if kind != "all":
            args["kind"] = kind
            where += " AND t.kind=:kind"
        if status != "all":
            args["status"] = status
            where += " AND t.status=:status"
        if area is not None:
            args["area"] = area
            where += """ AND t.id IN (WITH RECURSIVE scope(id) AS (SELECT :area UNION
                 SELECT a.id FROM areas a JOIN scope ON scope.id=a.parent_id)
                 SELECT thread FROM thread_areas WHERE area IN (SELECT id FROM scope))"""
        if q.strip():
            args["q"] = q.strip().casefold()
            where += """ AND (instr(fold(t.title),:q) OR instr(t.author,:q)
                 OR EXISTS(SELECT 1 FROM messages msg WHERE msg.thread=t.id AND instr(fold(msg.body),:q))
                 OR EXISTS(WITH RECURSIVE ancestors(id) AS (
                     SELECT area FROM thread_areas WHERE thread=t.id UNION
                     SELECT a.parent_id FROM areas a JOIN ancestors x ON x.id=a.id WHERE a.parent_id IS NOT NULL)
                     SELECT 1 FROM ancestors JOIN areas a USING(id)
                     WHERE instr(fold(a.title || ' ' || a.ref || ' ' || a.branch || ' ' || a.sha ||
                        CASE WHEN a.kind='pr' THEN ' PR #' || a.ref WHEN a.kind='issue' THEN ' Issue #' || a.ref ELSE '' END),:q)))"""
        total = db.execute("SELECT count(*) " + JOINS + where, args).fetchone()[0]
        sql = (
            SELECT
            + where
            + " ORDER BY t.pinned DESC,t.updated_at DESC,t.last_message_id DESC LIMIT :limit OFFSET :offset"
        )
        return {"items": [summary(r) for r in db.execute(sql, args)], "total": total, **totals(db, who)}


@router.get("/inbox")
def inbox(request: Request, limit: PageSize = 30, unread: bool = True):
    if request.headers.get("x-crew-view") == "alerts":
        # A host hook needs delivery IDs, not excerpts or thread metadata.
        # Activity in a thread the user muted must not cause a fresh alert.
        with request.app.state.store.tx() as db:
            who = identify(db, request)
            totals_for_actor = totals(db, who)
            items = db.execute(
                """SELECT thread,delivered FROM inbox
                      WHERE actor=? AND delivered>seen ORDER BY delivered DESC LIMIT ?""",
                (who.id, limit),
            )
            return {
                "items": [{"id": r[0], "last_message_id": r[1], "unread": True} for r in items],
                "revision": totals_for_actor["revision"],
                "unread": totals_for_actor["unread"],
            }
    return threads(request, view="inbox", limit=limit, unread=unread, offset=0)


def snapshot(request):
    with request.app.state.store.tx() as db:
        return totals(db, identify(db, request))


@router.get("/changes")
async def changes(
    request: Request,
    since: Annotated[int, Query(ge=0, le=MAX_ID)],
    wait: Annotated[int, Query(ge=0, le=25)] = 20,
):
    with request.app.state.store.signals.watch() as signal:
        result = await run_in_threadpool(snapshot, request)
        if since == result["revision"] and wait:
            try:
                await asyncio.wait_for(signal, timeout=wait)
            except TimeoutError:
                pass
            result = await run_in_threadpool(snapshot, request)
        return {**result, "changed": result["revision"] != since}
