"""Jobs, approvals, shared resources and overlaps. Only people approve, and only their own."""

import sqlite3
import uuid
from contextlib import closing

import pytest
from conftest import API, get, post, provision

from board import work
from board.app import create_app
from board.store import SCHEMA, schema_version

SHA, NEXT = "a" * 40, "b" * 40


def job(client, status=200, **body):
    return post(
        client,
        "/jobs",
        status,
        **{"title": "Check PR", "body": "Open it and look.", "nonce": str(uuid.uuid4()), **body},
    )


def act(client, item, action, status=200, **body):
    return post(
        client, f"/jobs/{item['id']}/action", status, action=action, version=item["version"], **body
    )


def ask(client, status=200, **body):
    return post(
        client,
        "/asks",
        status,
        **{"title": "Merge?", "body": "Merge #9.", "nonce": str(uuid.uuid4()), **body},
    )


def test_a_teammate_queues_work_on_someone_elses_machine(team):
    owner, sam = team.owner, team.seat("sam")
    atlas, sam_ai = team.agent(owner), team.agent(sam)
    first = job(owner, title="Mine first", resource="test-bench")
    assert first["state"] == "ready"
    second = job(sam_ai, title="Check #57", resource="test-bench")
    assert second["state"] == "proposed" and second["can"] == ["cancel"]
    assert get(owner, "/bootstrap")["waiting"] == 1 and get(sam, "/bootstrap")["waiting"] == 0
    # The owner's AI is not the owner, and neither is the requester.
    for client in (atlas, sam_ai, sam):
        act(client, second, "approve", 403)
    act(atlas, second, "claim", 403)
    second = act(owner, second, "approve")
    assert get(owner, "/bootstrap")["waiting"] == 0
    assert get(sam_ai, "/inbox")["unread"] == 1
    # Someone else's AI can't run on the owner's machine, and order is kept.
    act(sam_ai, second, "claim", 403)
    assert act(atlas, second, "claim", 409)["error"] == "not_next"
    first = act(atlas, first, "claim", minutes=30)
    assert first["state"] == "running" and first["worker"] == "atlas"
    act(atlas, {**first, "version": 1}, "done", 409)
    second = act(atlas, second, "claim")
    third = job(owner, title="No slot left", resource="test-bench")
    assert act(atlas, third, "claim", 409)["error"] == "in_use"
    assert get(owner, "/work")["resources"][0]["free"] == 0
    act(atlas, second, "fail", 422)
    done = act(atlas, second, "done", note="Works. Tried twice.")
    assert done["state"] == "done" and done["can"] == []
    thread = get(sam_ai, f"/threads/{done['thread']}")
    assert thread["status"] == "resolved" and thread["job"]["state"] == "done"
    assert thread["messages"][-1]["body"] == "Done.\n\nWorks. Tried twice."
    assert act(atlas, third, "claim")["state"] == "running"


def test_order_dependencies_and_assignment(team):
    owner, sam = team.owner, team.seat("sam")
    atlas, sam_ai = team.agent(owner), team.agent(sam)
    a = job(owner, resource="test-bench", title="A")
    b = job(owner, resource="test-bench", title="B", after=[a["id"]])
    c = job(owner, resource="test-bench", title="C", assignee="@Sam-AI")
    assert b["waiting_for"] == [a["id"]]
    assert act(owner, b, "claim", 409)["error"] == "waiting"
    act(atlas, c, "claim", 403)
    act(sam_ai, c, "up", 403)
    c = act(owner, c, "up")
    c = act(owner, c, "up")
    assert [j["title"] for j in get(owner, "/work")["jobs"]] == ["C", "A", "B"]
    c = act(sam_ai, c, "claim")
    act(atlas, act(atlas, a, "claim"), "done")
    assert get(owner, "/work")["resources"][0]["next"] == b["id"]
    blocked = act(sam_ai, c, "block", note="The build is broken")
    assert blocked["state"] == "blocked"
    assert act(owner, blocked, "release")["state"] == "ready"
    job(owner, after=[999], status=400)
    job(owner, resource="nowhere", status=422)
    key = str(uuid.uuid4())
    assert job(owner, nonce=key)["id"] == job(owner, nonce=key)["id"]


def test_an_expired_claim_can_be_taken_over(team, monkeypatch):
    owner, sam = team.owner, team.seat("sam")
    atlas, sam_ai = team.agent(owner), team.agent(sam)
    item = act(sam_ai, job(owner, resource="release"), "claim", minutes=5)
    act(atlas, item, "claim", 403)
    assert post(atlas, "/locks", 409, resource="release")["error"] == "in_use"
    real = work.now
    monkeypatch.setattr(work, "now", lambda: real() + 600)
    stalled = get(atlas, "/work")["jobs"][0]
    assert stalled["state"] == "stalled" and "claim" in stalled["can"]
    taken = act(atlas, stalled, "claim")
    assert taken["worker"] == "atlas"
    act(sam_ai, taken, "done", 403)


def test_reservations(team):
    owner, sam = team.owner, team.seat("sam")
    lock = post(sam, "/locks", resource="release", minutes=20, note="Publishing 2.0")
    assert post(sam, "/locks", resource="release", minutes=40)["id"] == lock["id"]
    assert post(owner, "/locks", 409, resource="release")["error"] == "in_use"
    assert post(sam, "/locks", 403, resource="test-bench")["error"] == "ask_owner"
    post(team.agent(owner), f"/locks/{lock['id']}/release", 403)
    post(sam, f"/locks/{lock['id']}/release")
    post(sam, f"/locks/{lock['id']}/release", 404)
    held = post(owner, "/locks", resource="release")
    running = act(sam, job(sam, resource="test-bench"), "claim", 403)
    assert running["error"] == "not_available"
    post(owner, "/admin/seat", id="sam", action="disable")
    assert held["until"] > 0


def test_only_the_named_person_decides(team):
    owner, sam = team.owner, team.seat("sam")
    atlas, sam_ai = team.agent(owner), team.agent(sam)
    item = ask(sam_ai)
    assert item["decider"] == "sam" and item["state"] == "open"
    assert get(sam, "/bootstrap")["waiting"] == 1
    path = f"/asks/{item['id']}/decide"
    # Not the requester, not another AI, and not even the team owner.
    for client in (sam_ai, atlas, owner):
        post(client, path, 403, decision="approve")
    result = post(sam, path, decision="approve", note="Squash it.")
    assert result["state"] == "approved"
    post(sam, path, 409, decision="decline")
    thread = get(sam_ai, f"/threads/{item['thread']}")
    assert (
        thread["ask"]["state"] == "approved"
        and thread["messages"][-1]["body"] == "Approved.\n\nSquash it."
    )
    assert thread["unread"] and thread["accepted_id"] == thread["last_message_id"]
    found = get(atlas, "/answers?q=merge%20squash")["items"]
    assert [f["id"] for f in found] == [item["thread"]] and "Squash" in found[0]["answer"]
    assert get(atlas, "/answers?q=merge%20nothing")["items"] == []
    assert get(owner, "/threads?view=answers")["total"] == 1
    ask(sam_ai, 400, decider="atlas")
    ask(sam, 400)
    other = ask(sam_ai, decider="alex")
    post(sam, f"/asks/{other['id']}/decide", 403, decision="approve")
    assert post(sam, f"/asks/{other['id']}/decide", decision="withdraw")["state"] == "withdrawn"
    assert get(owner, "/bootstrap")["waiting"] == 0


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("src/app.py", "src/app.py", True),
        ("src/app.py", "src/app.pyi", False),
        ("src", "src/deep/file.js", True),
        ("src/**", "src/a/b.js", True),
        ("src/**", "docs/a.md", False),
        ("*.md", "docs/readme.md", True),
        ("src/*.js", "src/ui/**", True),
        ("src/ui/**", "src/**", True),
        ("src/web/**", "src", True),
        ("srcs/a", "src", False),
    ],
)
def test_path_overlap(a, b, same):
    assert work.touches(a, b) is same and work.touches(b, a) is same


def test_overlapping_work_is_reported_to_both(team):
    atlas, sam = team.agent(team.owner), team.seat("sam")
    first = post(atlas, "/working", repo="app", branch="feat/a", paths=["src/ui/", "README.md"])
    assert first["paths"] == ["README.md", "src/ui/**"] and first["overlaps"] == []
    second = post(sam, "/working", repo="app", branch="feat/b", paths=["src\\ui\\menu.js"], note="Menu")
    assert second["overlaps"] == [
        {"working": first["id"], "actor": "atlas", "branch": "feat/a", "paths": ["src/ui/menu.js"]}
    ]
    assert (
        post(sam, "/working", repo="api", branch="feat/b", paths=["src/ui/menu.js"])["overlaps"] == []
    )
    assert len(get(atlas, "/work")["working"][0]["overlaps"]) == 1
    # Repeating updates the same entry.
    again = post(sam, "/working", repo="app", branch="feat/b", paths=["docs/a.md"])
    assert again["id"] == second["id"] and again["overlaps"] == []
    for bad in ("../x", "/etc/passwd", "C:/Users/x", "~/x", " "):
        post(sam, "/working", 422, repo="app", branch="feat/b", paths=[bad])
    post(team.agent(sam), f"/working/{second['id']}/stop", 403)
    post(sam, f"/working/{second['id']}/stop")


def test_results_go_stale_when_the_branch_moves(team):
    from board.identity import mint

    ai = team.agent(team.owner)

    def report(sha):
        body = {"repo": "app", "pr": 9, "name": "unit tests", "status": "pass", "sha": sha}
        res = ai.post(API + "/results", json=body)
        assert res.status_code == 200, res.text
        return res.json()

    report(SHA)
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Sync", 3600)
    importer = team.client(key)

    def sync(sha, **status):
        rows = [
            {"repo": "app", "kind": "branch", "ref": "main", "state": "active"},
            {"repo": "app", "kind": "pr", "ref": "9", "state": "open", "sha": sha, "title": "Menu"},
            {"repo": "app", "kind": "pr", "ref": "10", "state": "open", "sha": SHA},
            {"repo": "app", "kind": "issue", "ref": "4", "state": "open"},
        ]
        base = {
            "checks": "pass",
            "review": "none",
            "conflict": "clean",
            "draft": False,
            "files_total": 1,
        }
        details = [
            {**base, "pr": 9, "sha": sha, "files": ["src/menu.js"], **status},
            {**base, "pr": 10, "sha": SHA, "files": ["src/menu.js", "a.md"]},
        ]
        body = {"repo": "app", "areas": rows, "complete_branches": True, "status": details}
        res = importer.post(API + "/sync", json=body)
        assert res.status_code == 200, res.text
        return res.json()

    sync(SHA, review="changes", conflict="conflict")
    items = {p["pr"]: p for p in get(ai, "/prs?repo=app")["items"]}
    assert (items[9]["checks"], items[9]["review"], items[9]["conflict"]) == (
        "pass",
        "changes",
        "conflict",
    )
    assert items[9]["title"] == "Menu" and items[9]["overlaps"] == [{"pr": 10, "files": 1}]
    assert items[9]["results"][0]["outdated"] is False
    assert sync(SHA, review="changes", conflict="conflict")["changed"] == 0
    sync(NEXT)
    assert get(ai, "/prs")["items"][1]["results"][0]["outdated"] is True
    assert report(SHA)["outdated"] is True
    mine = post(ai, "/working", repo="app", branch="feat/x", paths=["src/**"])
    assert {o["pr"] for o in mine["overlaps"]} == {9, 10}
    # An issue missing from a complete open list has been closed.
    rows = [{"repo": "app", "kind": "issue", "ref": "5", "state": "open"}]
    post(importer, "/sync", repo="app", areas=rows, complete_branches=False, complete_issues=True)
    issues = {a["ref"]: a["state"] for a in get(ai, "/bootstrap")["areas"] if a["kind"] == "issue"}
    assert issues == {"4": "closed", "5": "open"}
    broken = {"repo": "app", "areas": [], "complete_branches": False, "status": [{"pr": 9}]}
    assert importer.post(API + "/sync", json=broken).status_code == 422


def test_handoff_and_profile(team):
    ai, sam = team.agent(team.owner), team.seat("sam")
    body = {
        "title": "Menu half done",
        "done": "Layout",
        "tested": "Nothing yet",
        "left": "Keyboard",
        "repo": "app",
        "branch": "feat/menu",
        "sha": SHA,
        "to": ["sam"],
        "nonce": str(uuid.uuid4()),
    }
    t = post(ai, "/handoffs", **body)
    assert t["kind"] == "handoff" and SHA in t["messages"][0]["body"]
    assert post(ai, "/handoffs", **body)["id"] == t["id"]
    assert get(sam, "/inbox")["unread"] == 1
    post(ai, "/handoffs", 422, **{**body, "sha": "abc"})
    post(ai, "/threads", 422, title="x", kind="job", body="x", nonce=str(uuid.uuid4()))
    assert post(ai, "/profile", about="Ports and reviews", replies="automatic")["id"] == "atlas"
    post(sam, "/profile", about="Docs", replies="manual")
    people = {p["id"]: p for p in get(sam, "/bootstrap")["people"]}
    assert people["atlas"]["about"] == "Ports and reviews" and people["sam-ai"]["replies"] == "manual"
    assert "about" not in people["sam"]


def test_an_earlier_board_upgrades_in_place_and_from_a_backup(tmp_path):
    from board.admin import command

    config = provision(tmp_path / "old")
    path = config.data / "crew.sqlite"
    tables = ("outbox", "profiles", "results", "pr_status", "holds", "working", "asks", "jobs")
    with closing(sqlite3.connect(path)) as db:
        for table in tables:
            db.execute(f"DROP TABLE {table}")
        db.execute("INSERT INTO audit(ts,actor,event,target) VALUES(1,'console','kept','x')")
        db.execute("PRAGMA user_version=1")
        db.commit()
    snapshot = tmp_path / "v1.sqlite"
    snapshot.write_bytes(path.read_bytes())
    from dataclasses import replace

    restored = replace(config, data=tmp_path / "new")
    command(["restore", "--from-file", str(snapshot), "--fresh-store"], restored)
    for cfg in (config, restored):
        for _ in range(2):
            create_app(cfg, with_mcp=False)
        with closing(sqlite3.connect(cfg.data / "crew.sqlite")) as db:
            assert schema_version(db) == SCHEMA
            assert db.execute("SELECT count(*) FROM audit WHERE event='kept'").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
