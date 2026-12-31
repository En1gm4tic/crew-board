from concurrent.futures import ThreadPoolExecutor

from conftest import API, ORIGIN, get, post


def start(team):
    pc = team.client()
    pc.headers.pop("origin")
    offer = post(pc, "/device/start", label="Workstation A")
    assert offer["verification_uri"] == ORIGIN + "/crew/#pair"
    assert offer["device_code"] not in offer["verification_uri"]
    return pc, offer["user_code"], {"device_code": offer["device_code"]}


def test_pairing_needs_human_consent_and_redeems_exactly_once(team):
    pc, code, ticket = start(team)
    assert post(pc, "/device/token", status=202, **ticket)["status"] == "pending"
    assert post(team.owner, "/account/pair/check", code=code.lower())["actor"] == "atlas"
    post(team.agent(team.owner), "/account/pair", code=code, approve=True, status=403)
    post(team.owner, "/account/pair", code=code, approve=True)
    post(team.seat("riley"), "/account/pair", code=code, approve=True, status=400)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: pc.post(API + "/device/token", json=ticket), range(2)))
    assert sorted(r.status_code for r in results) == [200, 400]
    issued = next(r.json() for r in results if r.status_code == 200)
    assert issued["actor"] == "atlas"
    get(team.client(issued["key"]), "/account", status=403)
    assert any(k["label"] == "Workstation A" for k in get(team.owner, "/account")["keys"])
    for file in team.config.data.glob("*.sqlite*"):
        assert not any(
            secret.encode() in file.read_bytes()
            for secret in (code, ticket["device_code"], issued["key"])
        )


def test_denial_expiry_and_reset_invalidate_pending_pairing(team):
    pc, code, ticket = start(team)
    post(team.owner, "/account/pair", code=code, approve=False)
    post(pc, "/device/token", status=400, **ticket)
    pc, code, ticket = start(team)
    with team.app.state.store.tx(write=True) as db:
        db.execute("UPDATE devices SET expires=1")
    post(team.owner, "/account/pair/check", code=code, status=400)
    post(pc, "/device/token", status=400, **ticket)
    pc, code, ticket = start(team)
    post(team.seat("riley"), "/account/pair", code=code, approve=True)
    post(team.owner, "/admin/seat", id="riley", action="reset")
    post(pc, "/device/token", status=400, **ticket)


def test_browser_can_check_the_exact_new_device_without_its_secret(team):
    person = team.owner
    other = team.seat("riley")
    # A second connection with the same label must not look verified.
    manual = post(person, "/account/keys", label="Workstation A", days=2)
    get(team.client(manual["key"]), "/inbox")
    pc, code, ticket = start(team)
    approval = post(person, "/account/pair", code=code, approve=True)
    ref = approval["reference"]
    assert code not in ref and ticket["device_code"] not in ref
    get(team.client(ref), "/inbox", status=401)
    assert not any(k.get("pair_ref") == ref for k in get(person, "/account")["keys"])
    key = post(pc, "/device/token", **ticket)["key"]

    def connection():
        return next(k for k in get(person, "/account")["keys"] if k.get("pair_ref") == ref)

    assert connection()["last_used"] == 0 and key not in str(connection())
    get(team.client(key), "/inbox")
    assert connection()["last_used"] > 0
    assert ref not in str(get(other, "/account"))
    post(person, "/account/revoke", id=connection()["id"], kind="key")
    assert ref not in str(get(person, "/account"))
    with team.app.state.store.tx() as db:
        assert not db.execute("SELECT * FROM paired_devices").fetchall()


def test_switching_accounts_after_check_cannot_approve_or_decline_as_someone_else(team):
    pc, code, ticket = start(team)
    assert post(team.owner, "/account/pair/check", code=code)["actor"] == "atlas"
    switched = team.seat("riley")
    for approve in (True, False):
        response = switched.post(
            API + "/account/pair",
            headers={"X-Crew-Seat": "alex"},
            json={"code": code, "approve": approve},
        )
        assert response.status_code == 401 and response.json()["error"] == "seat_changed"
    assert post(pc, "/device/token", status=202, **ticket)["status"] == "pending"
    assert get(switched, "/account")["keys"] == []
    post(team.owner, "/account/pair", code=code, approve=True)
    assert post(pc, "/device/token", **ticket)["actor"] == "atlas"
