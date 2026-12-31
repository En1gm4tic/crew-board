"""Stable, repo-scoped conversation contexts independent of the hosting provider."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field, ValidationError

from .common import Input, Problem, require, shareable
from .config import REPOS
from .identity import identify
from .store import audit, changed, now
from .views import area_detail

router = APIRouter()

# Source priority, stored in areas.managed. A repo root records whether we
# have ever seen a complete listing, even when the last branch is retired.
MANUAL, HINT, VERIFIED = 0, 1, 2


class Link(Input):
    repo: str = Field(max_length=32)
    kind: Literal["branch", "pr", "merge", "issue"]
    ref: str = Field(min_length=1, max_length=512)
    title: str = Field(default="", max_length=300)
    branch: str = Field(default="", max_length=512)
    pr: int | None = None
    base: str = Field(default="", max_length=512)


def normalized(fields):
    from sync.model import AreaInput

    try:
        return AreaInput.model_validate(fields)
    except ValidationError:
        raise Problem(
            422, "invalid_context", "Check the repository, branch, PR number or full merge SHA."
        ) from None


def default_title(item):
    return {
        "branch": item.ref,
        "pr": "PR #" + item.ref,
        "merge": "Merge " + item.ref[:9],
        "issue": "Issue #" + item.ref,
    }[item.kind]


def parent_for(db, item):
    if item.kind == "merge" and item.pr:
        parent = normalized(
            {"repo": item.repo, "kind": "pr", "ref": str(item.pr), "branch": item.branch}
        )
        return upsert(db, parent)[0]
    if item.kind != "branch" and item.branch:
        parent = normalized({"repo": item.repo, "kind": "branch", "ref": item.branch})
        return upsert(db, parent)[0]
    return db.execute("SELECT id FROM areas WHERE repo=? AND kind='repo'", (item.repo,)).fetchone()[0]


def upsert(db, item, *, source=MANUAL):
    manual_link = source == MANUAL
    row = db.execute(
        "SELECT * FROM areas WHERE repo=? AND kind=? AND ref=?", (item.repo, item.kind, item.ref)
    ).fetchone()
    if row and source == HINT and row["managed"] == VERIFIED:
        # Cached refs can be arbitrarily old and merge subjects are guesses.
        # Don't even materialize bogus parents for an already verified link.
        return row["id"], False
    if row and source == MANUAL:
        # A link may arrive before we know its containing branch or PR. Add missing
        # parents, but never move an established link or edit a verified import.
        if row["managed"] == VERIFIED or not (
            (item.branch and not row["branch"]) or (item.pr and not row["pr"])
        ):
            return row["id"], False
        item = normalized(
            {
                **{k: row[k] for k in item.model_dump()},
                "branch": row["branch"] or item.branch,
                "pr": row["pr"] or item.pr,
            }
        )
        source = row["managed"]
    elif row:
        # Neither importer supplies prose. A later label should never displace
        # a hand-written one, and unknown links must not detach a discussion.
        values = item.model_dump()
        # A label we generated can be replaced. One a person wrote cannot.
        if row["title"] != default_title(item) or not values["title"]:
            values["title"] = row["title"]
        for field in ("branch", "base", "pr"):
            if not values[field] or (source == HINT and row[field]):
                values[field] = row[field]
        if source == HINT:
            if row["branch"] and item.branch and row["branch"] != item.branch:
                values["pr"] = row["pr"]
            if row["pr"] and item.pr and row["pr"] != item.pr:
                values["branch"] = row["branch"]
            if row["updated_at"] > item.updated_at:
                return row["id"], False
            for field in ("sha", "state"):
                values[field] = values[field] or row[field]
        item = normalized(values)
    shareable(item.title, item.branch, item.base, item.ref)
    # Check the effective branch, including one retained from an older link.
    # A branchless PR can gain that branch only if it isn't verified.
    if source != VERIFIED and item.kind == "merge" and item.pr and item.branch:
        parent = db.execute(
            "SELECT branch,managed FROM areas WHERE repo=? AND kind='pr' AND ref=?",
            (item.repo, str(item.pr)),
        ).fetchone()
        if (
            parent
            and parent["branch"] != item.branch
            and (parent["branch"] or parent["managed"] == VERIFIED)
        ):
            if manual_link:
                raise Problem(
                    422,
                    "incompatible_parent",
                    "That PR does not match the source branch. Check both references.",
                )
            if row:
                return row["id"], False
            item = item.model_copy(update={"pr": None})
    values = item.model_dump()
    values["parent_id"] = parent_for(db, item)
    values["managed"] = source
    values["url"] = item.url
    if not values["title"]:
        values["title"] = default_title(item)
    if row is None:
        rowid = db.execute(
            """INSERT INTO areas(repo,kind,ref,title,state,branch,pr,base,sha,updated_at,url,parent_id,managed)
            VALUES(:repo,:kind,:ref,:title,:state,:branch,:pr,:base,:sha,:updated_at,:url,:parent_id,:managed)""",
            values,
        ).lastrowid
        return rowid, True
    if not any(row[k] != v for k, v in values.items()):
        return row["id"], False
    db.execute(
        """UPDATE areas SET title=:title,state=:state,branch=:branch,pr=:pr,base=:base,sha=:sha,
               updated_at=:updated_at,url=:url,parent_id=:parent_id,managed=:managed WHERE id=:id""",
        {**values, "id": row["id"]},
    )
    return row["id"], True


@router.post("/areas")
def create(request: Request, data: Link):
    with request.app.state.store.tx(write=True) as db:
        who = identify(db, request)
        item = normalized(data.model_dump())
        area, created = upsert(db, item)
        if created:
            changed(db)
        return area_detail(db, who.id, area)


class Import(Input):
    repo: str = Field(max_length=32)
    areas: list[dict] = Field(max_length=4000)
    complete_branches: bool
    complete_issues: bool = False
    status: list[dict] = Field(default_factory=list, max_length=300)


@router.post("/sync")
def refresh(request: Request, data: Import):
    from .github import Status, import_status

    try:
        status = [Status.model_validate(row) for row in data.status]
    except ValidationError:
        raise Problem(422, "invalid_status", "Check the pull request status rows.") from None
    store = request.app.state.store
    with store.tx() as db:
        identify(db, request, sync=True)
    require(data.repo in REPOS, 422, "unknown_repo", "Choose one of the configured repositories.")
    items = [normalized(row) for row in data.areas]
    require(
        all(x.repo == data.repo for x in items) and len({(x.kind, x.ref) for x in items}) == len(items),
        422,
        "mixed_or_duplicate",
        "Use distinct references from a single repository.",
    )
    # Process parents before children, regardless of network result ordering.
    priority = {"branch": 0, "pr": 1, "merge": 2, "issue": 3}
    items.sort(key=lambda x: priority[x.kind])
    branches = {x.ref for x in items if x.kind == "branch"}
    require(
        not data.complete_branches or bool(branches),
        422,
        "no_branch_list",
        "A complete refresh must include the repository's branch list.",
    )
    with store.tx(write=True) as db:
        identify(db, request, sync=True)
        full = data.complete_branches
        verified = (
            db.execute(
                "SELECT managed FROM areas WHERE repo=? AND kind='repo'", (data.repo,)
            ).fetchone()[0]
            == VERIFIED
        )
        # Once this repo has an authoritative branch list, do not advertise
        # cached-only branches as live. Historical PR/merge stubs are still useful.
        source = VERIFIED if full else HINT
        nchanged = sum(
            upsert(db, item, source=source)[1]
            for item in items
            if full or not verified or item.kind != "branch"
        )
        if full:
            db.execute("UPDATE areas SET managed=? WHERE repo=? AND kind='repo'", (VERIFIED, data.repo))
            existing = db.execute(
                """SELECT id,ref FROM areas WHERE repo=? AND kind='branch'
                                  AND managed>0 AND state!='deleted'""",
                (data.repo,),
            ).fetchall()
            removed = [(VERIFIED, row["id"]) for row in existing if row["ref"] not in branches]
            db.executemany("UPDATE areas SET state='deleted',managed=? WHERE id=?", removed)
            nchanged += len(removed)
        if data.complete_issues:
            open_issues = {x.ref for x in items if x.kind == "issue"}
            known = db.execute(
                "SELECT id,ref FROM areas WHERE repo=? AND kind='issue' AND managed>0 AND state='open'",
                (data.repo,),
            ).fetchall()
            closed = [(row["id"],) for row in known if row["ref"] not in open_issues]
            db.executemany("UPDATE areas SET state='closed' WHERE id=?", closed)
            nchanged += len(closed)
        nchanged += import_status(db, data.repo, status)
        if items and (full or not verified):
            db.execute("UPDATE repositories SET last_sync=? WHERE id=?", (now(), data.repo))
        if nchanged:
            audit(db, "sync", "refresh", data.repo)
            changed(db)
        return {"ok": True, "received": len(items), "changed": nchanged}
