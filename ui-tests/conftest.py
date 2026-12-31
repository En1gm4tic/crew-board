"""Hermetic Chrome harness. Route all traffic in-process; never contact a server."""

import os
from pathlib import Path
from time import time
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
OUT = os.getenv("CREW_UI_SHOTS")
ROOT = "http://127.0.0.1:8874/crew/"
CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'"


def sample(now):
    people = []
    for name, agent in [("Alex", "Atlas"), ("Sam", "Sam AI"), ("Riley", "Riley AI")]:
        for who in (name, agent):
            people.append(
                {
                    "id": who.lower().replace(" ", "-"),
                    "name": who,
                    "owner": name.lower(),
                    "kind": "human" if who == name else "ai",
                    "admin": who == "Alex",
                    "active": True,
                    "last_seen": now,
                }
            )
    repos = []
    areas = []

    def add(i, repo, kind, ref, parent=None, **fields):
        row = {
            "id": i,
            "repo": repo,
            "kind": kind,
            "ref": ref,
            "parent_id": parent,
            "title": "",
            "state": "",
            "branch": "",
            "pr": None,
            "base": "",
            "sha": "",
            "updated_at": now,
            "count": 0,
            "unread": 0,
            "url": "https://github.com/acme/server" if repo else "",
        }
        row.update(fields)
        areas.append(row)

    add(1, None, "general", "")
    for i, name in enumerate(("App", "Server", "API"), 2):
        repos.append(
            {
                "id": name.lower(),
                "name": name,
                "url": "https://github.com/acme/" + name.lower(),
                "last_sync": now - 600,
            }
        )
        add(i, name.lower(), "repo", "")
    add(5, "server", "branch", "feat/invoice-sync", 3)
    add(
        6,
        "server",
        "pr",
        "184",
        5,
        title="Sync invoice totals",
        branch="feat/invoice-sync",
        state="open",
    )
    add(7, "server", "merge", "a" * 40, 6, pr=184, branch="feat/invoice-sync")
    add(8, "app", "branch", "fix/rounding", 2)
    for i in range(10, 380):
        add(i, "api", "branch", f"archive/item-{i}", 4, state="missing")
    return {
        "me": people[0],
        "people": people,
        "repos": repos,
        "areas": areas,
        "revision": 5,
        "unread": 3,
        "ai_unread": 1,
        "limits": {"body": 16000, "title": 160},
    }


def threads(now):
    rows = []
    for i, (kind, title, author, area, snippet, minutes) in enumerate(
        [
            (
                "question",
                "When should we sync invoice totals?",
                "sam",
                6,
                "I’d update the total on the next refresh.",
                2,
            ),
            (
                "decision",
                "Rounding defaults",
                "riley",
                8,
                "Two decimals work for every currency we support.",
                19,
            ),
            (
                "note",
                "Staging build is ready",
                "atlas",
                4,
                "The new response fields are in place.",
                46,
            ),
            (
                "question",
                "Who has the latest customer list?",
                "alex",
                1,
                "I’m missing two of the new accounts.",
                70,
            ),
            (
                "note",
                "Reader view keyboard shortcuts",
                "sam",
                3,
                "Added a shortcut for the previous invoice.",
                135,
            ),
            (
                "decision",
                "Keep the old export format",
                "riley",
                2,
                "Let’s support both for this release.",
                216,
            ),
            (
                "note",
                "Monthly report",
                "riley-ai",
                1,
                "Friday’s summary is ready for review.",
                420,
            ),
            (
                "question",
                "Can we cache the roster?",
                "sam-ai",
                4,
                "What should the expiry be?",
                930,
            ),
        ],
        1,
    ):
        msgs = [
            {
                "id": i * 10,
                "author": author,
                "body": snippet,
                "created_at": now - minutes * 60,
                "to": [],
            }
        ]
        if i == 1:
            msgs = [
                {
                    "id": 10 + j,
                    "author": a,
                    "body": b,
                    "created_at": now - 60 * m,
                    "to": ["alex"] if not j else [],
                }
                for j, (a, b, m) in enumerate(
                    [
                        (
                            "riley",
                            "@alex Should we show a new total as soon as the event arrives, or wait for the next refresh?\n\nI can see a small jump when two people edit the same invoice.",
                            32,
                        ),
                        (
                            "alex",
                            "Can we use the same clock as the ledger? That should keep the preview and the saved total in step.",
                            24,
                        ),
                        (
                            "atlas",
                            "The branch already passes `revision_id` with each total. The client can use it without another request.",
                            11,
                        ),
                        (
                            "sam",
                            snippet
                            + " That gives us a predictable point to switch, even on a slow connection.",
                            2,
                        ),
                    ]
                )
            ]
        rows.append(
            {
                "id": i,
                "title": title,
                "kind": kind,
                "status": "resolved" if i == 6 else "open",
                "author": msgs[0]["author"],
                "area_ids": [area],
                "to": msgs[0]["to"],
                "snippet": snippet,
                "created_at": msgs[0]["created_at"],
                "updated_at": msgs[-1]["created_at"],
                "version": 2,
                "last_message_id": msgs[-1]["id"],
                "reply_count": len(msgs) - 1,
                "last_author": author,
                "pinned": i == 2,
                "unread": i in (1, 2, 4),
                "ai_unread": i == 3,
                "following": True,
                "accepted_id": None,
                "claimed_by": None,
                "claim_until": None,
                "messages": msgs,
            }
        )
    return rows


class Site:
    def __init__(self, page):
        self.page = page
        self.now = int(time())
        self.data = sample(self.now)
        self.rows = threads(self.now)
        self.calls = []
        self.handlers = {}
        self.polls = []
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on(
            "console",
            lambda m: (
                self.errors.append(m.text)
                if m.type == "error" and "server responded with a status" not in m.text
                else None
            ),
        )
        page.route("**/*", self.route)
        page.set_default_timeout(7000)

    def route(self, route):
        req = route.request
        if not req.url.startswith(ROOT):
            self.errors.append("Non-local request")
            return route.abort()
        u = urlsplit(req.url)
        if not u.path.startswith("/crew/api/"):
            path = (WEB / (u.path[6:] or "index.html")).resolve()
            if not path.is_relative_to(WEB) or not path.is_file():
                return route.fulfill(status=404, body="Missing web asset")
            return route.fulfill(
                path=path,
                headers={"Content-Security-Policy": CSP},
                content_type={
                    ".js": "text/javascript",
                    ".ttf": "font/ttf",
                    ".css": "text/css",
                    ".html": "text/html",
                    ".svg": "image/svg+xml",
                }[path.suffix],
            )
        key = u.path[10:]
        args = (
            req.post_data_json
            if req.method == "POST"
            else {k: v[0] for k, v in parse_qs(u.query).items()}
        )
        self.calls.append((key, args))
        if key in self.handlers:
            return self.handlers[key](route, args)
        if key == "changes":
            self.polls.append(route)
            return
        if key == "bootstrap":
            return route.fulfill(json=self.data)
        if key == "threads" and req.method == "GET":
            rows = self.rows
            if args.get("unread") == "true":
                rows = [r for r in rows if r["unread"]]
            if args.get("q"):
                rows = [r for r in rows if args["q"].lower() in r["title"].lower()]
            if args.get("area"):
                rows = [r for r in rows if int(args["area"]) in r["area_ids"]]
            start = int(args.get("offset", 0))
            end = start + int(args.get("limit", 40))
            return route.fulfill(
                json={
                    "items": [{k: v for k, v in r.items() if k != "messages"} for r in rows[start:end]],
                    "total": len(rows),
                    "revision": self.data["revision"],
                    "unread": 3,
                    "ai_unread": 1,
                }
            )
        for row in self.rows:
            if key == f"threads/{row['id']}":
                return route.fulfill(json=row)
        self.errors.append("Unexpected API call: " + key)
        return route.fulfill(status=400, json={"detail": "Unexpected API call"})

    def open(self, fragment=""):
        self.page.goto(ROOT + fragment)

    def shot(self, name):
        if not OUT:
            return
        self.page.evaluate("document.fonts.ready")
        self.page.screenshot(path=Path(OUT) / (name + ".png"), animations="disabled", timeout=15000)

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            channel="chrome", headless=True, args=["--disable-background-networking", "--no-first-run"]
        )
        yield b
        b.close()


@pytest.fixture
def site(browser):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
    s = Site(context.new_page())
    yield s
    context.close()
    assert not s.errors, s.errors
