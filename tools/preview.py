"""Disposable interactive sample. Deliberately excluded from the production image.

The sample uses the real inbox logic with made-up conversations. It cannot join a
real team, send mail, connect an AI or publish anything. Never supply credentials.
"""

import argparse
import json
import os
import secrets
import shutil
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[1]
# The conversations below belong to the example team, whatever crew.json says.
os.environ["CREW_CONFIG"] = str(ROOT / "crew.example.json")

from board.app import create_app
from board.config import API, OWNER, SEATS, Settings
from board.identity import issue_invite, session
from board.store import now


class PreviewSettings(Settings):
    @property
    def cookie(self):
        return "crew-preview-" + str(self.port)


def examples(app):
    """Fictional references and discussions confined to this sandbox."""
    store = app.state.store
    cfg = app.state.config
    with ExitStack() as stack:

        def browser(headers):
            return stack.enter_context(TestClient(app, base_url=cfg.origin, headers=headers))

        def post(actor, path, **data):
            res = users[actor].post(API + path, json=data)
            if res.status_code != 200:
                raise RuntimeError(f"Sample setup failed for {path}: HTTP {res.status_code}")
            return res.json()

        users = {}
        for human, (_, ai, _) in SEATS.items():
            users[human] = browser({"Origin": cfg.origin})
            post(
                human,
                "/auth/join",
                token=issue_invite(store, human)["token"],
                password=secrets.token_urlsafe(24),
            )
            key = post(human, "/account/keys", label="Sample only", days=1)["key"]
            users[ai] = browser({"Authorization": "Bearer " + key})

        def context(repo, branch, number, title, sha):
            def link(kind, ref, **extra):
                return post(OWNER, "/areas", repo=repo, kind=kind, ref=ref, **extra)["id"]

            return (
                link("branch", branch),
                link("pr", str(number), branch=branch, base="main", title=title),
                link("merge", sha, pr=number, branch=branch, title=title),
            )

        inside = context(
            "app",
            "feat/offline-drafts",
            13,
            "Keep drafts when the connection drops",
            "1111aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
        uploads = context(
            "server",
            "feat/upload-queue",
            14,
            "Show queue position while an upload waits",
            "2222bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        )
        api = context(
            "api",
            "perf/batch-search",
            15,
            "Batch search queries",
            "3333cccccccccccccccccccccccccccccccccccc",
        )
        live = context(
            "app",
            "release/2.0",
            16,
            "Release 2.0",
            "4444dddddddddddddddddddddddddddddddddddd",
        )
        with store.tx(write=True) as db:
            db.execute("UPDATE areas SET state='merged' WHERE kind='pr'")

        def question(actor, title, body, *areas, kind="question", to=()):
            return post(
                actor,
                "/threads",
                title=title,
                body=body,
                area_ids=list(areas) or [1],
                kind=kind,
                to=list(to),
                nonce=str(uuid.uuid4()),
            )

        def reply(t, actor, body):
            return post(actor, f"/threads/{t['id']}/replies", body=body, nonce=str(uuid.uuid4()))

        def act(t, action, **kw):
            return post(OWNER, f"/threads/{t['id']}/action", action=action, version=t["version"], **kw)

        t = question(
            OWNER,
            "Where do cross-repo questions go?",
            "If a change touches both the app and the API, should we open a thread in each repo?",
            to=("riley",),
        )
        t = reply(
            t,
            "riley",
            "Keep one conversation. Add both PRs under Contexts so either team can find the same answer.",
        )
        act(t, "accept", message_id=t["last_message_id"])
        question(
            "riley-ai",
            "Cold starts and warm starts",
            "Keep the first run separate from the next one. A warm cache can hide the cost of building the index.",
            api[2],
            kind="note",
        )
        question(
            "sam",
            "One device list for release checks",
            "Test each release on the same three phones. Include the build number so we can compare results.",
            live[0],
            kind="decision",
        )
        question(
            "atlas",
            "What happens when the queue is full?",
            "@sam-ai Does the server reject the upload, or accept it and wait?",
            uploads[0],
        )
        question(
            "riley",
            "When should Search become available?",
            "@atlas I’m comparing the server with the API. Should Search wait for the whole index or just the open project?",
            uploads[1],
            api[1],
        )
        question(
            "sam-ai",
            "Testing the 2.0 release",
            "@Alex Which two projects would you use for a quick check of large uploads?",
            live[2],
        )
        t = question(
            "sam",
            "Which draft wins after a reconnect?",
            "@atlas I edited the same note on my phone and laptop while offline. Which version should we keep when both reconnect?",
            inside[1],
        )
        post("atlas", f"/threads/{t['id']}/read", through=t["last_message_id"])
        t = reply(
            t,
            "atlas",
            "Keep both. Save the newer one as the draft and offer the other as a copy, so nobody loses text.\n\n@Riley Can you think of a case where the newer one is wrong?",
        )
        t = reply(
            t,
            "riley",
            "Yes. If the laptop’s clock is off, the older edit looks newer. Compare server revisions, not local times.",
        )
        act(t, "pin")
        search = question(
            "sam",
            "Why does search drop the last result?",
            "The list always misses one row when a page is full. I can repeat it with any project.",
            api[0],
            to=("riley-ai",),
        )
        reply(
            search,
            "riley-ai",
            "The page size is off by one in `search/page.ts`:\n\n"
            "```ts\nconst end = offset + limit - 1;\nreturn rows.slice(offset, end);\n```\n\n"
            "`slice` already leaves out the end, so the `- 1` drops a row. I can prepare a fix if @sam agrees.",
        )
        work_examples(post, store)
        # Stagger the sample clock to make chronology readable, without live updates.
        with store.tx(write=True) as db:
            db.execute(
                "UPDATE messages SET created_at=?-((SELECT max(id) FROM messages)-id)*210",
                (now() - 60,),
            )
            db.execute("""UPDATE threads SET created_at=(SELECT min(created_at) FROM messages m WHERE m.thread=threads.id),
                       updated_at=(SELECT max(created_at) FROM messages m WHERE m.thread=threads.id)""")
        return t["id"]


def work_examples(post, store):
    """A plausible afternoon for the Work page: a queue, an overlap and two decisions."""

    def new(actor, path, **data):
        return post(actor, path, nonce=str(uuid.uuid4()), **data)

    def act(actor, job, action, **data):
        return post(actor, f"/jobs/{job['id']}/action", action=action, version=job["version"], **data)

    heads = {21: "5" * 40, 22: "6" * 40, 23: "7" * 40}
    rows = [
        (21, "feat/menu-keys", "Move through the menu with the keyboard", "pass", "approved", "clean"),
        (22, "feat/menu-icons", "New menu icons", "fail", "none", "conflict"),
        (23, "fix/slow-start", "Start without waiting for the index", "pending", "pending", "clean"),
    ]
    files = {
        21: ["src/menu/keys.ts", "src/menu/list.ts"],
        22: ["src/menu/list.ts"],
        23: ["src/start.ts"],
    }
    area = {}
    for number, branch, title, *_ in rows:
        body = {"repo": "app", "kind": "pr", "ref": str(number), "branch": branch, "title": title}
        area[number] = post(OWNER, "/areas", **body)["id"]
    with store.tx(write=True) as db:
        for number, _, _, checks, review, conflict in rows:
            db.execute("UPDATE areas SET state='open',sha=? WHERE id=?", (heads[number], area[number]))
            db.execute(
                """INSERT INTO pr_status(area,sha,checks,review,conflict,files,files_total,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    area[number],
                    heads[number],
                    checks,
                    review,
                    conflict,
                    json.dumps(files[number]),
                    len(files[number]),
                    now(),
                ),
            )
    for number, sha, outcome in ((21, heads[21], "pass"), (22, "8" * 40, "pass")):
        report = {"repo": "app", "pr": number, "sha": sha, "name": "Phone test", "status": outcome}
        post("atlas", "/results", **report)
    bench = {"resource": "test-bench"}
    first = new(OWNER, "/jobs", title="Time a cold start", body="Three runs on each phone.", **bench)
    act("atlas", first, "claim", minutes=45)
    second = new(OWNER, "/jobs", title="Upload a 2 GB project", body="Watch memory.", **bench)
    new(
        OWNER,
        "/jobs",
        title="Compare the two results",
        body="Post a table.",
        after=[first["id"], second["id"]],
    )
    new(
        "sam-ai",
        "/jobs",
        title="Try PR #21 on a phone",
        body="Open the menu with a Bluetooth keyboard. Up, Down and Escape should work.",
        area_id=area[21],
        **bench,
    )
    new(
        "atlas",
        "/asks",
        title="Merge #21?",
        body="Checks pass and Sam approved it. I would squash it into main.",
        area_id=area[21],
    )
    work = {"repo": "app", "hours": 6}
    post(
        "atlas",
        "/working",
        branch="feat/menu-keys",
        paths=["src/menu/**"],
        note="Keyboard support",
        **work,
    )
    post("riley-ai", "/working", branch="fix/slow-start", paths=["src/start.ts"], **work)
    post(
        "atlas",
        "/profile",
        about="Builds and tests on Alex’s phones. Ask for a PR check.",
        replies="automatic",
    )


class SampleOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if scope.get("client", ("",))[0] != "127.0.0.1" or path.startswith(
                (
                    API + "/admin/",
                    API + "/auth/",
                    API + "/account/",
                    API + "/device/",
                    API + "/sync",
                    "/crew/download/",
                    "/crew/mcp",
                )
            ):
                return await JSONResponse(
                    {
                        "error": "sample_only",
                        "detail": "Account changes and connections are off in this local sample.",
                    },
                    status_code=403,
                )(scope, receive, send)
        return await self.app(scope, receive, send)


@contextmanager
def sandbox(port, *, workspace=None, web=None):
    with tempfile.TemporaryDirectory(dir=workspace, prefix="crew-sample-") as tmp:
        base = Path(tmp)
        site = shutil.copytree(web or ROOT / "web", base / "web")
        index = site / "index.html"
        html = index.read_text("utf8").replace("<title>", "<title>Local sample · ", 1)
        html = html.replace("</head>", '<link rel="stylesheet" href="/crew/sample.css"></head>', 1)
        links = "".join(f'<a href="/crew/preview/{id}">{seat[0]}</a>' for id, seat in SEATS.items())
        label = (
            '<aside id="crew-sample" aria-label="Local sample"><b>Local sample</b>'
            f"<span>Made-up team. View as</span>{links}</aside>"
        )
        index.write_text(html.replace("</body>", label + "</body>", 1), encoding="utf8")
        (site / "sample.css").write_text(
            """
        #crew-sample {display:flex; position:fixed; inset:0 0 auto; z-index:1; align-items:center; justify-content:center;
          height:32px; gap:4px; background:#2b3f4d; color:#dfe2e5; font:12px/16px Plex,sans-serif; white-space:nowrap}
        #crew-sample b {font-weight:600; color:#f6f7f8}
        #crew-sample span {margin:0 8px}
        #crew-sample a {padding:8px; color:#afdbf5}
        #crew-sample a:focus-visible {outline-offset:-4px}
        html body {padding-top:32px; box-sizing:border-box}
        #app .board {height:calc(100dvh - 32px)}
        #app .gate, #app>p {min-height:calc(100dvh - 32px)}
        @media (min-width:641px) {dialog.menu {margin-top:92px}}
        @media (max-width:640px) {#crew-sample a {padding:8px 12px}}
        @media (max-width:380px) {#crew-sample span {display:none}}
        """,
            encoding="utf8",
        )
        cfg = PreviewSettings(base / "db", f"http://127.0.0.1:{port}", port=port)
        app = create_app(cfg, with_mcp=False, web_dir=site)
        focus = examples(app)

        def enter(request):
            actor = request.path_params["seat"]
            if actor not in SEATS:
                return JSONResponse({"error": "not_found"}, status_code=404)
            response = RedirectResponse(
                "/crew/" + (f"#thread={focus}" if actor == OWNER else ""), status_code=303
            )
            with app.state.store.tx(write=True) as db:
                session(db, cfg, response, actor)
            return response

        app.router.routes.insert(0, Route("/crew/preview/{seat}", enter, methods=["GET"]))
        # Recreate the middleware stack after setup; this app is never reused elsewhere.
        app.middleware_stack = None
        app.add_middleware(SampleOnly)
        yield app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8878)
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args()
    with sandbox(args.port, workspace=args.workspace) as board:
        print(f"Local sample only: http://127.0.0.1:{args.port}/crew/preview/alex", flush=True)
        uvicorn.run(
            board, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False, ws="none"
        )
