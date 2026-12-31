import uuid

from fastapi.testclient import TestClient

from board.app import create_app
from board.config import API, Settings


def test_sandbox_is_disposable_and_never_mounted_in_production(tmp_path):
    from tools.preview import sandbox

    site = tmp_path / "web"
    site.mkdir()
    (site / "index.html").write_text("<html><head><title>QA</title></head><body></body></html>")
    with sandbox(8878, workspace=tmp_path, web=site) as app:
        origin = "http://127.0.0.1:8878"
        db = app.state.store.path
        assert db.exists() and db.parent != tmp_path
        with TestClient(
            app, base_url=origin, headers={"Origin": origin}, client=("127.0.0.1", 23145)
        ) as t:
            assert t.get(API + "/bootstrap").status_code == 401
            start = t.get("/crew/preview/alex")
            assert start.status_code == 200 and "sample" in start.text.lower()
            boot = t.get(API + "/bootstrap").json()
            assert boot["me"]["id"] == "alex" and boot["ai_unread"] >= 1
            focus = t.get(API + "/threads?view=pinned").json()["items"][0]
            question = t.get(API + "/threads/" + str(focus["id"])).json()
            assert question["messages"][0]["ai_acknowledged"] == ["atlas"]
            assert {"repo", "general", "pr", "merge", "branch"} == {i["kind"] for i in boot["areas"]}
            for path in (
                "/admin/invites",
                "/account/keys",
                "/device/start",
                "/auth/password",
                "/auth/join",
            ):
                assert t.post(API + path, json={}).status_code == 403
            assert t.get("/crew/download/crew.py").status_code == 403
            assert t.get("/crew/preview/atlas").status_code == 404
            msg = t.post(
                API + "/threads",
                json={
                    "title": "An isolated draft",
                    "body": "Only here @Riley",
                    "nonce": str(uuid.uuid4()),
                    "kind": "question",
                },
            ).json()
            t.get("/crew/preview/riley")
            assert t.get(API + "/bootstrap").json()["me"]["id"] == "riley"
            assert msg["id"] in {i["id"] for i in t.get(API + "/inbox").json()["items"]}
    assert not db.exists()
    app = create_app(Settings(tmp_path / "real", origin), with_mcp=False, web_dir=site)
    with TestClient(app, base_url=origin) as t:
        assert t.get("/crew/preview/alex").status_code == 404
        assert t.get(API + "/bootstrap").status_code == 401
