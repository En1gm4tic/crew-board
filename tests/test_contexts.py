from conftest import get, post, send

from board.config import DAY
from board.identity import mint


def test_linked_threads_keep_their_branch_pr_merge_history(team):
    h = team.agent(team.owner)
    general, *roots = get(h, "/bootstrap")["areas"]
    assert general["kind"] == "general" and general["id"] == 1 and len(roots) == 3
    branch = post(h, "/areas", repo="app", kind="branch", ref="feat/invoice")
    pr = post(h, "/areas", repo="app", kind="pr", ref="9", branch="feat/invoice")
    merge = post(h, "/areas", repo="app", kind="merge", ref="a" * 40, pr=9)
    assert pr["parent_id"] == branch["id"] and merge["parent_id"] == pr["id"]
    assert pr["url"] == "https://github.com/acme/app/pull/9"
    assert post(h, "/areas", repo="app", kind="pr", ref="9")["id"] == pr["id"]
    other = post(h, "/areas", repo="api", kind="pr", ref="9")
    assert other["id"] != pr["id"]
    send(h, area_ids=[merge["id"], pr["id"], 4], to=["sam-ai"])
    assert get(h, f"/threads?area={branch['id']}")["total"] == 1
    assert get(h, "/threads?area=2")["total"] == 1
    assert get(h, "/threads?area=4")["total"] == 1
    assert get(h, "/threads?area=1")["total"] == 0
    assert get(h, "/threads?q=feat%2Finvoice")["total"] == 1
    post(h, "/areas", repo="api", kind="pr", ref="10", state="merged", status=422)
    post(h, "/areas", repo="api", kind="pr", ref="0", status=422)
    post(h, "/areas", repo="api", kind="branch", ref="../local", status=422)


def test_sync_key_cannot_read_or_post_and_agent_cannot_sync(team):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Owner import", DAY)
    client = team.client(key)
    ai = team.agent(team.owner)
    get(client, "/bootstrap", status=401)
    send(client, status=401)
    rows = [
        {
            "repo": "api",
            "kind": "pr",
            "ref": "15",
            "title": "Cache read",
            "branch": "fix/cache",
            "base": "main",
        },
        {"repo": "api", "kind": "branch", "ref": "fix/cache", "sha": "b" * 40},
        {"repo": "api", "kind": "merge", "ref": "a" * 40, "pr": 15, "branch": "fix/cache"},
    ]

    def publish(who, data=rows, **kw):
        return post(who, "/sync", repo="api", areas=data, complete_branches=True, **kw)

    publish(ai, status=401)
    publish(team.owner, status=401)
    assert publish(client)["received"] == 3
    assert publish(client)["changed"] == 0
    collection = get(ai, "/bootstrap")["areas"]
    branch = next(a for a in collection if a["kind"] == "branch")
    merge = next(a for a in collection if a["kind"] == "merge")
    send(ai, area_ids=[merge["id"]], to=["riley"])
    assert get(ai, f"/threads?area={branch['id']}")["total"] == 1
    # An otherwise plausible PR-only result is not a valid full listing.
    publish(client, [rows[0], rows[2]], status=422)
    assert (
        next(a for a in get(ai, "/bootstrap")["areas"] if a["id"] == branch["id"])["state"] != "deleted"
    )
    publish(
        client, [rows[0], rows[2], {"repo": "api", "kind": "branch", "ref": "main", "state": "active"}]
    )
    updated = get(ai, "/bootstrap")["areas"]
    assert next(a for a in updated if a["id"] == branch["id"])["state"] == "deleted"
    assert get(ai, f"/threads?area={branch['id']}")["total"] == 1
    publish(client, [dict(rows[0], repo="app")], status=422)
    publish(client, [rows[0], rows[0]], status=422)
    assert len(get(ai, "/bootstrap")["areas"]) == len(updated)
    publish(client)
    assert (
        next(a for a in get(ai, "/bootstrap")["areas"] if a["id"] == branch["id"])["state"] != "deleted"
    )


def test_contexts_can_be_linked_later_without_losing_older_discussions(team):
    h = team.owner
    first = post(h, "/areas", repo="api", kind="pr", ref="15", title="List construction")
    merge = post(h, "/areas", repo="api", kind="merge", ref="f" * 40)
    send(h, area_ids=[merge["id"]], title="What changed here?")
    update = post(h, "/areas", repo="api", kind="merge", ref="f" * 40, branch="perf/lists", pr=15)
    assert update["parent_id"] == first["id"] and update["id"] == merge["id"]
    root = post(h, "/areas", repo="api", kind="branch", ref="perf/lists")
    pr = post(h, "/areas", repo="api", kind="pr", ref="15", branch="different")
    assert pr["branch"] == "perf/lists" and pr["title"] == "List construction"
    assert pr["parent_id"] == root["id"]
    for q in (
        f"area={root['id']}",
        "q=perf%2Flists",
        "q=%2315",
        "q=PR%20%2315",
        "q=List%20construction",
    ):
        assert get(h, "/threads?" + q)["total"] == 1, q


def test_local_history_never_rewrites_verified_parents_or_resurrects_branches(team, monkeypatch):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Import provenance", DAY)
    metadata = team.client(key)
    person = team.owner
    main = {"repo": "app", "kind": "branch", "ref": "main", "state": "active"}
    branch = {**main, "ref": "feat/upload", "sha": "c" * 40}
    pr = {"repo": "app", "kind": "pr", "ref": "81"}
    merge = {"repo": "app", "kind": "merge", "ref": "a" * 40}
    original = post(person, "/areas", **pr, title="Invoice handoff", branch=branch["ref"])
    canonical = {"branch": branch["ref"], "base": "main", "updated_at": 900, "state": "merged"}
    rich = [
        main,
        {**pr, **canonical, "sha": branch["sha"]},
        {**merge, **canonical, "pr": 81, "sha": merge["ref"]},
    ]

    def sync(rows, full):
        return post(metadata, "/sync", repo="app", areas=rows, complete_branches=full)

    def snapshot():
        return get(person, "/bootstrap")

    sync([*rich, branch], True)
    linked = post(person, "/areas", **merge)
    send(person, body="Keep this discussion visible", area_ids=[linked["id"]])
    sync(rich, True)  # the branch is no longer on GitHub
    before = snapshot()
    assert next(a for a in before["areas"] if a["id"] == original["parent_id"])["state"] == "deleted"
    monkeypatch.setattr("board.areas.now", lambda: 1999999999)
    stale = [
        {**branch, "sha": "b" * 40, "updated_at": 10},
        {**pr, "title": "Cached label", "state": "open", "branch": "feat/wrong"},
        {**merge, "state": "merged"},
    ]
    assert sync(stale, False)["changed"] == 0
    assert sync([{**merge, "state": "merged", "pr": 777, "branch": "wrong"}], False)["changed"] == 0
    assert snapshot() == before
    assert get(person, f"/threads?area={original['parent_id']}")["total"] == 1
    assert post(person, "/areas", **pr)["title"] == "Invoice handoff"
    sync([branch, *rich], True)
    assert next(a for a in snapshot()["areas"] if a["id"] == original["parent_id"])["state"] == "active"


def test_a_full_list_supersedes_cached_only_branches_even_if_first_seen_later(team):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Import provenance", DAY)
    publisher = team.client(key)

    def publish(*refs, full=False):
        rows = [{"repo": "api", "kind": "branch", "ref": ref, "state": "active"} for ref in refs]
        return post(publisher, "/sync", repo="api", areas=rows, complete_branches=full)

    publish("main", "once")
    publish("main", full=True)
    publish("once", "missing")
    after = get(team.owner, "/bootstrap")["areas"]
    states = {a["ref"]: a["state"] for a in after if a["kind"] == "branch"}
    assert states["main"] == "active" and states["once"] == "deleted"
    assert states.get("missing") != "active"
    assert publish("once", "missing")["changed"] == 0
    publish("main", "once", "missing", full=True)
    assert all(
        a["state"] == "active" for a in get(team.owner, "/bootstrap")["areas"] if a["kind"] == "branch"
    )


def test_branch_list_discloses_cached_versus_verified_source(team):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Source badge", DAY)
    publisher = team.client(key)

    def sources():
        return {r["id"]: r["source"] for r in get(team.owner, "/bootstrap")["repos"]}

    assert set(sources().values()) == {"manual"}
    item = {"repo": "api", "kind": "branch", "ref": "main", "state": "active"}
    for full, label in [(False, "cache"), (True, "github"), (False, "github")]:
        post(publisher, "/sync", repo="api", areas=[item], complete_branches=full)
        assert sources() == {"api": label, "app": "manual", "server": "manual"}
    post(publisher, "/sync", repo="api", areas=[], complete_branches=True, status=422)
    assert post(team.owner, "/areas", repo="api", kind="branch", ref="main")["state"] == "active"


def test_incompatible_cached_pr_cannot_displace_a_manual_branch(team):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Import provenance", DAY)
    publisher = team.client(key)
    merge = {"repo": "api", "kind": "merge", "ref": "f" * 40}
    saved = post(team.owner, "/areas", **merge, branch="branch-a")
    send(team.owner, area_ids=[saved["id"]])
    rows = [
        {"repo": "api", "kind": "branch", "ref": "branch-b", "state": "active"},
        {"repo": "api", "kind": "pr", "ref": "7", "branch": "branch-b"},
        {"repo": "api", "kind": "pr", "ref": "8", "branch": "branch-a"},
        {"repo": "api", "kind": "pr", "ref": "9"},
    ]
    post(publisher, "/sync", repo="api", areas=rows, complete_branches=True)

    def hint(pr, branch):
        return post(
            publisher,
            "/sync",
            repo="api",
            areas=[{**merge, "branch": branch, "pr": pr}],
            complete_branches=False,
        )

    for pr, branch in [(7, "branch-a"), (7, ""), (9, "branch-a")]:
        hint(pr, branch)
        stored = post(team.owner, "/areas", **merge)
        assert stored["parent_id"] == saved["parent_id"] and stored["pr"] is None
        assert get(team.owner, f"/threads?area={saved['parent_id']}")["total"] == 1
    # A compatible PR may add a level without hiding the discussion under the branch.
    assert hint(8, "branch-a")["changed"] == 1
    assert post(team.owner, "/areas", **merge)["pr"] == 8
    assert get(team.owner, f"/threads?area={saved['parent_id']}")["total"] == 1
    assert hint(8, "branch-a")["changed"] == 0


def test_new_cached_merge_cannot_claim_an_unrelated_pr_parent(team):
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Refresh metadata", DAY)
    publisher = team.client(key)
    merge = {"repo": "api", "kind": "merge", "ref": "a" * 40}
    other_pr = post(team.owner, "/areas", repo="api", kind="pr", ref="13", branch="other")
    post(
        publisher,
        "/sync",
        repo="api",
        complete_branches=False,
        areas=[{**merge, "pr": 13, "branch": "actual"}],
    )
    saved = next(a for a in get(team.owner, "/bootstrap")["areas"] if a["kind"] == "merge")
    assert saved["branch"] == "actual" and saved["pr"] is None
    parent = post(team.owner, "/areas", repo="api", kind="branch", ref="actual")
    assert saved["parent_id"] == parent["id"]
    send(team.owner, area_ids=[saved["id"]])
    assert get(team.owner, f"/threads?area={other_pr['id']}")["total"] == 0
    assert get(team.owner, f"/threads?area={parent['id']}")["total"] == 1


def test_manual_merge_link_reports_conflicting_pr_instead_of_silently_dropping_it(team):
    person = team.owner
    post(person, "/areas", repo="api", kind="pr", ref="22", branch="correct")
    merge = {"repo": "api", "kind": "merge", "ref": "c" * 40, "pr": 22}
    before = get(person, "/bootstrap")["areas"]
    conflict = post(person, "/areas", **merge, branch="different", status=422)
    assert conflict["error"] == "incompatible_parent"
    assert get(person, "/bootstrap")["areas"] == before
    assert post(person, "/areas", **merge, branch="correct")["pr"] == 22
