"""HTTP tests against real SQLite, sessions and Argon2, on disposable data only."""

import secrets

from conftest import get, post, provision
from fastapi.testclient import TestClient

ORIGIN = "https://crew.test"
API = "/crew/api"


def test_bootstrap_requires_a_real_invite(tmp_path):
    from board.app import create_app
    from board.identity import issue_invite

    config = provision(tmp_path)
    app = create_app(config, with_mcp=False)
    with TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}) as browser:
        assert browser.get(API + "/account").status_code == 401
        token = issue_invite(app.state.store, "alex")["token"]
        creds = {"token": token, "password": secrets.token_urlsafe(20)}
        response = browser.post(API + "/auth/join", json=creds)
        assert response.status_code == 200, response.text
        assert response.json()["me"]["admin"] is True
        cookie = response.headers["set-cookie"].lower()
        assert all(s in cookie for s in ("httponly", "secure", "samesite=strict", "path=/crew/"))
        assert browser.post(API + "/auth/join", json=creds).status_code == 400
        seats = browser.get(API + "/account").json()["seats"]
        assert {s["id"] for s in seats if not s["joined"]} == {"sam", "riley"}
        assert not any(
            (token.encode() in p.read_bytes() or creds["password"].encode() in p.read_bytes())
            for p in tmp_path.glob("*.sqlite*")
        )


def test_owning_an_ai_never_grants_it_owner_authority(team):
    sam = team.seat("sam")
    assert get(sam, "/account")["seats"] == []
    post(sam, "/admin/invites", id="riley", status=403)
    key = post(team.owner, "/account/keys", label="Atlas on PC", days=30)
    assert key["actor"] == "atlas"
    ai = team.client(key["key"])
    get(ai, "/account", status=403)
    post(ai, "/admin/invites", id="riley", status=403)
    info = get(team.owner, "/account")
    assert key["key"] not in str(info)
    kid = info["keys"][0]["id"]
    post(sam, "/account/revoke", id=kid, kind="key", status=404)
    post(team.owner, "/account/revoke", id=kid, kind="key")
    get(ai, "/account", status=401)
    assert len(info["sessions"]) == 1 and info["sessions"][0]["current"]


def test_password_session_and_seat_recovery(team):
    owner = team.owner
    ticket = team.invite("riley")
    post(owner, "/admin/cancel", id="riley")
    post(team.client(), "/auth/check", token=ticket, status=400)
    riley = team.seat("riley")
    kai = team.agent(riley)
    post(owner, "/admin/seat", id="alex", action="disable", status=403)
    post(owner, "/admin/seat", id="riley", action="disable")
    get(riley, "/account", status=401)
    get(kai, "/account", status=401)
    post(owner, "/admin/seat", id="riley", action="enable")
    get(riley, "/account", status=401)
    post(owner, "/admin/invites", id="riley", status=409)
    post(owner, "/admin/seat", id="riley", action="reset")
    riley = team.seat("riley")
    assert get(riley, "/account")["keys"] == []
    second = team.client()
    post(second, "/auth/login", id="Alex", password=team.password)
    new = secrets.token_urlsafe(18)
    post(second, "/auth/password", password=team.password, new_password=new)
    get(owner, "/account", status=401)
    get(second, "/account")
    post(second, "/auth/logout")
    get(second, "/account", status=401)
    post(second, "/auth/login", id="alex", password=team.password, status=401)
    post(second, "/auth/login", id="alex", password=new)


def test_people_rename_themselves_and_their_ai_only(team):
    owner, other = team.owner, team.seat("sam")
    ai = team.agent(other)

    def names():
        return {p["id"]: p["name"] for p in get(owner, "/bootstrap")["people"]}

    before = get(owner, "/bootstrap")["revision"]
    saved = post(other, "/account/names", name="  Robin   Vale ", ai_name="Pixel")
    assert saved["me"]["name"] == "Robin Vale" and saved["ai"]["name"] == "Pixel"
    assert saved["me"]["id"] == "sam" and saved["ai"]["id"] == "sam-ai"
    assert names()["sam"] == "Robin Vale" and names()["atlas"] == "Atlas"
    assert get(owner, "/bootstrap")["revision"] == before + 1
    # Saving the same names again wakes nobody.
    post(other, "/account/names", name="Robin Vale", ai_name="Pixel")
    assert get(owner, "/bootstrap")["revision"] == before + 1
    assert "Robin Vale" in {s["name"] for s in get(owner, "/account")["seats"]}
    assert get(ai, "/bootstrap")["me"]["name"] == "Pixel"
    post(ai, "/account/names", name="Robin Vale", ai_name="Other", status=403)
    for name, ai_name, status in [
        ("Alex", "Pixel", 409),
        ("ALEX", "Pixel", 409),
        ("Robin Vale", "atlas", 409),
        ("Twin", "twin", 409),
        (" ", "Pixel", 400),
        ("...", "Pixel", 400),
        ("x" * 49, "Pixel", 400),
        ("Robin\u202eVale", "Pixel", 400),
    ]:
        post(other, "/account/names", name=name, ai_name=ai_name, status=status)
    assert names()["sam"] == "Robin Vale" and names()["sam-ai"] == "Pixel"
    # The rename survives a restart, a reset and the next invitation.
    from board.app import create_app

    create_app(team.config, with_mcp=False)
    post(owner, "/admin/seat", id="sam", action="reset")
    ticket = team.invite("sam")
    assert post(team.client(), "/auth/check", token=ticket)["name"] == "Robin Vale"
