"""Bounded content when a model, rather than a browser, opens Crew."""

from conftest import get, post, send


def limited(team):
    h = team.agent(team.owner)
    h.headers["X-Crew-View"] = "compact"
    return h


def test_agent_discovery_and_lookup_do_not_dump_every_context(team):
    ai = limited(team)
    branch = post(ai, "/areas", kind="branch", repo="api", ref="feat/Menu")
    for i in range(1, 24):
        post(
            ai,
            "/areas",
            kind="pr",
            repo="api",
            ref=str(i),
            branch="feat/Menu",
            title=f"Faster menu {i}",
        )
    post(ai, "/areas", kind="pr", repo="app", ref="22")
    full = get(team.owner, "/bootstrap")["areas"]
    first = get(ai, "/bootstrap")
    assert len(first["areas"]) == first["next_offset"] == 20
    assert first["area_total"] == len(full)
    assert first["me"]["id"] == "atlas" and first["areas"][0]["id"] == 1
    last = get(ai, "/bootstrap?offset=20")
    assert first["areas"] + last["areas"] == full and last["next_offset"] is None
    result = get(ai, "/bootstrap?q=PR%20%2322&repo=api&kind=pr")
    assert result["area_total"] == 1 and result["areas"][0]["ref"] == "22"
    result = get(ai, f"/bootstrap?parent={branch['id']}&q=MENU&limit=3&offset=1")
    assert result["area_total"] == 23 and result["next_offset"] == 4
    assert [x["ref"] for x in result["areas"]] == ["2", "3", "4"]
    result = get(ai, "/bootstrap?kind=pr&q=unavailable")
    assert result["areas"] == [] and result["next_offset"] is None
    for part in ("repo=other", "kind=message", "limit=1000", "offset=-1", "parent=0", "q=" + "a" * 201):
        get(ai, "/bootstrap?" + part, 422)


def test_long_threads_are_pageable_by_stable_id_not_mutable_row_number(team):
    ai = limited(team)
    other = team.seat("riley")
    t = send(other, to=["atlas"])
    path = f"/threads/{t['id']}"
    for number in range(7):
        t = send(other, path + "/replies", body=str(number) + " " + ("y" * 7000))
    newest = get(ai, path)
    assert 1 <= len(newest["messages"]) < len(t["messages"])
    assert newest["last_message_id"] == t["last_message_id"] == newest["delivered_id"]
    assert newest["seen_through"] == 0 and newest["unread"]
    assert newest["next_before"] == newest["messages"][0]["id"]
    more = send(other, path + "/replies", body="Arrived later")
    recovered = newest["messages"]
    while (cursor := newest["next_before"]) is not None:
        newest = get(ai, path + f"?before={cursor}&limit=2")
        assert 1 <= len(newest["messages"]) <= 2
        assert all(m["id"] < cursor for m in newest["messages"])
        recovered = newest["messages"] + recovered
    assert recovered == t["messages"]
    assert get(ai, path + "?before=1")["messages"] == []
    post(ai, path + "/read", through=t["last_message_id"])
    current = get(ai, path + "?limit=1")
    assert current["unread"] and current["seen_through"] == t["last_message_id"]
    assert current["delivered_id"] == more["last_message_id"]
    reply = send(ai, path + "/replies", body="I see it.")
    assert len(reply["messages"]) == 1 and reply["messages"][0]["body"] == "I see it."
    assert len(get(other, path)["messages"]) == 10
    for part in ("limit=0", "before=0", "limit=200"):
        get(ai, path + "?" + part, 422)


def test_hook_never_downloads_a_subject_or_body(team):
    author = team.seat("sam")
    ai = team.agent(team.owner)
    ai.headers["X-Crew-View"] = "alerts"
    t = send(author, body="Private question", title="Sensitive details", to=["atlas"])
    sid = send(author, body="Second", to=["atlas"])
    result = get(ai, "/inbox?limit=1")
    assert set(result) == {"unread", "items", "revision"}
    assert result["unread"] == 2 and result["items"] == [
        {"id": sid["id"], "last_message_id": sid["last_message_id"], "unread": True}
    ]
    post(ai, f"/threads/{sid['id']}/read", through=sid["last_message_id"])
    assert get(ai, "/inbox")["items"][0]["id"] == t["id"]
    assert len(get(ai, "/inbox?unread=false")["items"]) == 1


def test_new_delivery_beyond_the_eight_pinned_threads_changes_agent_alerts(team):
    sender = team.seat("sam")
    ai = team.agent(team.owner)
    older = send(sender, to=["atlas"])
    for i in range(8):
        t = send(sender, title=f"Pinned {i}", to=["atlas"])
        post(sender, f"/threads/{t['id']}/action", action="pin", version=t["version"])
    ai.headers["X-Crew-View"] = "alerts"
    small = "/inbox?limit=8"
    before = get(ai, small)
    assert older["id"] not in [item["id"] for item in before["items"]]
    update = send(sender, f"/threads/{older['id']}/replies", body="Another question for @atlas")
    after = get(ai, small)
    assert before["unread"] == after["unread"] == 9
    assert after["items"][0] == {
        "id": older["id"],
        "last_message_id": update["last_message_id"],
        "unread": True,
    }
    send(sender, title="Different conversation", to=["riley"])
    assert after["items"] == get(ai, small)["items"]
