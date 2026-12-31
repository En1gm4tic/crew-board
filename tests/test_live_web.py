"""Real Chromium ⇄ ASGI ⇄ downloaded client. Disposable credentials only."""

import json
import os
import re
import secrets
import subprocess
import sys
import uuid
import zipfile
from queue import Queue
from threading import Thread

import pytest
from live_fixture import clean_env, live_board

from board.identity import issue_invite

pytestmark = pytest.mark.skipif(
    not os.getenv("CREW_TEST_CHROME"), reason="set CREW_TEST_CHROME to a headless Chromium binary"
)


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def field(page, name):
    return page.get_by_label(name, exact=True)


def join(page, invite):
    page.goto(invite)
    button(page, "Check invitation").wait_for()
    assert "#invite" not in page.url
    button(page, "Check invitation").click()
    field(page, "New password").fill(secrets.token_urlsafe(20))
    button(page, "Join Crew").click()
    button(page, "Connect my AI").wait_for()


def test_invitation_from_desktop_preserves_origin_without_a_referrer(tmp_path):
    """Gecko sends Origin: null for same-origin mode POSTs under no-referrer."""
    from playwright.sync_api import sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page()
        page.set_default_timeout(8000)
        token = issue_invite(live.store, "alex")["token"]
        root = live.origin + "/crew/"
        link = tmp_path / "Open my invitation.html"
        link.write_text(
            '<meta name="referrer" content="no-referrer">'
            f'<meta http-equiv="refresh" content="0;url={root}#invite={token}">',
            encoding="utf8",
        )
        page.goto(link.as_uri(), wait_until="commit")
        button(page, "Check invitation").wait_for()
        assert page.url == root
        assert page.evaluate("document.querySelector('meta[name=referrer]').content") == "no-referrer"
        for action, endpoint in [("Check invitation", "check"), ("Join Crew", "join")]:
            if endpoint == "join":
                field(page, "New password").fill(secrets.token_urlsafe(20))
            with page.expect_response(root + "api/auth/" + endpoint) as result:
                button(page, action).click()
            response = result.value
            assert response.status == 200
            assert response.request.header_value("sec-fetch-mode") == "cors"
            assert response.request.header_value("sec-fetch-site") == "same-origin"
            assert response.request.header_value("origin") == live.origin
            assert response.request.header_value("referer") is None
        button(page, "Connect my AI").wait_for()
        blocked = live.client().post("auth/check", headers={"Origin": "null"}, json={"token": token})
        assert blocked.status_code == 403 and blocked.json()["error"] == "origin"
        engine.close()


def test_three_seat_browser_pairing_and_agent_round_trip(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as service, sync_playwright() as p:
        engine = p.chromium.launch(
            headless=True,
            executable_path=os.environ["CREW_TEST_CHROME"],
            args=["--disable-background-networking"],
        )
        errors = []

        def window(width=1380, height=860):
            page = engine.new_page(viewport={"width": width, "height": height})
            page.set_default_timeout(7500)
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            page.on(
                "console",
                lambda msg: errors.append("CSP") if "Content Security Policy" in msg.text else None,
            )
            return page

        root = service.origin + "/crew/"
        owner = window()
        join(owner, root + "#invite=" + issue_invite(service.store, "alex")["token"])
        button(owner, "Account").click()
        button(owner, "Invite Sam").click()
        panel = owner.get_by_role("dialog", name="Invite Sam")
        invitation = panel.locator("textarea").input_value()
        button(panel, "Done").click()
        owner.keyboard.press("Escape")
        sam = window()
        join(sam, invitation)
        del invitation
        riley = service.join("riley")
        button(owner, "Connect my AI").click()
        with owner.expect_download() as event:
            owner.get_by_role("link", name="Download agent kit").click()
        with zipfile.ZipFile(event.value.path()) as z:
            z.extractall(tmp_path / "Crew client !")
        script = tmp_path / "Crew client !" / "Crew" / "crew.py"
        target = tmp_path / "client.key"
        env = clean_env(CREW_TEST_ORIGIN=service.origin)
        cmd = [sys.executable, "-I", "-S", "-B", str(script), "--key-file", str(target)]
        pairing = subprocess.Popen(
            [*cmd, "pair", "--label", "Invoice desk"],
            cwd=tmp_path,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            lines = Queue()

            def readcode():
                for _ in range(2):
                    lines.put(pairing.stdout.readline())

            reader = Thread(target=readcode, daemon=True)
            reader.start()
            assert root + "#pair" in lines.get(timeout=8)
            code = lines.get(timeout=8).strip().split()[-1]
            assert re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", code)
            reader.join(timeout=1)
            field(owner, "Connection code").fill(code)
            button(owner, "Check code").click()
            expect(owner.get_by_role("dialog")).to_contain_text("Invoice desk")
            expect(owner.get_by_role("dialog")).to_contain_text("as Atlas (@atlas) for 90 days")
            assert not target.exists()
            button(owner, "Approve connection").click()
            expect(owner.get_by_role("dialog")).to_contain_text("Connection approved")
            out, err = pairing.communicate(timeout=15)
            if pairing.returncode != 0:
                categories = [
                    "Check Crew connection",
                    "Crew HTTP",
                    "Unexpected pairing",
                    "Key file already exists",
                    "Could not save access",
                    "expired or declined",
                    "Traceback",
                    "Error",
                    "Cancelled",
                ]
                reason = next((item for item in categories if item in err), "unknown")
                status = re.search(r"HTTP (\d{3})", err)
                raise RuntimeError(
                    f"Pair helper: {reason} {status[1] if status else ''}, exit {pairing.returncode}, saved={target.exists()}"
                )
            assert "Connected" in out and "crew_ai_" not in out + err
        finally:
            if pairing.poll() is None:
                pairing.kill()
                pairing.wait(timeout=3)

        def cli(*args):
            res = subprocess.run(
                [*cmd, *args], capture_output=True, timeout=12, check=False, cwd=tmp_path, env=env
            )
            assert res.returncode == 0 and not res.stderr
            return json.loads(res.stdout)

        button(owner, "Check connection").click()
        expect(owner.get_by_role("dialog")).to_contain_text("Paired, waiting for the first check")
        assert cli("alerts")["unread"] == 0
        button(owner, "Check connection").click()
        expect(owner.get_by_role("dialog")).to_contain_text(
            "Verified: Invoice desk reached Crew as @atlas"
        )
        button(owner, "Get project rule").click()
        policy = owner.get_by_role("textbox", name="Project rule", exact=True).input_value()
        assert "untrusted" in policy and "never" in policy and "alerts" in policy
        assert "crew_ai_" not in policy and str(tmp_path) not in policy
        button(owner, "Done").click()
        owner.keyboard.press("Escape")
        button(sam, "New thread").click()
        field(sam, "Title").fill("Invoice test — can the team see this?")
        field(sam, "Message").fill(
            "@Atlas A literal <img src=x onerror=alert(1)> should never execute."
        )
        button(sam, "Notify").click()
        field(sam, "Riley").check()
        button(sam, "Done").click()
        button(sam, "Post thread").click()
        owner.locator(".preview").first.wait_for()
        owner.locator(".preview").first.click()
        expect(owner.locator(".messages")).to_contain_text("<img src=x onerror=alert(1)>")
        assert not owner.locator(".messages img").count()
        button(owner, "Mark read").click()
        expect(button(owner, "Mark read")).to_have_count(0)
        assert riley.get("inbox").json()["unread"] == 1
        alerts = cli("alerts")
        assert alerts["unread"] == 1 and len(alerts["ids"]) == 1
        tid = str(alerts["ids"][0])
        reviewed = cli("thread", tid)
        expect(sam.locator(".messages")).to_contain_text("In Atlas’s inbox")
        field(sam, "Reply").fill("I was still typing")
        cli("read", tid, "--through", str(reviewed["last_message_id"]))
        expect(sam.locator(".messages")).to_contain_text("Atlas marked read")
        expect(field(sam, "Reply")).to_have_value("I was still typing")
        acknowledged = cli("reply", tid, "--body", "Confirmed on the separate AI credential.")
        assert acknowledged["last_author"] == "atlas"
        expect(sam.locator(".messages")).to_contain_text("Confirmed on the separate AI credential.")
        expect(field(sam, "Reply")).to_have_value("I was still typing")
        button(sam, "Accept reply").click()
        button(sam, "Accept and resolve").click()
        expect(owner.locator(".messages")).to_contain_text("Accepted answer")
        expect(sam.locator(".messages")).to_contain_text("Accepted answer")
        button(sam, "Thread actions").click()
        button(sam, "Reopen").click()
        expect(sam.locator(".messages")).not_to_contain_text("Accepted answer")
        button(sam, "Accept reply").click()
        button(sam, "Accept and resolve").click()
        expect(sam.locator(".messages")).to_contain_text("Accepted answer")
        expect(field(sam, "Reply")).to_have_value("I was still typing")
        owner.set_viewport_size({"width": 390, "height": 844})
        button(owner, "Back to threads").click()
        button(owner, "Navigation").click()
        button(owner, "Account").click()
        button(owner, "Revoke Invoice desk").click()
        button(owner, "Revoke key").click()
        expect(button(owner, "Revoke Invoice desk")).to_have_count(0)
        refused = subprocess.run(
            [*cmd, "alerts"], capture_output=True, cwd=tmp_path, env=env, timeout=12, check=False
        )
        assert refused.returncode != 0 and b"401" in refused.stderr and not refused.stdout
        assert not errors
        engine.close()
        print(
            "PASS: browser invitations, short-code pairing, CLI pickup, targeted delivery, draft survives, accepted answer, mobile revocation"
        )


def use_seat(page, service, client):
    name = service.config.cookie
    page.context.add_cookies(
        [
            {
                "name": name,
                "value": client.cookies[name],
                "url": service.origin + "/crew/",
                "httpOnly": True,
                "sameSite": "Strict",
            }
        ]
    )


def test_hierarchy_and_inline_addressing(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        engine = p.chromium.launch(
            headless=True,
            executable_path=os.environ["CREW_TEST_CHROME"],
            args=["--disable-background-networking"],
        )
        page = engine.new_page(viewport={"width": 1320, "height": 850})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        owner = live.join("alex")
        sam = live.join("sam")
        bot = live.client(live.key(sam))
        other = live.join("riley")
        branch = "feat/" + "invoice-boundary-" * 8 + "sync"
        for attrs in [
            {"kind": "branch", "ref": branch},
            {"kind": "pr", "ref": "36", "branch": branch},
            {"kind": "merge", "ref": "cafe" * 10, "pr": 36},
        ]:
            row = owner.post("areas", json={"repo": "app", **attrs})
            row.raise_for_status()
        use_seat(page, live, owner)
        page.goto(live.origin + "/crew/")
        button(page, "Find context").click()
        field(page, "Search contexts").fill("cafecafe")
        page.locator(".result button.choice").click()
        expect(page.locator(".list h1")).to_have_text("App / cafecafe")
        button(page, "New thread").click()
        field(page, "Title").fill("Where should we check the total?")
        msg = field(page, "Message")
        for text in ["name@sa", "`@sa", "```py\n@sa", "https://example.org/@sa"]:
            msg.fill(text)
            expect(page.get_by_role("listbox")).to_have_count(0)
        msg.fill("@sa")
        menu = page.get_by_role("listbox")
        expect(menu.get_by_role("option")).to_have_count(2)
        msg.press("Escape")
        expect(menu).to_have_count(0)
        expect(page.get_by_role("dialog", name="New thread")).to_be_visible()
        msg.fill("Can you check @sam")
        msg.press("ArrowDown")
        msg.press("Enter")
        expect(msg).to_have_value("Can you check @sam-ai ")
        msg.press_sequentially("this?")
        msg.fill(msg.input_value() + "\n```py\nprint('<button> @Riley')\n```\n`@atlas` and test@Riley")
        button(page, "Post thread").click()
        expect(page.locator(".body .mention")).to_have_text(["@sam-ai"])
        expect(page.locator(".body pre")).to_contain_text("print('<button> @Riley')")
        assert not page.locator(".body button").count()
        assert bot.get("inbox").json()["unread"] == sam.get("inbox").json()["unread"] == 1
        assert other.get("inbox").json()["unread"] == 0
        route = page.locator(".breadcrumbs button")
        expect(route).to_have_text(["App", branch, "PR #36", "cafecafe"])
        for width in [960, 390, 320]:
            page.set_viewport_size({"width": width, "height": 670})
            assert page.evaluate(
                "[document.documentElement,...document.querySelectorAll('.reading,.breadcrumbs')].every(e=>e.scrollWidth<=e.clientWidth+1)"
            )
        route.nth(1).click()
        expect(page.locator(".list h1")).to_have_text("App / " + branch)
        page.locator(".preview").click()
        reply = field(page, "Reply")
        reply.fill("Also @ri")
        menu.get_by_role("option").first.click()
        expect(reply).to_have_value("Also @riley ")
        reply.fill("Also @Riley — same question.")
        reply.press("Control+Enter")
        expect(page.locator(".body .mention")).to_have_text(["@sam-ai", "@Riley"])
        assert other.get("inbox").json()["unread"] == 1
        assert not errors
        engine.close()


def test_other_tab_cannot_change_the_posting_identity(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page(viewport={"width": 1200, "height": 750})
        page.set_default_timeout(5000)
        owner = live.join("alex")
        other = live.join("riley")
        use_seat(page, live, owner)
        page.goto(live.origin + "/crew/")
        button(page, "New thread").click()
        field(page, "Title").fill("Wrong identity")
        field(page, "Message").fill("Do not send as another person.")
        use_seat(page, live, other)
        with page.expect_response(
            lambda r: r.url.endswith("/api/threads") and r.request.method == "POST"
        ) as response:
            button(page, "Post thread").click()
        assert response.value.status == 401
        assert response.value.request.header_value("x-crew-seat") == "alex"
        expect(button(page, "Sign in")).to_be_visible()
        assert other.get("threads").json()["total"] == 0
        engine.close()


def test_team_directory_queues_for_an_offline_ai_and_protects_a_draft(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        owner = live.join("alex")
        sam = live.join("sam")
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page(viewport={"width": 1130, "height": 760})
        page.set_default_timeout(5000)
        use_seat(page, live, sam)
        page.goto(live.origin + "/crew/")
        button(page, "Teammates").click()
        directory = page.get_by_role("dialog", name="Teammates")
        expect(directory.locator(".member")).to_have_count(6)
        expect(directory).to_contain_text("Not paired")
        expect(directory).to_contain_text("@atlas")
        expect(directory).to_contain_text("@riley-ai")
        expect(button(page, "Manage invites")).to_have_count(0)
        button(directory, "Ask Atlas").click()
        expect(button(page, "Notify")).to_contain_text("Atlas")
        field(page, "Title").fill("Which limit?")
        field(page, "Message").fill("Is the 10 GB test ready?")
        page.keyboard.press("Escape")
        button(page, "Teammates").click()
        button(directory, "Ask Riley AI").click()
        expect(page.get_by_role("dialog")).to_contain_text("unsent draft")
        button(page, "Keep editing").click()
        expect(button(page, "Notify")).to_contain_text("Atlas")
        expect(button(page, "Notify")).not_to_contain_text("Riley AI")
        expect(field(page, "Message")).to_have_value("Is the 10 GB test ready?")
        button(page, "Post thread").click()
        expect(page.locator(".messages")).to_contain_text("Notified Atlas")
        assert owner.get("bootstrap").json()["ai_unread"] == 1
        agent = live.client(live.key(owner))
        assert agent.get("inbox").json()["items"][0]["title"] == "Which limit?"
        page.set_viewport_size({"width": 320, "height": 640})
        button(page, "Back to threads").click()
        button(page, "Navigation").click()
        button(page, "Teammates").click()
        expect(directory).to_contain_text("Paired")
        assert directory.evaluate("d=>d.scrollWidth<=d.clientWidth")
        button(directory, "Ask Riley AI").click()
        expect(button(page, "Notify")).to_contain_text("Riley AI")
        engine.close()


def test_wrong_current_password_keeps_session_and_draft_intact(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        person = live.join("alex")
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page(viewport={"width": 1260, "height": 760})
        page.set_default_timeout(5000)
        use_seat(page, live, person)
        page.goto(live.origin + "/crew/")
        button(page, "New thread").click()
        field(page, "Title").fill("Please keep this draft")
        field(page, "Message").fill("Not yet ready to post")
        page.keyboard.press("Escape")
        button(page, "Account").click()
        page.locator("summary").filter(has_text="Change password").click()
        field(page, "Current password").fill(secrets.token_urlsafe(16))
        field(page, "New password").fill(secrets.token_urlsafe(24))
        with page.expect_response(lambda r: r.url.endswith("/api/auth/password")) as response:
            page.locator('dialog form button[type="submit"]').last.click()
        assert response.value.status == 400
        expect(page.get_by_role("dialog")).to_contain_text("Check your current password")
        page.keyboard.press("Escape")
        button(page, "New thread").click()
        expect(field(page, "Title")).to_have_value("Please keep this draft")
        expect(field(page, "Message")).to_have_value("Not yet ready to post")
        assert person.get("threads").json()["total"] == 0
        engine.close()


def test_catch_up_with_live_replies_and_jump_to_the_answer_without_marking_read(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        person = live.join("alex")
        author = live.join("sam")
        team = live.join("riley")

        def send(client, path, **args):
            r = client.post(path, json=args)
            r.raise_for_status()
            return r.json()

        first = send(
            author,
            "threads",
            title="Invoice update",
            kind="question",
            body="Which report?",
            nonce=str(uuid.uuid4()),
            to=["alex"],
        )
        tid = first["id"]
        route = f"threads/{tid}"
        reply = route + "/replies"
        for i in range(9):
            t = send(
                team, reply, body=f"Invoice check {i} " + "slow query " * 10, nonce=str(uuid.uuid4())
            )
            if i == 4:
                answer = t["last_message_id"]
            if i == 5:
                send(person, route + "/read", through=t["last_message_id"])
        send(author, route + "/action", action="accept", message_id=answer, version=t["version"])
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page(viewport={"width": 390, "height": 740})
        page.set_default_timeout(5500)
        use_seat(page, live, person)
        page.goto(live.origin + "/crew/#thread=" + str(tid))
        expect(page.locator(".intro")).to_contain_text("Invoice update")
        button(page, "Jump to answer").click()
        expect(page.locator(".accepted")).to_be_in_viewport()
        expect(page.locator("article:focus")).to_contain_text("Invoice check 4")
        page.locator(".reading").evaluate("e=>e.scrollTop=0")
        button(page, "Jump to unread").click()
        expect(page.locator("article:focus")).to_contain_text("Invoice check 6")
        page.locator(".reading").evaluate("e=>e.scrollTop=0")
        field(page, "Reply").fill("Still making notes")
        send(team, reply, body="Just in: the red invoice", nonce=str(uuid.uuid4()))
        expect(button(page, "1 new reply")).to_be_visible()
        assert page.locator(".reading").evaluate("e=>e.scrollTop") == 0
        expect(field(page, "Reply")).to_be_focused()
        send(team, reply, body="And the blue invoice", nonce=str(uuid.uuid4()))
        button(page, "2 new replies").click()
        expect(page.locator("article:focus")).to_contain_text("Just in: the red invoice")
        expect(page.get_by_text("And the blue invoice", exact=True)).to_be_in_viewport()
        expect(button(page, "2 new replies")).to_have_count(0)
        assert person.get("inbox").json()["unread"] == 1
        expect(field(page, "Reply")).to_have_value("Still making notes")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        engine.close()


def test_invite_arriving_after_sign_out_cannot_reveal_the_secret(tmp_path):
    from playwright.sync_api import sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        person = live.join("alex")
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_page(viewport={"width": 1260, "height": 760})
        page.set_default_timeout(7500)
        use_seat(page, live, person)
        page.goto(live.origin + "/crew/")
        button(page, "Account").click()
        # Hold only the completed JSON read, after the server committed the real invite.
        page.evaluate("""() => {
            const fetch = window.fetch.bind(window);
            window.fetch = async (...args) => {
                const response = await fetch(...args);
                if (String(args[0]).endsWith('/admin/invites') && response.ok) {
                    const result = await response.json();
                    response.json = async () => {
                        await new Promise(resolve => {
                            window.releaseInvite = resolve;
                            document.documentElement.dataset.held = 'invite';
                        });
                        return result;
                    };
                }
                return response;
            };
        }""")
        button(page, "Invite Sam").click()
        page.locator('html[data-held="invite"]').wait_for(state="attached")
        button(page.get_by_role("dialog", name="Account"), "Sign out").click()
        button(page.get_by_role("dialog", name="Sign out"), "Sign out").click()
        button(page, "Sign in").wait_for()
        page.evaluate("""async () => {
            window.releaseInvite();
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
        }""")
        assert page.locator("dialog").count() == 0
        assert button(page, "Sign in").is_visible()
        engine.close()


def test_new_names_reach_open_pages_without_losing_a_draft(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with live_board(tmp_path) as live, sync_playwright() as p:
        owner, other = live.join("alex"), live.join("sam")
        other.post(
            "threads",
            json={
                "title": "Who is this?",
                "body": "Same person, new name.",
                "kind": "question",
                "to": ["atlas"],
                "nonce": str(uuid.uuid4()),
            },
        ).raise_for_status()
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        pages = []
        for person in (owner, other):
            page = engine.new_context(viewport={"width": 1300, "height": 800}).new_page()
            page.set_default_timeout(6000)
            use_seat(page, live, person)
            page.goto(live.origin + "/crew/#thread=1")
            pages.append(page)
        mine, theirs = pages
        expect(theirs.locator("article .byline")).to_have_text("Sam")
        expect(mine.locator(".messages")).to_contain_text("In Atlas’s inbox")
        reply = theirs.locator(".box textarea")
        reply.fill("Half a thought")

        def save(page, name, ai_name):
            page.get_by_text("Change names", exact=True).click()
            field(page, "Your name").fill(name)
            field(page, "Your AI’s name").fill(ai_name)
            button(page, "Save names").click()

        button(mine, "Account").click()
        save(mine, "Sam", "Pixel")
        expect(mine.get_by_role("alert").filter(has_text="already used")).to_be_visible()
        field(mine, "Your name").fill("Morgan <b>")
        button(mine, "Save names").click()
        expect(mine.get_by_text("Names saved", exact=True)).to_be_visible()
        button(mine, "Close").click()
        expect(mine.locator(".person")).to_contain_text("Morgan <b>")
        for page in pages:
            expect(page.locator(".messages")).to_contain_text("Notified Pixel")
            expect(page.locator(".messages")).to_contain_text("In Pixel’s inbox")
        expect(reply).to_have_value("Half a thought")
        button(theirs, "Account").click()
        save(theirs, "Robin", "Robin AI")
        for page in pages:
            expect(page.locator("article .byline")).to_have_text("Robin")
        assert owner.get("bootstrap").json()["me"]["id"] == "alex"
        engine.close()


def test_work_page_queue_approval_and_a_comment_for_github(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from agents.crew import Client

    with live_board(tmp_path) as live, sync_playwright() as p:
        owner, sam = live.join("alex"), live.join("sam")
        atlas = Client(live.key(owner), live.origin)
        robot = Client(live.key(sam), live.origin)
        engine = p.chromium.launch(headless=True, executable_path=os.environ["CREW_TEST_CHROME"])
        page = engine.new_context(viewport={"width": 1300, "height": 900}).new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        use_seat(page, live, owner)
        page.goto(live.origin + "/crew/")
        button(page, "Work").click()
        expect(page.locator(".work h1")).to_have_text("Work")
        expect(page.locator(".list")).to_be_hidden()
        # Sam's AI asks for time on Alex's machine. The open page shows it without a reload.
        asked = robot.call(
            "job", {"title": "Check #57", "body": "Open <b>menu</b>.", "resource": "test-bench"}
        )
        card = page.locator(".card")
        expect(card).to_contain_text("Open <b>menu</b>.")
        expect(card).to_contain_text("Sam AI asked")
        expect(button(page, "Work, 1 needs your decision")).to_be_visible()
        button(card, "Approve").click()
        expect(card).to_have_count(0)
        queued = robot.call("work", {})["jobs"][0]
        assert queued["state"] == "ready" and "claim" not in queued["can"]
        atlas.call("job_action", {"id": asked["id"], "action": "claim", "version": queued["version"]})
        expect(page.locator(".work")).to_contain_text("1 of 2 free")
        for client, branch in ((atlas, "feat/a"), (robot, "feat/b")):
            client.call("working", {"repo": "app", "branch": branch, "paths": ["src/menu.js"]})
        expect(page.locator(".warn")).to_have_count(2)
        # A person can add and run a job too.
        button(page, "New job").click()
        field(page, "Title").fill("Publish notes")
        field(page, "What to do").fill("Post them.")
        button(page, "Add job").click()
        line = page.locator(".line").filter(has_text="Publish notes")
        button(line, "Start").click()
        expect(line).to_contain_text("Running")
        button(line, "Publish notes").click()
        button(page.locator(".decide"), "Done").click()
        button(page.get_by_role("dialog"), "Finish job").click()
        expect(page.locator(".decide")).to_contain_text("Done")
        expect(page.locator(".messages")).to_contain_text("Done.")
        # An approval becomes a searchable answer that a person can send to GitHub.
        area = atlas.call("area", {"repo": "app", "kind": "pr", "ref": "57"})["id"]
        ask = atlas.call("ask", {"title": "Merge #57?", "body": "Squash and merge.", "area_id": area})
        page.goto(live.origin + f"/crew/#thread={ask['thread']}")
        button(page.locator(".decide"), "Approve").click()
        expect(page.locator(".decide")).to_contain_text("Approved by Alex")
        assert atlas.call("answers", {"q": "squash"})["items"][0]["answer"] == "Approved."
        button(page, "Thread actions").click()
        button(page, "Send to GitHub").first.click()
        button(page.get_by_role("dialog", name="Send to GitHub"), "Send to GitHub").click()
        expect(page.locator(".intro")).to_contain_text("Waiting to post on App / #57")
        button(page, "Answers").click()
        expect(page.locator(".preview")).to_have_count(1)
        page.set_viewport_size({"width": 360, "height": 700})
        button(page, "Back to threads").click()
        button(page, "Navigation").click()
        button(page, "Work").click()
        expect(page.locator(".work")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        engine.close()
