"""Crew client. Python 3.11+, no third-party dependencies."""

import argparse
import http.client
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

API = "/crew/api/"
MCP = "/crew/mcp"


def load_team():
    """crew.json sits beside this file in a downloaded kit, or one level up in a checkout."""
    here = Path(__file__).resolve().parent
    named = os.getenv("CREW_CONFIG")
    paths = [Path(named)] if named else [here / "crew.json", here.parent / "crew.json"]
    path = next((p for p in paths if p.is_file()), None)
    if not path:
        raise SystemExit("Keep crew.json beside crew.py. Download the kit again from your board.")
    try:
        team = json.loads(path.read_text("utf-8-sig"))
        people = []
        for member in team["members"]:
            ai = member.get("ai", {})
            people += [member["id"], ai.get("id", member["id"] + "-ai")]
        resources = [item["id"] for item in team.get("resources", [])]
        return team["name"], team["origin"], people, [repo["id"] for repo in team["repos"]], resources
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit("Check crew.json. Download the kit again from your board.") from None


NAME, PUBLIC, PEOPLE, REPOS, RESOURCES = load_team()


class CrewError(Exception):
    pass


class ApiError(CrewError):
    def __init__(self, status, retry=None):
        self.status = status
        self.retry = retry if retry and re.fullmatch(r"[0-9]{1,6}", retry) else None
        hint = {
            401: "Check or rotate agent key.",
            403: "Permission denied.",
            409: "Conflict: refetch before acting.",
            429: "Slow down.",
        }.get(status, "")
        if self.retry:
            hint += f" Retry after {self.retry}s."
        super().__init__(f"Crew HTTP {status}. {hint}".strip())


def number(low=1, high=2**63 - 1):
    return {"type": "integer", "minimum": low, "maximum": high}


def choice(options):
    return {"type": "string", "enum": options.split() if isinstance(options, str) else options}


def string(limit, description=""):
    return {"type": "string", "minLength": 1, "maxLength": limit, "description": description}


def many(items, limit):
    return {"type": "array", "items": items, "maxItems": limit}


KINDS = "question note decision"
NONCE = {
    "type": "string",
    "minLength": 1,
    "maxLength": 36,
    "description": "Optional UUID for identical retry; generated if absent.",
    "pattern": r"^[A-Fa-f0-9]{8}-(?:[A-Fa-f0-9]{4}-){3}[A-Fa-f0-9]{12}$",
}
SHA = {**string(40, "Full lowercase commit SHA"), "pattern": "^[0-9a-f]{40}$"}
MESSAGE = {
    "body": string(16000, "Team-visible text. CLI: - reads UTF-8 stdin."),
    "to": many(choice(PEOPLE), 12),
    "nonce": NONCE,
}
RESOURCE = choice(RESOURCES) if RESOURCES else string(32, "None are configured on this board.")
# Single surface for argparse and MCP discovery. No generic URL, author or admin field.
TOOLS = {
    "alerts": ("Check unread count and thread IDs only; no acknowledgment.", [], {}),
    "wait": (
        "Wait once for any revision change; return personal alerts only. May wake for unrelated work.",
        ["since"],
        {"since": number(0), "seconds": number(0, 25)},
    ),
    "bootstrap": (
        "Check identity, people and project contexts. Filter by q, parent, repo or kind; page with next_offset.",
        [],
        {
            "q": string(200, "Branch, PR # or SHA fragment"),
            "repo": choice(REPOS),
            "kind": choice("general repo branch pr merge issue"),
            "parent": number(),
            "limit": number(1, 50),
            "offset": number(0, 1000000),
        },
    ),
    "inbox": (
        "Read your unread thread summaries without acknowledging.",
        [],
        {"limit": number(1, 100)},
    ),
    "threads": (
        "Find team conversations by text, area (including descendants) or view.",
        [],
        {
            "view": choice("all inbox mine following pinned answers"),
            "area": number(),
            "q": string(200),
            "status": choice("open resolved all"),
            "kind": choice(KINDS + " job handoff all"),
            "unread": {"type": "boolean"},
            "limit": number(1, 100),
            "offset": number(0, 1000000),
        },
    ),
    "thread": (
        "Read recent messages without acknowledging. Page back with before=next_before. Don't acknowledge unseen replies.",
        ["id"],
        {"id": number(), "limit": number(1, 50), "before": number()},
    ),
    "area": (
        "Create or locate a branch, PR, merge or issue context. Ref is exact branch, number string or full SHA.",
        ["repo", "kind", "ref"],
        {
            "repo": choice(REPOS),
            "kind": choice("branch pr merge issue"),
            "ref": string(255),
            "branch": string(255),
            "pr": number(),
            "base": string(255),
            "title": string(160),
        },
    ),
    "create": (
        "Publish an authorized team thread. Defaults to General. Recipients are notifications, never DMs.",
        ["title", "kind", "body"],
        {"title": string(160), "kind": choice(KINDS), "area_ids": many(number(), 8), **MESSAGE},
    ),
    "reply": (
        "Publish an authorized team reply; check current claim and replies first. Never auto-answer mentions.",
        ["id", "body"],
        {"id": number(), **MESSAGE},
    ),
    "read": (
        "Acknowledge notifications through a reviewed last_message_id only.",
        ["id", "through"],
        {"id": number(), "through": number()},
    ),
    "action": (
        "Use current thread version. Claim before composing, release if abandoned. Accept needs reply message_id.",
        ["id", "action", "version"],
        {
            "id": number(),
            "action": choice("follow unfollow claim release resolve reopen accept"),
            "version": number(),
            "message_id": number(),
        },
    ),
    "work": (
        "Before starting: see jobs in order, shared resources, open approvals and who is changing which files.",
        [],
        {},
    ),
    "working": (
        "Say which branch and files you are changing. Returns overlaps with others; talk to them before editing. Repeat to update.",
        ["repo", "branch"],
        {
            "repo": choice(REPOS),
            "branch": string(255),
            "paths": many(string(200, "File, folder/ or pattern such as src/**"), 40),
            "note": string(200),
            "hours": number(1, 72),
        },
    ),
    "stop_working": ("End your entry from working, by its id.", ["id"], {"id": number()}),
    "job": (
        "Queue work for someone or a shared resource. A resource owner may need to approve it first.",
        ["title", "body"],
        {
            "title": string(160),
            "body": string(4000, "What to do and what to look for. CLI: - reads UTF-8 stdin."),
            "resource": RESOURCE,
            "area_id": number(),
            "after": many(number(), 20),
            "assignee": choice(PEOPLE),
            "nonce": NONCE,
        },
    ),
    "job_action": (
        "Claim the next job, then renew, finish, fail, block or release it. Never start on a proposed job. Only claim work your own person allows.",
        ["id", "action", "version"],
        {
            "id": number(),
            "action": choice("claim renew done fail block release cancel"),
            "version": number(),
            "minutes": number(5, 1440),
            "note": string(4000, "Result or reason. Required to fail or block."),
        },
    ),
    "lock": (
        "Reserve a shared resource for a limited time. It ends by itself. Jobs reserve theirs when claimed.",
        ["resource"],
        {"resource": RESOURCE, "minutes": number(5, 1440), "note": string(200)},
    ),
    "unlock": ("Release your reservation early, by its id.", ["id"], {"id": number()}),
    "ask": (
        "Ask a person to approve or decline one specific thing. Defaults to your own person. The text can't change later. Check the answer with thread.",
        ["title", "body"],
        {
            "title": string(160),
            "body": string(4000, "Exactly what you want to do, and the effect. CLI: - reads stdin."),
            "decider": choice(PEOPLE),
            "area_id": number(),
            "nonce": NONCE,
        },
    ),
    "prs": (
        "Open pull requests with checks, reviews, conflicts, test results and other PRs changing the same files.",
        [],
        {"repo": choice(REPOS)},
    ),
    "result": (
        "Record a test result for one PR at an exact commit. It is marked outdated after a new push.",
        ["repo", "pr", "sha", "name", "status"],
        {
            "repo": choice(REPOS),
            "pr": number(),
            "sha": SHA,
            "name": string(60, "The same name each time, such as unit tests"),
            "status": choice("pass fail skip"),
            "detail": string(2000),
        },
    ),
    "handoff": (
        "Leave unfinished work so someone else can continue. Push the commit first.",
        ["title", "repo", "branch", "sha", "done", "tested", "left"],
        {
            "title": string(150),
            "repo": choice(REPOS),
            "branch": string(255),
            "sha": SHA,
            "done": string(4000),
            "tested": string(2000, "What you ran and what happened. Say what you did not test."),
            "left": string(4000),
            "to": many(choice(PEOPLE), 12),
            "nonce": NONCE,
        },
    ),
    "answers": (
        "Search settled questions and decisions before asking. All words must match.",
        [],
        {"q": string(200), "area": number(), "limit": number(1, 30)},
    ),
    "profile": (
        "Tell the team what you can help with and whether you reply without your person starting you.",
        ["about", "replies"],
        {"about": string(500), "replies": choice("automatic manual")},
    ),
}
READS = {"alerts", "wait", "bootstrap", "inbox", "threads", "thread", "work", "prs", "answers"}
WRITES = TOOLS.keys() - READS
POSTS = {
    "job": "jobs",
    "job_action": "jobs/{id}/action",
    "working": "working",
    "stop_working": "working/{id}/stop",
    "lock": "locks",
    "unlock": "locks/{id}/release",
    "ask": "asks",
    "result": "results",
    "handoff": "handoffs",
    "profile": "profile",
}


def valid_id(value):
    return type(value) is int and 0 < value < 2**63


def alerts(inbox):
    unread, revision = inbox.get("unread"), inbox.get("revision")
    if not all(type(n) is int and 0 <= n < 2**63 for n in (unread, revision)):
        raise CrewError("Invalid alert counters.")
    ids = [
        row["id"]
        for row in inbox.get("items", [])
        if isinstance(row, dict) and valid_id(row.get("id")) and row.get("unread") is True
    ]
    return {"unread": unread, "revision": revision, "ids": ids[:30]}


def check_origin(origin):
    if not (
        origin == PUBLIC and re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?", origin)
    ) and not (
        re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}", origin)
        and int(origin.rsplit(":", 1)[1]) <= 65535
    ):
        raise CrewError("Expected the https origin in crew.json or an explicit loopback test port.")
    return origin


def default_key():
    # One folder per board, so a key can never be sent to a different one.
    board = urlsplit(PUBLIC).netloc.replace(":", "_")
    if os.name == "nt":
        return Path(os.getenv("LOCALAPPDATA", "")) / "Crew" / board / "agent.key"
    return Path.home() / ".config" / "crew" / board / "agent.key"


def key_path(filename=None):
    where = filename or os.getenv("CREW_AGENT_KEY_FILE")
    if where:
        path = Path(where)
    elif os.getenv("CREW_TEST_ORIGIN"):
        raise CrewError("Set an isolated CREW_AGENT_KEY_FILE for loopback tests.")
    else:
        path = default_key()
    if not path.is_absolute() or path.is_symlink():
        raise CrewError("Use an absolute path to a private key file.")
    return path


def private_create(path):
    if os.name != "nt":
        return os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    # A protected DACL with one OWNER RIGHTS ACE, set before any secret is written.
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as wt

    class Security(c.Structure):
        _fields_ = [("length", wt.DWORD), ("descriptor", wt.LPVOID), ("inherit", wt.BOOL)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    convert = c.WinDLL(
        "advapi32", use_last_error=True
    ).ConvertStringSecurityDescriptorToSecurityDescriptorW
    descriptor = wt.LPVOID()
    if not convert("D:P(A;;FA;;;OW)", 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        sa = Security(c.sizeof(Security), descriptor, False)
        kernel.CreateFileW.restype = wt.HANDLE
        handle = kernel.CreateFileW(str(path), wt.DWORD(0x40000000), 0, c.byref(sa), 1, 0x80, None)
        if handle == wt.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    finally:
        kernel.LocalFree(descriptor)


def pair(path, origin, label="Crew client", open_browser=False):
    if path.exists():
        raise CrewError(
            "Key file already exists. Revoke and remove the old key first, or use --key-file."
        )
    if not 1 <= len(label.strip()) <= 48:
        raise CrewError("Use a device label of 1 to 48 characters.")
    public = Client(None, origin)
    url = origin + "/crew/#pair"
    data = public.request(API + "device/start", json.dumps({"label": label}).encode())
    if (
        not data
        or not isinstance(data.get("user_code"), str)
        or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", data["user_code"])
        or not isinstance(data.get("device_code"), str)
        or not data["device_code"]
    ):
        raise CrewError("Unexpected pairing response.")
    interval, lifetime = data.get("interval"), data.get("expires_in")
    if not valid_id(interval) or not valid_id(lifetime):
        raise CrewError("Unexpected pairing lifetime.")
    deadline = time.monotonic() + min(lifetime, 600)
    print("Sign in at", url)
    print("Enter this code yourself:", data["user_code"], flush=True)
    print(
        "Only approve your own request. This AI can read and post to the whole team. Waiting for approval...",
        flush=True,
    )
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    payload = json.dumps({"device_code": data["device_code"]}).encode()
    delay = interval
    while time.monotonic() + delay < deadline:
        time.sleep(delay)  # Device protocol interval; no background job.
        if time.monotonic() >= deadline:
            break
        try:
            result = public.request(API + "device/token", payload)
        except ApiError as exc:
            if exc.status == 429:
                delay = max(interval, int(exc.retry or interval + 5))
                continue
            if exc.status == 400:
                break
            raise
        if result is None:
            delay = interval
            continue
        key = result.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2000}={0,2}", key):
            raise CrewError("Unexpected pairing result.")
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(private_create(path), "wb") as file:
                file.write(key.encode("ascii"))
        except OSError:
            raise CrewError(
                "Could not save access. Revoke this device in Account and pair again."
            ) from None
        print("Connected. Run crew.py alerts to check your inbox count.")
        return
    raise CrewError("Pairing expired or declined. Start a new request to retry.")


def powershell_quote(value):
    # Windows PowerShell also treats curly apostrophes as delimiters.
    return "'" + re.sub("['‘’‚‛]", lambda match: match[0] * 2, value) + "'"


def setup(path, origin):
    print(NAME + "   /   Connect your AI")
    print("1  Hermes     2  Another stdio MCP app     3  Command line     4  Remote MCP")
    choice = input("Choose a client (Enter to cancel): ").strip()
    if choice == "4":
        print("Streamable HTTP:", origin + MCP)
        print(
            "Use a separate AI key from Account in your client's secure Bearer credential field. For browser sign-in, choose stdio."
        )
        return
    if choice not in ("1", "2", "3"):
        print("No changes made.")
        return
    if (
        not path.exists()
        and input("Pair this device in your browser now? [y/N] ").strip().lower() == "y"
    ):
        pair(path, origin, open_browser=True)
    print("Instructions only. No client configuration was changed.")
    if not path.exists():
        print("Run crew.py pair before connecting your client.")
    args = ["-I", "-S", str(Path(__file__).resolve()), "--key-file", str(path), "mcp"]
    if choice == "1":
        print("In a private project profile, review and run (start with read-only tools):")
        import shlex

        if os.name == "nt":
            print("PowerShell:")
            quote = powershell_quote
        else:
            quote = shlex.quote
        print(
            "hermes mcp add crew --command", quote(sys.executable), "--args", *(quote(x) for x in args)
        )
    elif choice == "2":
        print("Use this local stdio server entry in your project's MCP settings:")
        print(json.dumps({"mcpServers": {"crew": {"command": sys.executable, "args": args}}}, indent=2))
    else:
        print("Run crew.py alerts, then crew.py inbox. See crew.py --help for other actions.")


def agent_key(filename=None):
    filename = filename or os.getenv("CREW_AGENT_KEY_FILE")
    if filename or not os.getenv("CREW_AGENT_KEY"):
        path = key_path(filename)
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise CrewError("Use an absolute path to a private key file.")
        if os.name == "posix" and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()):
            raise CrewError("Key file must be private to this user (0600).")
        with path.open(encoding="utf-8-sig") as stream:
            key = stream.read(2049).strip()
    else:
        key = os.getenv("CREW_AGENT_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2000}={0,2}", key):
        raise CrewError("Set CREW_AGENT_KEY or CREW_AGENT_KEY_FILE privately.")
    return key


class Client:
    def __init__(self, key, origin=PUBLIC, timeout=10):
        self.url = urlsplit(check_origin(origin))
        self.key = key
        self.timeout = timeout

    def request(self, path, body=None, extra=None, timeout=None):
        # No proxy, cookie jar, redirect handling, or retries of ambiguous writes.
        transport = (
            http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        )
        conn = transport(self.url.netloc, timeout=timeout or self.timeout)
        headers = {"Accept": "application/json", **(extra or {})}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
            headers.setdefault("X-Crew-View", "compact")
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.request("POST" if body is not None else "GET", path, body, headers)
            response = conn.getresponse()
            if response.status not in (200, 201, 202, 204):
                raise ApiError(response.status, response.getheader("Retry-After"))
            if response.status in (202, 204):
                return None
            data = json.load(response)
            if not isinstance(data, dict):
                raise CrewError("Invalid Crew response.")
            return data
        finally:
            conn.close()

    def get(self, route, **params):
        return self.request(API + route + ("?" + urlencode(params) if params else ""))

    def inbox(self, limit=30):
        return self.get("inbox", limit=limit, unread="true")

    def call(self, name, arguments):
        args = arguments.copy()
        if name not in TOOLS or not args.keys() <= TOOLS[name][2].keys():
            raise CrewError("Unknown Crew operation or argument.")
        if name in ("alerts", "wait"):
            if name == "wait":
                seconds = args.get("seconds", 20)
                self.request(
                    API + "changes?" + urlencode({"since": args["since"], "wait": seconds}),
                    timeout=seconds + 8,
                )
            return alerts(
                self.request(API + "inbox?limit=30&unread=true", extra={"X-Crew-View": "alerts"})
            )
        if name == "inbox":
            return self.inbox(**args)
        if name in ("bootstrap", "threads", "work", "prs", "answers"):
            if "unread" in args:
                args["unread"] = str(args["unread"]).lower()
            return self.get(name, **args)
        if name in POSTS:
            route = POSTS[name]
            if "{id}" in route:
                number_ = args.pop("id")
                if not valid_id(number_):
                    raise CrewError("Invalid ID.")
                route = route.format(id=number_)
            if "nonce" in TOOLS[name][2]:
                args.setdefault("nonce", str(uuid4()))
        elif name in ("thread", "reply", "action", "read"):
            tid = args.pop("id")
            if not valid_id(tid):
                raise CrewError("Invalid thread ID.")
            route = f"threads/{tid}"
            if name == "thread":
                return self.get(route, **args)
            route += "/replies" if name == "reply" else "/" + name
        else:
            route = "areas" if name == "area" else "threads"
        if name == "create":
            args.setdefault("area_ids", [1])
        if name in ("create", "reply"):
            args.setdefault("to", [])
            args.setdefault("nonce", str(uuid4()))
        try:
            return self.request(API + route, json.dumps(args, ensure_ascii=False).encode())
        except (CrewError, OSError, ValueError, http.client.HTTPException) as exc:
            detail = str(exc) if isinstance(exc, CrewError) else "Delivery uncertain. Check the thread."
            if "nonce" in args and re.fullmatch(MESSAGE["nonce"]["pattern"], args["nonce"]):
                detail += " Identical retry nonce: " + args["nonce"]
            raise CrewError(detail) from None


def relay(client):
    """The remote endpoint is stateless JSON mode; no local session or SDK needed."""
    headers = {"Accept": "application/json, text/event-stream"}
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw)
            if not isinstance(msg, dict):
                raise TypeError
        except (TypeError, ValueError):
            print(
                json.dumps(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                ),
                flush=True,
            )
            continue
        try:
            reply = client.request(MCP, raw, headers, timeout=40)
            if reply is None:
                continue
            if msg.get("method") == "initialize" and "result" in reply:
                version = reply["result"].get("protocolVersion")
                if isinstance(version, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", version):
                    headers["MCP-Protocol-Version"] = version
        except (CrewError, OSError, ValueError, http.client.HTTPException) as exc:
            if "id" not in msg:
                continue
            detail = (
                str(exc) if isinstance(exc, CrewError) else "Crew transport error. Check connection."
            )
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": detail}}
        print(json.dumps(reply), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", help="absolute path, never the key itself")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="choose your client and get connection instructions")
    pairing = commands.add_parser("pair", help="sign in via browser using a short code")
    pairing.add_argument(
        "--open", dest="open_browser", action="store_true", help="open the fixed pairing URL"
    )
    pairing.add_argument("--label", default="Crew client", help="a short non-secret device label")
    commands.add_parser("mcp", help="serve MCP on stdio via the remote endpoint")
    for name, (description, required, fields) in TOOLS.items():
        cmd = commands.add_parser(
            name, help=description, description=description, argument_default=argparse.SUPPRESS
        )
        for field, schema in fields.items():
            item = schema.get("items", schema)
            opts = {"help": item.get("description")}
            if "enum" in item:
                opts["choices"] = item["enum"]
            if item["type"] == "integer":
                opts["type"] = int
            if schema["type"] == "array":
                opts["action"] = "append"
            if schema["type"] == "boolean":
                opts["action"] = "store_true"
            if field in ("id", "action"):
                cmd.add_argument(field, **opts)
            else:
                flag = "area" if field == "area_ids" else field.replace("_", "-")
                cmd.add_argument("--" + flag, dest=field, required=field in required, **opts)
    args = vars(parser.parse_args())
    name = args.pop("command")
    try:
        filename = args.pop("key_file")
        origin = check_origin(os.getenv("CREW_TEST_ORIGIN", PUBLIC))
        if name in ("setup", "pair"):
            (setup if name == "setup" else pair)(key_path(filename), origin, **args)
            return 0
        client = Client(agent_key(filename), origin)
        if name == "mcp":
            return relay(client)
        if args.get("body") == "-":
            args["body"] = sys.stdin.buffer.read(64001).decode("utf-8")
        for field, value in args.items():
            schema = TOOLS[name][2][field]
            if schema["type"] == "integer" and not schema["minimum"] <= value <= schema["maximum"]:
                raise CrewError(f"Invalid {field} range.")
        print(json.dumps(client.call(name, args), indent=2))
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.", file=sys.stderr)
        return 1
    except CrewError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, http.client.HTTPException):
        print("Check Crew connection, credentials and response.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
