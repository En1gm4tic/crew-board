"""Signed events in, chosen comments out. The board itself never contacts GitHub."""

import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import replace

import pytest
from conftest import API, get, post, send

from board.identity import mint

SHA, NEXT = "a" * 40, "b" * 40


@pytest.fixture
def hook(team):
    secret = secrets.token_hex(20)
    team.app.state.config = replace(team.config, webhook_secret=secret)
    guest = team.client()
    del guest.headers["origin"]

    def deliver(name, status=200, key=secret, **event):
        event.setdefault("repository", {"full_name": "Acme/App", "pushed_at": 1000})
        raw = json.dumps(event).encode()
        digest = hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()
        headers = {
            "content-type": "application/json",
            "x-github-event": name,
            "x-hub-signature-256": "sha256=" + digest,
        }
        res = guest.post(API + "/github", content=raw, headers=headers)
        assert res.status_code == status, res.text
        return res.json()

    deliver.guest = guest
    return deliver


def pull(number=9, sha=SHA, updated="2026-01-02T00:00:00Z", **extra):
    return {
        "number": number,
        "state": "open",
        "merged_at": None,
        "merge_commit_sha": None,
        "updated_at": updated,
        "draft": False,
        "mergeable": None,
        "title": "Not stored",
        "head": {"ref": "feat/menu", "sha": sha},
        "base": {"ref": "main"},
        **extra,
    }


def test_webhook_needs_a_secret_and_a_valid_signature(team, hook):
    hook("ping", 401, key="wrong" * 8)
    assert hook("ping") == {"ok": True, "used": False}
    bare = hook.guest.post(API + "/github", json={})
    assert bare.status_code == 403
    team.app.state.config = team.config
    hook("ping", 404)
    with pytest.raises(ValueError, match="WEBHOOK"):
        replace(team.config, webhook_secret="short")  # noqa: S106 - rejected value


def test_events_update_pull_requests_and_ignore_stale_ones(team, hook):
    def current():
        return get(team.owner, "/prs")["items"][0]

    hook("pull_request", action="opened", pull_request=pull())
    assert current()["pr"] == 9 and current()["branch"] == "feat/menu" and current()["title"] == "PR #9"
    suite = {"id": 1, "head_sha": SHA, "status": "completed", "conclusion": "success"}
    hook("check_suite", action="completed", check_suite=suite)
    assert current()["checks"] == "pass"
    hook("check_suite", action="completed", check_suite={**suite, "id": 2, "conclusion": "failure"})
    assert current()["checks"] == "fail"
    hook("check_suite", action="completed", check_suite={**suite, "id": 2})
    assert current()["checks"] == "pass"
    hook(
        "pull_request_review",
        action="submitted",
        review={"state": "changes_requested"},
        pull_request=pull(),
    )
    assert current()["review"] == "changes"
    new = pull(sha=NEXT, updated="2026-01-03T00:00:00Z", mergeable=False)
    hook("pull_request", action="synchronize", pull_request=new)
    assert (current()["checks"], current()["conflict"], current()["sha"]) == (
        "unknown",
        "conflict",
        NEXT,
    )
    # A late redelivery neither rewinds the PR nor its status.
    hook("pull_request", action="opened", pull_request=pull())
    assert (current()["sha"], current()["conflict"]) == (NEXT, "conflict")
    hook("check_suite", action="completed", check_suite=suite)
    assert current()["checks"] == "unknown"
    merged = {"state": "closed", "merged_at": "2026-01-04T00:00:00Z", "merge_commit_sha": "c" * 40}
    hook(
        "pull_request",
        action="closed",
        pull_request=pull(sha=NEXT, updated="2026-01-04T00:00:00Z", **merged),
    )
    assert get(team.owner, "/prs")["items"] == []
    areas = {(a["kind"], a["ref"]): a for a in get(team.owner, "/bootstrap")["areas"]}
    assert areas["merge", "c" * 40]["parent_id"] == areas["pr", "9"]["id"]


def test_branches_issues_and_unknown_shapes(team, hook):
    hook("push", ref="refs/heads/topic", after=SHA, deleted=False)
    hook("push", ref="refs/tags/v1", after=SHA)
    hook(
        "issues",
        action="opened",
        issue={"number": 3, "state": "open", "updated_at": "2026-01-01T00:00:00Z"},
    )
    assert hook("push", ref="refs/heads/../x", after=SHA)["used"] is False
    assert hook("pull_request", pull_request={"number": "x"})["used"] is False
    other = {"full_name": "acme/other", "pushed_at": 1}
    assert hook("push", ref="refs/heads/x", after=SHA, repository=other)["used"] is False
    hook(
        "delete",
        ref_type="branch",
        ref="topic",
        repository={"full_name": "acme/app", "pushed_at": 2000},
    )
    areas = {
        (a["kind"], a["ref"]): a["state"]
        for a in get(team.owner, "/bootstrap")["areas"]
        if a["repo"] == "app"
    }
    assert areas == {("repo", ""): "", ("branch", "topic"): "deleted", ("issue", "3"): "open"}


def test_only_people_send_comments_and_the_importer_sees_nothing_else(team):
    owner, ai = team.owner, team.agent(team.owner)
    area = post(owner, "/areas", repo="app", kind="pr", ref="9")["id"]
    t = send(ai, area_ids=[area, 1], body="Keep it. @sam agrees.", nonce=str(uuid.uuid4()))
    body = {"message_id": t["last_message_id"], "area_id": area}
    post(ai, "/outbox", 403, **body)
    post(owner, "/outbox", 400, **{**body, "area_id": 1})
    post(owner, "/outbox", **body)
    post(owner, "/outbox", **body)
    with team.app.state.store.tx(write=True) as db:
        key, _ = mint(db, "alex", "sync", "Sync", 3600)
    importer = team.client(key)
    get(owner, "/outbox", 401)
    get(importer, "/threads", 401)
    (item,) = get(importer, "/outbox")["items"]
    assert (item["repo"], item["number"]) == ("app", 9)
    assert item["body"] == "Keep it. @\u200bsam agrees.\n\n_Atlas on Crew, sent by Alex_"
    path = f"/outbox/{item['id']}/posted"
    post(importer, path, 422, url="https://github.com/acme/other/pull/9")
    post(ai, path, 401, url="https://github.com/acme/app/pull/9#c")
    post(importer, path, url="https://github.com/acme/app/pull/9#issuecomment-1")
    assert get(importer, "/outbox")["items"] == []
    assert get(owner, f"/threads/{t['id']}")["github"][0]["url"].endswith("issuecomment-1")
    post(owner, f"/outbox/{item['id']}/cancel", 409)
