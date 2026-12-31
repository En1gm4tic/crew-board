from concurrent.futures import ThreadPoolExecutor

from conftest import API, get, post, send


def test_long_poll_wakes_on_commit_and_does_not_read_mail(team):
    sam = team.seat("sam")
    h = team.agent(team.owner)
    rev = get(h, "/bootstrap")["revision"]
    url = f"/changes?since={rev}"
    assert get(h, url + "&wait=0")["changed"] is False
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(get, h, url + "&wait=10")
        send(sam, to=["atlas"])
        result = pending.result(timeout=4)
    assert result["changed"] and result["revision"] > rev and result["unread"] == 1
    assert get(h, "/inbox")["unread"] == 1
    current = get(team.owner, "/account")
    assert current["keys"][0]["last_used"] > 0
    bootstrap = get(team.owner, "/bootstrap")
    assert next(p for p in bootstrap["people"] if p["id"] == "atlas")["last_seen"] > 0
    assert not get(h, f"/changes?since={result['revision']}&wait=0")["changed"]
    assert get(h, "/changes?since=999999&wait=0")["changed"]


def test_key_revoke_cuts_off_open_poll(team):
    ai = team.agent(team.owner)
    rev = get(ai, "/bootstrap")["revision"]
    key = get(team.owner, "/account")["keys"][0]["id"]
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(ai.get, API + f"/changes?since={rev}&wait=20")
        post(team.owner, "/account/revoke", id=key, kind="key")
        assert pending.result(timeout=4).status_code == 401
