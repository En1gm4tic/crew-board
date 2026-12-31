import asyncio
import os
import socket
import threading

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@pytest.fixture
def bridge(api):
    from agents.mcp_server import create_mcp

    ready = threading.Event()

    class Server(uvicorn.Server):
        async def startup(self, *args, **kwargs):
            await super().startup(*args, **kwargs)
            ready.set()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_mcp(api.origin, origin)
        server = Server(
            uvicorn.Config(app, access_log=False, log_config=None, lifespan="on", ws="none")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            assert ready.wait(5) and server.started
            yield origin
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


async def discover_and_read(rx, tx):
    async with ClientSession(rx, tx) as session:
        await session.initialize()
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert tools["inbox"].annotations.readOnlyHint
        result = await session.call_tool("inbox", {"limit": 2})
        assert not result.isError
        assert result.structuredContent["items"][0]["id"] == 42


def auth():
    return {"Authorization": "Bearer " + os.environ["CREW_AGENT_KEY"]}


def test_remote_discovery_and_call(api, bridge):
    async def exercise():
        headers = {**auth(), "Cookie": "not-an-identity", "Origin": bridge}
        async with (
            httpx.AsyncClient(headers=headers, trust_env=False) as http,
            streamable_http_client(bridge + "/crew/mcp", http_client=http) as (rx, tx, _),
        ):
            await discover_and_read(rx, tx)

    asyncio.run(asyncio.wait_for(exercise(), 10))
    assert ("GET", "inbox", {"unread": ["true"], "limit": ["2"]}, {}) in api.calls
    assert not api.leak


def test_unauthorized_and_cross_site_denied(api, bridge):
    with httpx.Client(base_url=bridge, trust_env=False) as http:
        for headers, status in [
            ({}, 401),
            ({**auth(), "Host": "other.invalid"}, 421),
            ({**auth(), "Origin": "null"}, 403),
            ({**auth(), "Origin": "https://other.invalid"}, 403),
            ({"Authorization": "Bearer invalid"}, 401),
        ]:
            assert http.post("/crew/mcp", headers=headers).status_code == status
        assert http.post("/crew/mcp/", headers=auth()).status_code == 404
        assert not api.calls


def test_revocation_changes_http_access_without_restart(api, bridge):
    packet = {"jsonrpc": "2.0", "id": 8, "method": "tools/list"}
    headers = {**auth(), "Accept": "application/json, text/event-stream"}
    with httpx.Client(base_url=bridge, trust_env=False, headers=headers) as http:
        assert http.post("/crew/mcp", json=packet).status_code == 200
        api.allowed.clear()
        denied = http.post("/crew/mcp", json=packet)
        assert denied.status_code == 401
        assert not denied.content and denied.headers["www-authenticate"] == "Bearer"


def test_one_file_stdio_sdk(api, bridge):
    import sys
    from pathlib import Path

    from mcp.client.stdio import StdioServerParameters, stdio_client

    script = Path(__file__).resolve().parents[1] / "crew.py"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-S", "-B", str(script), "mcp"],
        env={
            "CREW_AGENT_KEY": os.environ["CREW_AGENT_KEY"],
            "CREW_CONFIG": os.environ["CREW_CONFIG"],
            "CREW_TEST_ORIGIN": bridge,
        },
    )

    async def exercise():
        async with stdio_client(params) as (rx, tx):
            await discover_and_read(rx, tx)

    asyncio.run(asyncio.wait_for(exercise(), 10))
    assert not api.leak
