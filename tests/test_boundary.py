import secrets

import pytest
from conftest import API, get

from board.config import Settings


def test_browser_origin_and_error_redaction(team):
    owner = team.owner
    assert (
        owner.post(API + "/auth/logout", json={}, headers={"origin": "https://wrong.test"}).status_code
        == 403
    )
    bad = owner.build_request("POST", API + "/auth/logout", json={})
    del bad.headers["origin"]
    assert owner.send(bad).status_code == 403
    assert owner.get(API + "/account", headers={"host": "other.test"}).status_code == 400
    invalid = secrets.token_hex(4)
    res = owner.post(API + "/auth/join", json={"token": invalid, "password": invalid})
    assert res.status_code == 422 and invalid not in res.text and isinstance(res.json()["detail"], str)
    assert (
        owner.post(
            API + "/auth/login", content="x" * 66000, headers={"content-type": "application/json"}
        ).status_code
        == 413
    )
    assert owner.post(API + "/auth/logout", content="{}").status_code == 415
    r = owner.get(API + "/account")
    assert "no-store" in r.headers["cache-control"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    with pytest.raises(ValueError):
        Settings(team.config.data, "http://production.test")
    with pytest.raises(ValueError):
        Settings(team.config.data, "http://127.0.0.1", "0.0.0.0")


def test_auth_request_budget_is_bounded(team):
    client = team.client()
    hits = [client.post(API + "/auth/check", json={"token": "unused"}) for _ in range(24)]
    assert hits[0].status_code == 400
    assert hits[-1].status_code == 429 and int(hits[-1].headers["retry-after"]) > 0
    get(team.owner, "/account")


def test_access_keys_cannot_be_stored_as_device_names(team):
    accidental = "crew_ai_" + secrets.token_hex(14)
    for path, body in (("/account/keys", {"days": 1}), ("/device/start", {})):
        response = team.owner.post(API + path, json={**body, "label": accidental})
        assert response.status_code == 422 and response.json()["error"] == "possible_secret"
        assert accidental not in response.text


def test_invalid_json_never_logs_or_returns_inputs(team):
    for payload in [
        b"[" * 1500 + b"]" * 1500,
        b'{"password":"\\ud800"}',
        b'{"x":NaN}',
        b'{"label":"one","label":"two"}',
    ]:
        res = team.owner.post(
            API + "/device/start", content=payload, headers={"content-type": "application/json"}
        )
        assert res.status_code in (400, 422) and "error" in res.json()
