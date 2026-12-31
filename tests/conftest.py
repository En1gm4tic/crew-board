import secrets
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from board.app import create_app
from board.config import API, Settings
from board.identity import issue_invite

ORIGIN = "https://crew.test"


def post(browser, path, status=200, **body):
    response = browser.post(API + path, json=body)
    assert response.status_code == status, (path, response.status_code)
    return response.json()


def get(client, path, status=200):
    response = client.get(API + path)
    assert response.status_code == status, (response.status_code, response.text)
    return response.json()


def send(browser, path="/threads", **body):
    if path == "/threads":
        body = {"title": "Which project?", "kind": "question", "area_ids": [1], **body}
    return post(
        browser, path, **{"nonce": str(uuid.uuid4()), "body": "Which repository?", "to": [], **body}
    )


def provision(data):
    from board.admin import command

    config = Settings(data, ORIGIN, store_id=secrets.token_hex(16))
    command(["init", "--fresh-store"], config)
    return config


@pytest.fixture
def team(tmp_path):
    config = provision(tmp_path)
    app = create_app(config, with_mcp=False)
    with ExitStack() as stack:

        def client(key=None):
            headers = {"authorization": "Bearer " + key} if key else {"origin": ORIGIN}
            return stack.enter_context(TestClient(app, base_url=ORIGIN, headers=headers))

        owner = client()
        token = issue_invite(app.state.store, "alex")["token"]
        password = secrets.token_urlsafe(18)
        post(owner, "/auth/join", token=token, password=password)

        def invite(seat):
            url = post(owner, "/admin/invites", id=seat)["url"]
            assert url.startswith(ORIGIN + "/crew/#invite=")
            return urlsplit(url).fragment.removeprefix("invite=")

        def seat(name):
            browser = client()
            post(browser, "/auth/join", token=invite(name), password=secrets.token_urlsafe(18))
            return browser

        def agent(human):
            key = post(human, "/account/keys", label="Local agent", days=1)["key"]
            return client(key)

        yield SimpleNamespace(
            owner=owner,
            password=password,
            client=client,
            invite=invite,
            seat=seat,
            agent=agent,
            app=app,
            config=config,
        )
