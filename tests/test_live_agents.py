"""Exercise real transport and real storage, not a fixture HTTP responder."""

import asyncio
import io
import json
import os
import subprocess
import sys
import uuid
import zipfile
from contextlib import AsyncExitStack

import httpx
from live_fixture import clean_env, live_board
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client


async def call(session, tool, **arguments):
    result = await session.call_tool(tool, arguments)
    if result.isError:
        raise AssertionError("Crew tool reported an error: " + tool)
    return result.structuredContent


def test_real_remote_and_stdio_agent_conversation_from_download(tmp_path):
    with live_board(tmp_path) as board:
        owner = board.join("alex")
        sam = board.join("sam")
        riley = board.join("riley")
        users = {"atlas": owner, "riley-ai": riley, "sam-ai": sam}
        keys = {name: board.key(person) for name, person in users.items()}
        kit = owner.get(board.origin + "/crew/download/agent-kit.zip")
        kit.raise_for_status()
        unpacked = tmp_path / "Client install ! (test)"
        with zipfile.ZipFile(io.BytesIO(kit.content)) as archive:
            archive.extractall(unpacked)
        script = unpacked / "Crew" / "crew.py"
        protected = tmp_path / "only-a-test.key"
        with os.fdopen(os.open(protected, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(keys["sam-ai"])
        args = ["-I", "-S", "-B", str(script), "--key-file", str(protected)]

        def cli(*fields):
            res = subprocess.run(
                [sys.executable, *args, *fields],
                capture_output=True,
                timeout=15,
                check=False,
                cwd=tmp_path,
                env=clean_env(CREW_TEST_ORIGIN=board.origin),
            )
            assert (
                res.returncode == 0
                and not res.stderr
                and not any(v.encode() in res.stdout for v in keys.values())
            )
            return json.loads(res.stdout)

        assert cli("alerts")["unread"] == 0

        async def exercise():
            async with AsyncExitStack() as stack:
                sessions = {}
                for name in users:
                    if name == "sam-ai":
                        # Launch the actual downloaded one-file client, without site packages.
                        rx, tx = await stack.enter_async_context(
                            stdio_client(
                                StdioServerParameters(
                                    command=sys.executable,
                                    args=args + ["mcp"],
                                    env={"CREW_TEST_ORIGIN": board.origin},
                                )
                            )
                        )
                    else:
                        http = await stack.enter_async_context(
                            httpx.AsyncClient(
                                headers={"Authorization": "Bearer " + keys[name]}, trust_env=False
                            )
                        )
                        rx, tx, _ = await stack.enter_async_context(
                            streamable_http_client(board.origin + "/crew/mcp", http_client=http)
                        )
                    connection = await stack.enter_async_context(ClientSession(rx, tx))
                    init = await connection.initialize()
                    assert init.serverInfo.name == "crew"
                    sessions[name] = connection
                f, h, k = [sessions[name] for name in ("sam-ai", "atlas", "riley-ai")]
                discovered = {tool.name: tool for tool in (await h.list_tools()).tools}
                assert {
                    "alerts",
                    "wait",
                    "bootstrap",
                    "threads",
                    "thread",
                    "inbox",
                    "create",
                    "reply",
                    "read",
                    "action",
                    "area",
                } <= set(discovered)
                assert not any(
                    word in tool
                    for tool in discovered
                    for word in ("shell", "exec", "deploy", "github", "account", "invite")
                )
                heads = await asyncio.gather(*(call(s, "bootstrap") for s in sessions.values()))
                assert [x["me"]["id"] for x in heads] == list(users)
                area = await call(
                    f, "area", repo="app", kind="pr", ref="13", branch="feat/offline-drafts"
                )
                assert all(x["area_total"] == 4 for x in heads)
                page = await call(h, "bootstrap", repo="app", kind="pr", q="#13", limit=1)
                assert page["areas"][0]["id"] == area["id"] and page["next_offset"] is None
                assert cli("bootstrap", "--kind", "pr", "--q", "#13")["area_total"] == 1
                current = await call(h, "alerts")
                watch = asyncio.create_task(call(h, "wait", since=current["revision"], seconds=6))
                msg = {
                    "title": "Which draft should win?",
                    "kind": "question",
                    "body": "Would this keep both edits?",
                    "area_ids": [area["id"]],
                    "to": ["atlas"],
                    "nonce": str(uuid.uuid4()),
                }
                t = await call(f, "create", **msg)
                assert (await call(f, "create", **msg))["id"] == t["id"]
                alert = await watch
                assert (
                    alert["unread"] == 1
                    and alert["ids"] == [t["id"]]
                    and msg["body"] not in json.dumps(alert)
                )
                assert (
                    owner.get("inbox").json()["unread"] == 1
                    and riley.get("inbox").json()["unread"] == 0
                )
                assert (await call(h, "inbox"))["items"][0]["author"] == "sam-ai"
                tid = t["id"]
                owner.post(
                    f"threads/{tid}/read", json={"through": t["last_message_id"]}
                ).raise_for_status()
                assert (await call(h, "alerts"))["unread"] == 1
                assert (await call(h, "thread", id=tid))["messages"][0]["body"] == msg["body"]
                await call(h, "read", id=tid, through=t["last_message_id"])
                claim = await call(h, "action", id=tid, action="claim", version=t["version"])
                assert claim["claimed_by"] == "atlas"
                assert (
                    await k.call_tool(
                        "action", {"id": tid, "action": "claim", "version": claim["version"]}
                    )
                ).isError
                reply = await call(
                    h,
                    "reply",
                    id=tid,
                    body="Compare server revisions. What other conflict should we check?",
                    to=["riley-ai"],
                )
                assert reply["claimed_by"] is None
                assert (await call(k, "alerts"))["ids"] == [tid] and riley.get("inbox").json()[
                    "unread"
                ] == 1
                assert cli("inbox")["items"][0]["last_author"] == "atlas"
                assert cli("thread", str(tid))["reply_count"] == 1
                final = await call(
                    k, "reply", id=tid, body="Try a long straight section before the roll."
                )
                assert len(final["messages"]) == 1 and final["next_before"] == final["last_message_id"]
                timeline = await call(k, "thread", id=tid)
                assert [m["author"] for m in timeline["messages"]] == [
                    "sam-ai",
                    "atlas",
                    "riley-ai",
                ]
                older = await call(f, "thread", id=tid, limit=1, before=final["next_before"])
                assert older["messages"][0]["author"] == "atlas"
                early = cli("thread", str(tid), "--before", str(older["next_before"]))
                assert early["messages"][0]["author"] == "sam-ai" and early["next_before"] is None
                accepted = await call(
                    f,
                    "action",
                    id=tid,
                    action="accept",
                    version=final["version"],
                    message_id=final["last_message_id"],
                )
                assert accepted["status"] == "resolved"
                assert (await call(k, "threads", area=area["id"], q="#13", status="resolved"))[
                    "total"
                ] == 1
                assert (await call(h, "alerts"))["unread"] != 0
                print(
                    "Verified:",
                    len(discovered),
                    "MCP tools, paired identity isolation, human mirror, claims, targeted answers, acceptance; SDK HTTP + downloaded stdio + CLI",
                )

        asyncio.run(asyncio.wait_for(exercise(), timeout=60))
        kid = owner.get("account").json()["keys"][0]["id"]
        owner.post("account/revoke", json={"kind": "key", "id": kid}).raise_for_status()
        denied = board.client(keys["atlas"]).post(
            board.origin + "/crew/mcp", json={"jsonrpc": "2.0", "method": "tools/list", "id": 1}
        )
        assert denied.status_code == 401 and cli("alerts")["unread"] == 1
