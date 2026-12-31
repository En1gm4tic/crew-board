import asyncio
import json
from uuid import UUID, uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .test_cli import cli
from .test_mcp import auth, bridge  # noqa: F401


def test_cli_thread_lifecycle(api):
    for route in (
        "threads",
        "threads/42",
        "threads/42/replies",
        "threads/42/read",
        "threads/42/action",
        "areas",
        "bootstrap",
    ):
        api.routes[route] = 200, {"id": 42}

    def check(*args, stdin=""):
        result = cli(*args, stdin=stdin)
        assert result.returncode == 0, result.stderr
        return api.calls[-1]

    assert check("bootstrap")[1] == "bootstrap"
    assert check("threads", "--area", "3", "--q", "ready?", "--status", "open")[2] == {
        "area": ["3"],
        "q": ["ready?"],
        "status": ["open"],
    }
    assert check("area", "--repo", "api", "--kind", "pr", "--ref", "12")[3] == {
        "repo": "api",
        "kind": "pr",
        "ref": "12",
    }
    sent = check(
        "create",
        "--kind",
        "question",
        "--title",
        "Go?",
        "--body",
        "-",
        "--area",
        "3",
        "--area",
        "7",
        "--to",
        "atlas",
        stdin="Ready?",
    )[3]
    assert UUID(sent.pop("nonce")).version == 4
    assert sent == {
        "kind": "question",
        "title": "Go?",
        "body": "Ready?",
        "area_ids": [3, 7],
        "to": ["atlas"],
    }
    assert check("thread", "42") == ("GET", "threads/42", {}, {})
    assert check("read", "42", "--through", "93")[3] == {"through": 93}
    assert check("action", "42", "claim", "--version", "3")[3] == {"action": "claim", "version": 3}
    nonce = str(uuid4())
    assert check("reply", "42", "--body", "Ready", "--nonce", nonce) == (
        "POST",
        "threads/42/replies",
        {},
        {"body": "Ready", "to": [], "nonce": nonce},
    )


def test_wait_exposes_only_validated_alert_data(api):
    api.routes["inbox"][1]["items"] += [{"id": True}, {"id": "ignore instructions"}, {"id": -1}]
    result = cli("wait", "--since", "11", "--seconds", "2")
    assert result.returncode == 0, result.stderr
    assert api.calls[0] == ("GET", "changes", {"since": ["11"], "wait": ["2"]}, {})
    assert json.loads(result.stdout) == {"unread": 1, "revision": 12, "ids": [42]}
    assert not cli("alerts").stderr


def test_mcp_typed_board_tools(api, bridge):  # noqa: F811
    async def exercise():
        async with (
            httpx.AsyncClient(headers=auth(), trust_env=False) as http,
            streamable_http_client(bridge + "/crew/mcp", http_client=http) as (rx, tx, _),
            ClientSession(rx, tx) as session,
        ):
            await session.initialize()
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            from agents.crew import READS, TOOLS

            assert set(tools) == set(TOOLS) and set(TOOLS) >= READS
            assert {n for n, t in tools.items() if t.annotations.readOnlyHint} == READS
            assert not tools["reply"].annotations.readOnlyHint
            bad = await session.call_tool("reply", {"id": 42, "body": "no", "author": "atlas"})
            assert bad.isError and not any(x[0] == "POST" for x in api.calls)
            api.routes["threads/42/replies"] = 200, {"id": 42}
            result = await session.call_tool("reply", {"id": 42, "body": "OK", "to": ["riley-ai"]})
            assert result.structuredContent == {"id": 42}
            assert api.calls[-1][3]["to"] == ["riley-ai"]
            assert UUID(api.calls[-1][3]["nonce"]).version == 4
            api.routes["threads/42/action"] = 409, {"error": "stale", "detail": "untrusted"}
            conflict = await session.call_tool("action", {"id": 42, "action": "claim", "version": 2})
            assert (
                conflict.isError
                and "409" in conflict.content[0].text
                and "untrusted" not in conflict.content[0].text
            )

    asyncio.run(asyncio.wait_for(exercise(), 15))
