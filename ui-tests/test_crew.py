from playwright.sync_api import expect

expect.set_options(timeout=7000)


def test_inbox(site):
    site.open()
    p = site.page
    expect(p.get_by_role("heading", name="My inbox")).to_be_visible()
    expect(p.get_by_role("heading", name=site.rows[0]["title"])).to_be_visible()
    expect(p.get_by_role("article")).to_have_count(4)
    assert not any(k.endswith("/read") for k, a in site.calls)
    assert p.evaluate("document.fonts.check('16px Plex')")
    site.shot("inbox")
    p.get_by_text(site.rows[1]["title"], exact=True).first.click()
    expect(p.get_by_role("heading", name=site.rows[1]["title"])).to_be_visible()
    assert p.url.endswith("#thread=2")


def test_phone_navigation(site):
    p = site.page
    p.set_viewport_size({"width": 390, "height": 844})
    site.open()
    site.button("Navigation").click()
    site.shot("phone-nav")
    site.button("All threads").click()
    p.get_by_role("searchbox").fill("invoice")
    expect(p.locator(".preview")).to_have_count(1)
    p.get_by_text(site.rows[0]["title"], exact=True).first.click()
    expect(p.get_by_role("article")).to_have_count(4)
    expect(p.get_by_role("searchbox")).not_to_be_visible()
    assert p.evaluate("document.documentElement.scrollWidth === innerWidth")
    site.shot("phone-thread")
    p.go_back()
    expect(p.get_by_role("searchbox")).to_have_value("invoice")
    p.get_by_role("searchbox").clear()
    site.button("Filters").click()
    p.get_by_label("Thread type").select_option("decision")
    p.get_by_label("Status", exact=True).select_option("resolved")
    site.button("Apply filters").click()
    site.button("Unread").click()
    expect(p.locator(".preview")).to_have_count(3)
    args = [a for k, a in site.calls if k == "threads"][-1]
    assert (args["view"], args["kind"], args["status"], args["unread"]) == (
        "all",
        "decision",
        "resolved",
        "true",
    )
    site.shot("phone-list")


def test_decisions_lead_the_inbox(site):
    p = site.page
    ask = {
        "id": 3,
        "thread": 4,
        "title": "Send the customer list?",
        "body": "It has two new accounts.",
        "requester": "atlas",
        "created_at": site.now - 60,
        "can_decide": True,
    }
    others = {**ask, "id": 4, "thread": 5, "title": "Someone else decides", "can_decide": False}
    site.data["waiting"] = 1
    site.handlers["work"] = lambda r, a: r.fulfill(json={"asks": [ask, others], "jobs": []})
    site.open()
    expect(p.get_by_role("heading", name="Needs your decision", exact=True)).to_be_visible()
    expect(p.locator(".preview").first).to_contain_text("Atlas asks: It has two new accounts.")
    # The request stands in for its own thread, so the same item is never listed twice.
    expect(p.locator('.preview[data-id="4"]')).to_have_count(1)
    expect(p.get_by_text("Someone else decides")).to_have_count(0)
    expect(site.button("Work, 1 needs your decision")).to_be_visible()
    site.button("All threads").click()
    expect(p.locator(".list h1")).to_have_text("All threads")
    expect(p.get_by_role("heading", name="Needs your decision", exact=True)).to_have_count(0)


def test_a_read_request_keeps_its_place_without_a_dot(site):
    p = site.page
    ask = {
        "id": 3,
        "thread": 1,
        "title": site.rows[0]["title"],
        "body": "Which copy?",
        "requester": "atlas",
        "created_at": site.now - 60,
        "can_decide": True,
    }
    site.data["waiting"] = 1
    site.handlers["work"] = lambda r, a: r.fulfill(json={"asks": [ask], "jobs": []})
    site.rows[0]["unread"] = True
    site.open()
    row = p.locator('.preview[data-id="1"]')
    expect(row.locator(".dot")).to_have_count(1)
    site.handlers["threads/1/read"] = lambda r, a: (
        site.rows[0].update(unread=False),
        r.fulfill(json={"ok": True}),
    )
    site.button("Mark read").click()
    # The dots always add up to the unread count. The request waits until it is answered.
    expect(row.locator(".dot")).to_have_count(0)
    expect(row).to_contain_text("Atlas asks: Which copy?")


def work_page(site, jobs):
    return {
        "resources": [
            {
                "id": "test-bench",
                "name": "Test bench",
                "owner": "alex",
                "slots": 2,
                "free": 1,
                "holds": [],
                "next": None,
            }
        ],
        "jobs": jobs,
        "recent": [],
        "asks": [],
        "working": [],
    }


def test_work_keeps_keyboard_focus_and_one_item_per_request(site):
    p = site.page

    def job(id, state, *can):
        return {
            "id": id,
            "thread": id,
            "title": f"Job {id}",
            "body": "Body",
            "resource": "test-bench",
            "state": state,
            "creator": "sam-ai",
            "assignee": None,
            "worker": None,
            "until": None,
            "version": 1,
            "waiting_for": [],
            "created_at": site.now,
            "updated_at": site.now,
            "can": list(can),
        }

    first = job(1, "proposed", "approve", "decline", "up", "down")
    second = job(2, "proposed", "approve", "decline", "up", "down")
    # The team owner may approve for somebody else, but nobody is waiting for her.
    theirs = {**job(3, "proposed", "approve", "decline", "up", "down"), "resource": "press"}
    site.data["resources"] = [
        {"id": "test-bench", "name": "Test bench", "owner": "alex", "slots": 2},
        {"id": "press", "name": "Press", "owner": "riley", "slots": 1},
    ]
    site.data["waiting"] = 2
    jobs = [first, second, theirs]
    site.handlers["work"] = lambda r, a: r.fulfill(json=work_page(site, jobs))
    site.handlers["prs"] = lambda r, a: r.fulfill(json={"items": []})

    def approve(route, args):
        jobs.remove(first)
        route.fulfill(json=first)

    site.handlers["jobs/1/action"] = approve
    site.open("#work")
    expect(p.locator(".card")).to_have_count(2)
    expect(p.locator(".job").first).to_contain_text("Waiting for your decision above")
    expect(p.locator(".job").last).to_contain_text("Waiting for Riley to approve")
    expect(p.get_by_role("heading", name="Waiting for others 1")).to_be_visible()
    # A move that would change nothing is not offered.
    expect(p.locator(".job").first.get_by_role("button", name="Move up")).to_have_count(0)
    expect(p.locator(".job").first.get_by_role("button", name="Move down")).to_have_count(1)
    p.locator(".card").first.get_by_role("button", name="Approve").focus()
    p.keyboard.press("Enter")
    expect(p.locator(".card")).to_have_count(1)
    # Focus leaves with the answered request. A second Enter must not approve the next one.
    expect(p.get_by_role("heading", name="Needs your decision")).to_be_focused()
    p.keyboard.press("Enter")
    assert [k for k, _ in site.calls if k.endswith("/action")] == ["jobs/1/action"]


def test_a_lost_connection_shows_at_once(site):
    site.open()
    p = site.page
    expect(p.get_by_role("article")).to_have_count(4)
    p.evaluate("dispatchEvent(new Event('offline'))")
    expect(p.locator(".connection")).to_have_text("Updates paused. Reconnecting…")
    with p.expect_request("**/api/changes?*wait=0"):
        p.evaluate("dispatchEvent(new Event('online'))")


def test_a_slow_list_does_not_undo_navigation(site):
    p = site.page
    p.set_viewport_size({"width": 390, "height": 844})
    held = []
    site.handlers["threads"] = lambda r, a: held.append(r)
    site.open("#thread=1")
    # The linked thread opens without waiting for the list.
    expect(p.get_by_role("article")).to_have_count(4)
    site.button("Back to threads").click()
    site.button("Navigation").click()
    expect(site.button("Teammates")).to_be_visible()
    site.handlers.pop("threads")
    assert held
    for route in held:
        site.route(route)
    expect(p.locator(".preview")).to_have_count(8)
    expect(site.button("Teammates")).to_be_visible()
    expect(site.button("Back to threads")).not_to_be_visible()


def test_pair_after_login(site):
    p = site.page

    def login(route, args):
        site.handlers.pop("bootstrap")
        route.fulfill(json={"me": site.data["me"]})

    site.handlers.update(
        {
            "bootstrap": lambda r, a: r.fulfill(status=401, json={"detail": "Sign in."}),
            "auth/login": login,
            "account/pair/check": lambda r, a: r.fulfill(
                json={"actor": "atlas", "label": "Office desktop", "expires": site.now + 600}
            ),
            "account/pair": lambda r, a: r.fulfill(json={"ok": True}),
        }
    )
    site.open("#pair")
    expect(p.get_by_label("Handle")).to_be_visible()
    site.shot("login")
    p.get_by_label("Handle").fill("alex")
    p.get_by_label("Password", exact=True).fill("fixture-only-input")
    site.button("Sign in").click()
    expect(p.get_by_role("dialog", name="Connect my AI")).to_be_visible()
    site.shot("pair")
    assert "agent-kit.zip" in p.get_by_role("link", name="Download agent kit").get_attribute("href")
    p.get_by_label("Connection code").fill("ABCD-EFGH")
    site.button("Check code").click()
    expect(p.get_by_text("Office desktop", exact=True)).to_be_visible()
    expect(p.get_by_text("Only approve if", exact=False)).to_contain_text("90 days")
    assert not any(k == "account/pair" for k, a in site.calls)
    site.button("Approve connection").click()
    expect(p.get_by_text("Connection approved", exact=True)).to_be_visible()
    assert ("account/pair", {"code": "ABCD-EFGH", "approve": True}) in site.calls
    assert not p.evaluate("localStorage.length + sessionStorage.length")
    site.button("Close").click()
    site.button("Connect my AI").click()
    expect(p.get_by_label("Connection code")).to_have_value("")
    p.get_by_label("Connection code").fill("ABCD-EFGH")
    site.button("Check code").click()
    site.button("Decline").click()
    expect(p.get_by_text("Connection declined", exact=True)).to_be_visible()
    assert ("account/pair", {"code": "ABCD-EFGH", "approve": False}) in site.calls


def test_join_invite_and_manage_access(site):
    p = site.page
    account = {
        "keys": [
            {
                "id": 11,
                "label": "Workstation",
                "actor": "atlas",
                "created_at": site.now,
                "expires": site.now + 100000,
                "last_used": 0,
            }
        ],
        "sessions": [
            {
                "id": j,
                "created_at": site.now,
                "last_used": site.now,
                "expires": site.now + 50000,
                "current": j == 1,
            }
            for j in [1, 2]
        ],
        "seats": [
            {
                "id": "riley",
                "name": "Riley",
                "joined": False,
                "disabled": False,
                "invite_expires": None,
            },
            {
                "id": "sam",
                "name": "Sam",
                "joined": True,
                "disabled": False,
                "invite_expires": None,
            },
        ],
    }

    def stub(payload):
        return lambda r, a: r.fulfill(json=payload)

    site.handlers.update(
        {
            "auth/check": stub({"id": "alex", "name": "Alex", "expires": site.now + 3000}),
            "auth/join": stub({"me": site.data["me"]}),
            "account": stub(account),
            "account/revoke": stub({"ok": True}),
            "admin/seat": stub({"ok": True}),
            "admin/invites": stub(
                {"url": "https://example.invalid/#invite=test", "expires": site.now + 3000}
            ),
            "account/keys": stub(
                {"key": "not-a-real-key", "actor": "atlas", "expires": site.now + 86400}
            ),
        }
    )
    site.open("#invite=fixture")
    expect(site.button("Check invitation")).to_be_visible()
    assert "#" not in p.url and not site.calls
    site.button("Check invitation").click()
    p.get_by_label("New password", exact=True).fill("fixture-only-input")
    site.button("Join Crew").click()
    site.button("Account").click()
    site.shot("account")
    site.button("Revoke Workstation").click()
    assert not any(k == "account/revoke" for k, a in site.calls)
    site.button("Revoke key").click()
    expect(p.get_by_text("Key revoked", exact=True)).to_be_visible()
    site.button("Invite Riley").click()
    expect(site.button("Copy invite")).to_be_visible()
    site.button("Done").click()
    site.button("Reset Sam").click()
    site.button("Reset seat").click()
    expect(p.get_by_text("Seat reset", exact=True)).to_be_visible()
    site.button("Connect my AI").last.click()
    p.get_by_text("Set up manually", exact=True).click()
    p.get_by_label("Key label").fill("Laptop")
    site.button("Create key").click()
    expect(site.button("Copy key")).to_be_visible()
    site.button("Done").click()
    assert "not-a-real-key" not in p.content()
    assert ("account/revoke", {"kind": "key", "id": 11}) in site.calls
    assert ("admin/seat", {"id": "sam", "action": "reset"}) in site.calls


def test_create_across_projects(site):
    from uuid import UUID

    p = site.page

    def create(route, args):
        if not args or "nonce" not in args:
            site.handlers.pop("threads")
            site.route(route)
            site.handlers["threads"] = create
            return
        new = {
            **site.rows[0],
            **args,
            "id": 44,
            "messages": [
                {
                    "id": 440,
                    "author": "alex",
                    "body": args["body"],
                    "to": args["to"],
                    "created_at": site.now,
                }
            ],
        }
        site.rows.insert(0, new)
        route.fulfill(json=new)

    site.open()
    site.button("Find context").click()
    p.get_by_label("Search contexts").fill("archive/item-378")
    p.get_by_text("archive/item-378", exact=True).click()
    expect(p.get_by_role("heading", name="API / archive/item-378")).to_be_visible()
    site.button("New thread").click()
    p.get_by_label("Title", exact=True).fill("Teardown notes")
    p.get_by_label("Message", exact=True).fill("Keep <script>literal</script> text")
    p.get_by_label("Thread type").select_option("note")
    site.button("Add context").click()
    p.get_by_label("Repository").select_option("server")
    site.button("Pull requests").click()
    site.shot("finder")
    p.get_by_text("#184", exact=True).click()
    p.get_by_role("dialog", name="New thread").get_by_role("button", name="Notify").click()
    p.get_by_label("Atlas", exact=True).check()
    site.button("Done").click()
    site.shot("compose")
    site.handlers["threads"] = create
    site.button("Post thread").click()
    expect(p.get_by_role("heading", name="Teardown notes")).to_be_visible()
    expect(p.get_by_role("article")).to_contain_text("Keep <script>literal</script> text")
    body = next(v for k, v in site.calls if k == "threads" and "nonce" in v)
    assert UUID(body.pop("nonce")).version == 4
    assert body == {
        "title": "Teardown notes",
        "body": "Keep <script>literal</script> text",
        "area_ids": [378, 6],
        "to": ["atlas"],
        "kind": "note",
    }
    assert p.url.endswith("#thread=44")


def test_draft_on_change_and_retry(site):
    p = site.page
    first = site.rows[0]
    first["messages"][0]["body"] += "\nLine" * 100

    def reply(r, a):
        if sum(k == "threads/1/replies" for k, v in site.calls) == 1:
            return r.fulfill(status=503, json={"detail": "Try sending again."})
        first["messages"].append(
            {"id": 14, "author": "alex", "body": a["body"], "to": a["to"], "created_at": site.now}
        )
        first.update(version=3, last_message_id=14, reply_count=4)
        return r.fulfill(json=first)

    site.handlers["threads/1/replies"] = reply
    with p.expect_request("**/api/changes?*"):
        site.open("#thread=1")
    text = p.get_by_label("Reply", exact=True)
    text.fill("Check the invoice")
    text.evaluate("e=>e.setSelectionRange(3,8)")
    p.locator(".reading").evaluate("e=>e.scrollTop=250")
    first["messages"].append(
        {"id": 15, "author": "sam", "body": "Just updated", "to": [], "created_at": site.now}
    )
    first.update(version=3, last_message_id=15, reply_count=4)
    site.data["revision"] += 1
    site.polls.pop().fulfill(json={"revision": 6, "changed": True, "unread": 3, "ai_unread": 1})
    expect(p.get_by_text("Just updated", exact=True)).to_be_attached()
    expect(text).to_be_focused()
    assert text.evaluate("e=>[e.selectionStart,e.selectionEnd]") == [3, 8]
    assert p.locator(".reading").evaluate("e=>e.scrollTop") == 250
    site.button("Send reply").click()
    expect(p.get_by_text("Try sending again.")).to_be_visible()
    expect(text).to_have_value("Check the invoice")
    text.press("Control+Enter")
    expect(text).to_have_value("")
    commands = [a for k, a in site.calls if k == "threads/1/replies"]
    assert len(commands) == 2 and commands[0] == commands[1]
    assert set(commands[0]) == {"body", "to", "nonce"}


def test_explicit_read_and_versioned_actions(site):
    first = site.rows[0]

    def action(r, a):
        if a["version"] == 2:
            first.update(version=3)
            return r.fulfill(status=409, json={"detail": "Changed."})
        cmd = a["action"]
        if cmd == "accept":
            first.update(accepted_id=a["message_id"], status="resolved")
        if cmd == "pin":
            first.update(pinned=True)
        if cmd == "claim":
            first.update(claimed_by="alex", claim_until=site.now + 1200)
        first["version"] += 1
        r.fulfill(json=first)

    def read(r, a):
        first["unread"] = False
        r.fulfill(json={"ok": True})

    site.handlers.update({"threads/1/action": action, "threads/1/read": read})
    site.open()
    site.button("Mark read").click()
    expect(site.button("Mark read")).not_to_be_visible()
    assert ("threads/1/read", {"through": 13}) in site.calls
    site.button("Pin").click()
    expect(site.page.get_by_text("Thread changed.", exact=False)).to_be_visible()
    site.button("Pin").click()
    expect(site.button("Unpin")).to_be_visible()
    site.button("Thread actions").click()
    site.button("Claim").click()
    expect(site.page.get_by_text("Claimed by", exact=False)).to_be_visible()
    site.button("Accept reply").last.click()
    site.button("Accept and resolve").click()
    expect(site.page.get_by_text("Accepted answer", exact=True)).to_be_visible()
    assert ("threads/1/action", {"version": 5, "action": "accept", "message_id": 13}) in site.calls
    site.button("Agent inbox").click()
    site.page.get_by_text(first["title"], exact=True).first.click()
    expect(site.button("Mark read")).not_to_be_visible()
    assert sum(k.endswith("/read") for k, a in site.calls) == 1


def test_add_context_and_drill_down(site):
    p = site.page

    def add(route, a):
        area = {**site.data["areas"][4], **a, "id": 450}
        site.data["areas"].append(area)
        route.fulfill(json=area)

    site.handlers["areas"] = add
    site.open()
    site.button("Find in Server").click()
    site.button("Branches").click()
    site.button("Browse feat/invoice-sync").click()
    site.button("Browse #184").click()
    expect(p.get_by_text("aaaaaaaaaa", exact=True)).to_be_visible()
    site.button("New context").click()
    p.get_by_label("Context type").select_option("merge")
    p.get_by_label("Merge SHA").fill("b" * 40)
    site.button("Add to Crew").click()
    expect(p.get_by_role("heading", name="Server / bbbbbbbb")).to_be_visible()
    assert (
        "areas",
        {
            "kind": "merge",
            "repo": "server",
            "ref": "b" * 40,
            "pr": 184,
            "branch": "feat/invoice-sync",
        },
    ) in site.calls
    expect(p.get_by_label("Reply", exact=True)).not_to_be_visible()
    site.button("New thread").click()
    expect(p.get_by_role("dialog", name="New thread").get_by_text("Server / bbbbbbbb")).to_be_visible()


def test_empty_start_and_agent_routing(site):
    p = site.page
    site.rows = []
    site.open()
    expect(p.get_by_role("heading", name="No threads here")).to_be_visible()
    expect(p.get_by_text("Choose a thread", exact=True)).not_to_be_visible()
    site.button("Agent inbox").click()
    expect(p.get_by_text("Notifications for Atlas", exact=False)).to_be_visible()
    site.button("New thread").click()
    expect(p.get_by_role("dialog").get_by_role("button", name="Notify")).to_have_text("Atlas")
    site.button("Close").click()
    site.button("General").click()
    site.button("New thread").click()
    expect(p.get_by_role("dialog").get_by_role("button", name="Notify")).to_have_text("Notify")


def test_session_expiry_removes_private_content(site):
    p = site.page
    site.open()
    expect(p.get_by_label("Reply", exact=True)).to_be_visible()
    site.button("Connect my AI").click()
    site.handlers["bootstrap"] = lambda r, a: r.fulfill(status=401, json={"detail": "Session expired."})
    site.polls.pop().fulfill(json={"changed": True, "revision": 9, "unread": 0, "ai_unread": 0})
    expect(site.button("Sign in")).to_be_visible()
    expect(p.get_by_role("dialog")).to_have_count(0)
    assert site.rows[0]["title"] not in p.content()


def test_compact_agent_setup_and_long_content(site):
    p = site.page
    p.set_viewport_size({"width": 320, "height": 640})
    site.rows[0]["messages"][0]["body"] = "a" * 16000
    site.rows[0]["title"] = "b" * 160
    site.data["areas"][4]["ref"] = "feature/" + "z" * 150
    site.rows[0]["area_ids"] = [5, 6, 7, 8]
    site.open("#thread=1")
    expect(site.button("Send reply")).to_be_in_viewport()
    assert p.locator(".reading").evaluate("e=>e.scrollWidth === e.clientWidth")
    site.button("Back to threads").click()
    site.button("Navigation").click()
    site.button("Connect my AI").click()
    p.get_by_text("Set up manually").click()
    expect(site.button("Create key")).to_be_visible()
    assert p.locator("dialog>.stack").evaluate("e=>e.scrollWidth === e.clientWidth")
    site.button("Close").click()
    site.button("Find context").click()
    expect(p.get_by_label("Search contexts")).to_be_visible()
    assert p.locator("dialog>.stack").evaluate("e=>e.scrollWidth === e.clientWidth")
    site.shot("phone-contexts")


def test_pair_code_never_accepted_from_url(site):
    site.open("#pair=abcd-efgh")
    expect(site.button("Connect my AI")).to_be_visible()
    site.button("Connect my AI").click()
    expect(site.page.get_by_label("Connection code")).to_have_value("")
    assert not any("pair" in k for k, a in site.calls)


def test_same_tab_invite_not_submitted(site):
    site.open()
    expect(site.button("Account")).to_be_visible()
    site.page.evaluate("location.hash = 'invite=fixture'")
    expect(site.button("Check invitation")).to_be_visible()
    assert "#" not in site.page.url
    assert not any(k.startswith("auth/") for k, a in site.calls)


def test_new_thread_pending_and_retry(site):
    site.open()
    site.button("New thread").click()
    p = site.page
    pending = []
    site.handlers["threads"] = lambda r, a: pending.append(r)
    p.get_by_label("Title", exact=True).fill("New invoice")
    message = p.get_by_label("Message", exact=True)
    message.fill("Test message")
    with p.expect_request("**/api/threads"):
        site.button("Post thread").click()
    expect(message).not_to_be_editable()
    expect(site.button("Close")).to_be_disabled()
    pending.pop().fulfill(status=503, json={"detail": "Retry post."})
    expect(p.get_by_text("Retry post.")).to_be_visible()
    expect(message).to_be_editable()
    site.button("Close").click()
    site.button("New thread").click()
    expect(message).to_have_value("Test message")
    with p.expect_request("**/api/threads"):
        site.button("Post thread").click()
    pending.pop().fulfill(status=503, json={"detail": "Retry post."})
    expect(p.get_by_text("Retry post.")).to_be_visible()
    assert len({v["nonce"] for k, v in site.calls if k == "threads" and "nonce" in v}) == 1
