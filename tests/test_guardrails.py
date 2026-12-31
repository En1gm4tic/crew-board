"""Reliability fixes crossing browser tabs, claims, devices and changes of context."""

import uuid

from conftest import API, get, post, send

from board.config import DAY
from board.identity import mint


def action(client, t, op, **fields):
    return post(client, f"/threads/{t['id']}/action", action=op, version=t["version"], **fields)


def test_stale_tab_cannot_send_a_different_persons_message(team):
    sam = team.seat("sam")
    body = {
        "kind": "note",
        "title": "Shared machine",
        "body": "Wrong seat!",
        "nonce": str(uuid.uuid4()),
    }
    res = sam.post(API + "/threads", headers={"X-Crew-Seat": "riley"}, json=body)
    assert res.status_code == 401 and res.json()["error"] == "seat_changed"
    assert get(sam, "/threads")["total"] == 0
    assert (
        sam.post(API + "/threads", headers={"X-Crew-Seat": "sam"}, json=body).json()["author"] == "sam"
    )


def test_person_can_renew_own_claim_but_second_ai_cannot_steal_it(team):
    owner = team.owner
    t = send(team.seat("sam"), to=["atlas"])
    claimed = action(owner, t, "claim")
    renewed = action(owner, claimed, "claim")
    assert renewed["claim_until"] >= claimed["claim_until"] and renewed["claimed_by"] == "alex"
    free = action(owner, renewed, "release")
    agent = team.agent(owner)
    same_identity = team.agent(owner)
    held = action(agent, free, "claim")
    # No client can use an ordinary claim to overwrite another active agent session.
    action(same_identity, held, "claim", status=409)
    assert action(owner, held, "release")["claimed_by"] is None


def test_disabled_responders_do_not_block_team(team):
    person = team.seat("sam")
    ai = team.agent(person)
    t = send(team.owner, to=["sam-ai"])
    claimed = action(ai, t, "claim")
    post(team.owner, "/admin/seat", id="sam", action="disable")
    later = get(team.owner, f"/threads/{t['id']}")
    assert later["claimed_by"] is None and later["version"] > claimed["version"]


def test_sync_does_not_erase_user_title_or_existing_parent(team):
    with team.app.state.store.tx(write=True) as db:
        raw, _ = mint(db, "alex", "sync", "Isolated refresh", DAY)
    publisher = team.client(raw)
    row = {"repo": "app", "kind": "pr", "ref": "21"}
    initial = post(team.owner, "/areas", **row, branch="feat/upload", title="Upload QA")
    post(publisher, "/sync", repo="app", areas=[dict(row, state="merged")], complete_branches=False)
    result = post(team.owner, "/areas", **row)
    assert result["state"] == "merged" and result["title"] == initial["title"]
    assert result["parent_id"] == initial["parent_id"] and result["branch"] == "feat/upload"
    post(
        publisher,
        "/sync",
        repo="app",
        areas=[dict(row, state="merged", branch="feat/new")],
        complete_branches=False,
    )
    # A local guess cannot override a human link. A verified update can.
    assert post(team.owner, "/areas", **row)["branch"] == "feat/upload"
    post(
        publisher,
        "/sync",
        repo="app",
        areas=[
            {"repo": "app", "kind": "branch", "ref": "feat/new", "state": "active"},
            dict(row, state="merged", branch="feat/new"),
        ],
        complete_branches=True,
    )
    assert post(team.owner, "/areas", **row)["branch"] == "feat/new"


def test_dependent_insert_preserves_repeated_import_identity(team):
    a = post(
        team.owner, "/areas", repo="app", kind="pr", ref="13", branch="feat/upload", title="Uploads"
    )
    merge = post(team.owner, "/areas", repo="app", kind="merge", ref="a" * 40, pr=13)
    assert merge["parent_id"] == a["id"]
    assert get(team.owner, "/bootstrap")["areas"][-2]["title"] == "Uploads"


def test_person_notified_by_ai_followup_can_silence_context_but_not_direct_ping(team):
    question = send(team.seat("riley"), to=["atlas"])
    tid = question["id"]
    thread = f"/threads/{tid}"
    ack = team.owner
    post(ack, thread + "/read", through=question["last_message_id"])
    action(ack, question, "unfollow")
    send(team.seat("sam"), thread + "/replies", body="Some background")
    assert get(ack, "/inbox")["unread"] == 0
    assert get(ack, "/bootstrap")["ai_unread"] == 1
    send(team.agent(team.owner), thread + "/replies", body="@Alex please weigh in")
    assert get(ack, "/inbox")["unread"] == 1


def test_only_a_targeted_ai_can_acknowledge_its_own_delivery(team):
    sam = team.seat("sam")
    bot = team.agent(team.owner)
    second = team.agent(sam)
    t = send(sam, body="@atlas and @sam-ai can you check these?", to=["alex"])
    path = f"/threads/{t['id']}"
    post(team.owner, path + "/read", through=t["last_message_id"])
    assert get(sam, path)["messages"][0]["ai_acknowledged"] == []
    post(bot, path + "/read", through=t["last_message_id"])
    later = send(sam, path + "/replies", body="Anything else @Atlas?")
    assert [m["ai_acknowledged"] for m in later["messages"]] == [["atlas"], []]
    post(second, path + "/read", through=later["last_message_id"])
    current = get(team.owner, path)["messages"]
    assert current[0]["ai_acknowledged"] == ["atlas", "sam-ai"]
    assert (
        current[1]["ai_acknowledged"] == []
    )  # no read receipts for followers, humans or other accounts
