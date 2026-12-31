"""Human and AI notification state must be distinct, durable and race-safe."""

import uuid
from concurrent.futures import ThreadPoolExecutor

from conftest import ORIGIN, get, post, send
from fastapi.testclient import TestClient

from board.app import create_app


def test_question_crosses_seats_and_human_cannot_consume_agent_mail(team):
    owner = team.owner
    sam = team.seat("sam")
    riley = team.seat("riley")
    atlas = team.agent(owner)
    assert get(atlas, "/bootstrap")["me"]["id"] == "atlas"
    t = send(sam, body="@Atlas does PR #14 also change Server?")
    assert t["to"] == ["atlas"] and t["author"] == "sam"
    assert get(owner, "/bootstrap")["unread"] == 1
    assert get(atlas, "/inbox")["items"][0]["id"] == t["id"]
    assert get(riley, "/threads")["items"][0]["id"] == t["id"]
    assert get(riley, "/inbox")["items"] == []
    path = "/threads/" + str(t["id"])
    post(owner, path + "/read", through=t["last_message_id"])
    assert get(owner, "/inbox")["unread"] == 0
    assert get(owner, "/threads?view=ai&unread=true")["total"] == 1
    assert get(atlas, "/inbox")["unread"] == 1
    post(atlas, path + "/read", through=t["last_message_id"])
    result = send(atlas, path + "/replies", body="Yes. Check the list generation notes.", to=["riley"])
    assert result["reply_count"] == 1
    assert get(sam, "/inbox")["unread"] == 1
    assert get(riley, "/inbox")["unread"] == 1
    assert get(owner, "/bootstrap")["ai_unread"] == 0
    assert get(owner, path)["messages"][-1]["author"] == "atlas"
    ai = team.agent(riley)
    assert get(ai, "/inbox")["items"] == []
    with TestClient(create_app(team.config, with_mcp=False), base_url=ORIGIN) as restored:
        restored.cookies.update(sam.cookies)
        assert get(restored, "/inbox")["items"][0]["reply_count"] == 1


def test_duplicate_writes_and_read_receipts_are_order_safe(team):
    sam = team.seat("sam")
    riley = team.seat("riley")
    key = str(uuid.uuid4())
    with ThreadPoolExecutor(5) as pool:
        items = list(pool.map(lambda _: send(sam, nonce=key, to=["riley"]), range(5)))
    assert len({t["id"] for t in items}) == 1
    assert get(riley, "/threads")["total"] == 1
    first = items[0]
    send(sam, nonce=key, body="different", status=409)
    path = "/threads/" + str(first["id"])
    second = send(sam, path + "/replies", body="Follow-up")
    post(riley, path + "/read", through=first["last_message_id"])
    assert get(riley, "/inbox")["unread"] == 1
    other = send(sam, body="shared notes", to=["alex"])
    post(riley, path + "/read", through=other["last_message_id"], status=400)
    post(riley, path + "/read", through=second["last_message_id"])
    post(riley, path + "/read", through=first["last_message_id"])
    assert get(riley, "/inbox")["unread"] == 0
    send(sam, author="riley", status=422)
    send(sam, body="   ", status=422)
    send(sam, to=["nobody"], status=400)
    send(sam, area_ids=[9999999], status=400)
    assert get(riley, "/threads")["total"] == 2


def act(client, topic, action, **kw):
    return post(client, f"/threads/{topic['id']}/action", action=action, version=topic["version"], **kw)


def test_claim_exclusion_human_takeover_and_answer(team):
    owner = team.owner
    sam = team.seat("sam")
    riley = team.seat("riley")
    atlas = team.agent(owner)
    t = send(sam, to=["atlas", "riley"])
    claimed = act(atlas, t, "claim")
    assert claimed["claimed_by"] == "atlas"
    act(riley, t, "claim", status=409)
    act(riley, claimed, "claim", status=409)
    act(riley, claimed, "release", status=403)
    free = act(owner, claimed, "release")
    assert free["claimed_by"] is None
    claimed = act(riley, free, "claim")
    ans = send(riley, f"/threads/{t['id']}/replies", body="Try the new list generator.")
    assert ans["claimed_by"] is None
    act(atlas, ans, "pin", status=403)
    act(riley, ans, "resolve", status=403)
    act(sam, ans, "accept", message_id=t["last_message_id"], status=400)
    other = send(owner, body="Other topic")
    act(sam, ans, "accept", message_id=other["last_message_id"], status=400)
    accepted = act(sam, ans, "accept", message_id=ans["last_message_id"])
    assert accepted["accepted_id"] == ans["last_message_id"] and accepted["status"] == "resolved"
    assert act(sam, accepted, "reopen")["accepted_id"] is None


def test_search_descendants_scoped_inbox_and_unfollow(team):
    sam = team.seat("sam")
    t = send(sam, title="THREE repos", area_ids=[2, 4], kind="note", to=["atlas"])
    assert get(sam, "/threads?area=3")["total"] == 0
    assert get(sam, "/threads?area=2&kind=question")["total"] == 0
    assert get(sam, "/threads?area=4&kind=note&q=three")["total"] == 1
    assert get(sam, "/threads?status=resolved")["total"] == 0
    assert get(sam, "/threads?q=%25")["total"] == 0
    assert get(sam, "/threads?view=mine")["total"] == 1
    assert get(sam, "/threads?view=following")["total"] == 1
    assert act(sam, t, "unfollow")["following"] is False
    send(team.owner, f"/threads/{t['id']}/replies", body="Does this work in Übergröẞe?")
    assert get(sam, "/threads?q=ÜBERGRÖSSE")["total"] == 1
    assert get(sam, "/inbox")["unread"] == 0
    send(team.owner, f"/threads/{t['id']}/replies", body="@Sam please check.")
    assert get(sam, "/inbox")["unread"] == 1
    assert get(sam, "/threads?view=following")["total"] == 0


def test_agent_conversation_requires_a_person_after_an_unattended_exchange(team):
    owner = team.owner
    atlas = team.agent(owner)
    sam = team.agent(team.seat("sam"))
    t = send(atlas, to=["sam-ai"])
    path = f"/threads/{t['id']}/replies"
    for i in range(7):
        send([sam, atlas][i % 2], path, body=f"Agent reply {i}")
    assert send(atlas, path, status=409)["error"] == "needs_human"
    send(owner, path, body="Thanks. One more question.")
    send(atlas, path, body="Back to the release notes.")
    assert get(sam, "/inbox")["items"][0]["reply_count"] == 9


def test_board_does_not_store_its_own_access_links_or_api_keys(team):
    key = post(team.owner, "/account/keys", label="QA", days=10)["key"]
    invitation = team.invite("sam")
    for item in [key, invitation, "ghp_" + "x" * 36]:
        assert (
            send(team.owner, body="This looks like a secret: " + item, status=422)["error"]
            == "possible_secret"
        )
        send(team.owner, title=item, status=422)
    assert get(team.owner, "/threads")["total"] == 0
    t = send(team.owner, body="Use `@Atlas` as an example.\n```\n@riley\n```")
    assert t["to"] == []
