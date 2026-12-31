from conftest import ORIGIN
from fastapi.testclient import TestClient


def test_routes_static_security_and_no_private_downloads(team, tmp_path):
    from board.app import create_app

    # Prove that the public static mount won't expose neighboring files or downloads.
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "index.html").write_text("<title>Crew test</title>")
    (sample / "local.js").write_text("'use strict';")
    app = create_app(team.config, with_mcp=False, web_dir=sample)
    with TestClient(app, base_url=ORIGIN) as guest:
        assert guest.get("/crew").url.path == "/crew/"
        assert guest.get("/crew/").text == "<title>Crew test</title>"
        assert guest.get("/crew/healthz").json() == {"ok": True}
        assert guest.get("/crew/openapi.json").status_code == 404
        assert (
            guest.get("/crew/local.js")
            .headers["content-type"]
            .startswith(("application/javascript", "text/javascript"))
        )
        assert guest.get("/crew/board/schema.sql").status_code == 404
        assert guest.get("/crew/download/crew.py").status_code == 401
        assert guest.get("/crew/download/agent-kit.zip").status_code == 401
        assert guest.get("/v1/info").status_code == 404
        assert guest.get("/crew/api/bootstrap").status_code == 401


def test_mcp_gateway_is_agent_only_and_never_passes_browser_cookies(team):
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from board.app import create_app

    events = []

    @asynccontextmanager
    async def lifetime(_app):
        events.append("start")
        yield
        events.append("stop")

    async def endpoint(request: Request):
        assert "cookie" not in request.headers
        assert request.headers["authorization"].startswith("Bearer ")
        assert request.url.path == "/crew/mcp"
        return JSONResponse({"ok": True})

    # A route-level test double; independent end-to-end checks use the real SDK.
    adapter = Starlette(routes=[Route("/crew/mcp", endpoint, methods=["POST"])], lifespan=lifetime)
    app = create_app(team.config, mcp_adapter=adapter)
    key = team.agent(team.owner).headers["authorization"]
    with TestClient(app, base_url=ORIGIN) as mc:
        mc.cookies.update(team.owner.cookies)
        assert mc.post("/crew/mcp", json={}).status_code == 401
        assert (
            mc.post("/crew/mcp", json={}, headers={"authorization": "Bearer not-real"}).status_code
            == 401
        )
        assert mc.post("/crew/mcp", json={}, headers={"authorization": key}).json() == {"ok": True}
    assert events == ["start", "stop"]
