"""Opt-in, read-only repository context importer. Python 3.11+, no pip packages."""

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from .schema import ORIGIN, REPOS, area
else:  # python sync/refresh.py
    from schema import ORIGIN, REPOS, area

MAX_ROWS = 4000
BEARER = re.compile(r"[A-Za-z0-9._~+/=-]{1,1024}")
GITHUB_KEY = re.compile(r"(?:github_pat_|gh[pousr]_)")


def _installed_dirs():
    # Git locates external subcommands (including GCM) via PATH too. A project
    # directory, relative entry or cwd must not be used for either lookup.
    cwd = Path.cwd().resolve()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if not folder.is_absolute() or folder.drive.startswith("\\\\"):
            continue
        try:
            folder = folder.resolve(strict=True)
            if not folder.is_dir() or folder == cwd:
                continue
            if any((base / ".git").exists() for base in (folder, *folder.parents)):
                continue
        except (OSError, RuntimeError):
            continue
        yield folder


def _git_executable():
    name = "git.exe" if os.name == "nt" else "git"
    for folder in _installed_dirs():
        exe = folder / name
        if exe.is_file() and os.access(exe, os.X_OK):
            return str(exe)
    raise FileNotFoundError("Install Git outside the checkout and add it to PATH")


def _git_env():
    # No inherited Git overrides, trace logs, board key or API tokens.
    env = {
        k: os.environ[k]
        for k in (
            "SystemRoot",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "TEMP",
            "TMP",
            "WINDIR",
            "ProgramFiles",
        )
        if k in os.environ
    }
    env.update(
        PATH=os.pathsep.join(map(str, _installed_dirs())),
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL="",
    )
    return env


def local_snapshot(repo: str, root: Path) -> dict:
    name = REPOS[repo]
    path = root / name.split("/")[1]

    executable, env = _git_executable(), _git_env()

    def git(*args, data=None):
        return subprocess.run(  # noqa: S603 - absolute Git, fixed read-only arguments, no shell
            [executable, "--no-pager", *args],
            cwd=path,
            env=env,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        ).stdout

    origin = git("config", "--local", "--get-all", "remote.origin.url").decode().rstrip("\r\n")
    if not re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        + re.escape(name)
        + r"(?:\.git)?/?",
        origin,
        re.IGNORECASE | re.ASCII,
    ):
        raise ValueError("Unexpected origin")
    refs = git(
        "for-each-ref",
        f"--count={MAX_ROWS + 2}",
        "--format=%(refname:strip=3)%09%(objectname)%09%(committerdate:unix)%09%(symref)",
        "refs/remotes/origin/",
    )
    rows, tips = [], set()
    for line in refs.decode().splitlines():
        ref, sha, timestamp, symbolic = line.split("\t")
        if not symbolic and ref != "HEAD":
            rows.append(area(repo, "branch", ref, sha=sha, updated_at=int(timestamp), state="active"))
            tips.add(sha)
    if not tips or len(rows) > MAX_ROWS:
        raise ValueError("Missing or oversized origin history")

    # Freeze the roots above. --all would also walk local worktrees, tags and stashes.
    log = git(
        "log",
        "--merges",
        "--no-notes",
        "--no-show-signature",
        "--no-patch",
        "-z",
        "--format=%H%x09%ct%x09%s",
        f"--max-count={MAX_ROWS + 1}",
        "--stdin",
        "--",
        data="".join(tip + "\n" for tip in sorted(tips)).encode(),
    )
    # A fork's branch isn't a branch of this repository.
    owner = re.escape(name.split("/")[0]).encode()
    subject_line = re.compile(rb"Merge pull request #([1-9][0-9]{0,9}) from (?i:" + owner + rb")/(\S+)")
    seen = set()
    for record in log.rstrip(b"\0").split(b"\0") if log else ():
        commit, stamp, subject = record.split(b"\t", 2)
        sha, timestamp = commit.decode(), int(stamp)
        number, branch = None, ""
        if match := subject_line.fullmatch(subject):
            number = int(match[1])
            branch = match[2].decode()
            if number not in seen:
                rows.append(
                    area(repo, "pr", str(number), state="merged", branch=branch, updated_at=timestamp)
                )
                seen.add(number)
        rows.append(
            area(
                repo,
                "merge",
                sha,
                state="merged",
                branch=branch,
                pr=number,
                sha=sha,
                updated_at=timestamp,
            )
        )
    return {"repo": repo, "areas": rows, "complete_branches": False}


def _github_token():
    if token := os.getenv("GITHUB_TOKEN"):
        return token
    # Invoke GCM directly, not a helper chain configured by the current checkout.
    executable = _git_executable()
    result = subprocess.run(  # noqa: S603 - absolute Git, fixed GCM operation and host, no shell
        [executable, "credential-manager", "get"],
        cwd=Path(executable).parent,
        env=_git_env(),
        input=b"protocol=https\nhost=github.com\n\n",
        timeout=20,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    for line in result.stdout.splitlines():
        if line.startswith(b"password=") and line != b"password=":
            return line.removeprefix(b"password=").decode("ascii")
    raise ValueError("No saved credential")


def _request(conn, method, path, key, *, data=None, limit=8 * 1024 * 1024, expected=200):
    # http.client: direct TLS, no redirects, environment proxies, cookie jar or netrc.
    if not BEARER.fullmatch(key):
        raise ValueError("Invalid credential")
    headers = {
        "Authorization": "Bearer " + key,
        "User-Agent": "Crew/1",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        if response.status != expected:
            raise ValueError("Request rejected")
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Oversized response")
        return json.loads(raw), response.getheader("Link") or ""
    finally:
        conn.close()


def _pages(repo, endpoint, token):
    query = {
        "pulls": "state=all&sort=created&direction=asc&",
        "issues": "state=open&sort=created&direction=asc&",
    }.get(endpoint, "")
    # Never follow a URL from a response. Link only indicates whether to increment.
    prefix = f"/repos/{REPOS[repo]}/{endpoint}?{query}per_page=100&page="
    promised = False
    for page in range(1, MAX_ROWS // 100 + 2):
        items, link = _request(
            http.client.HTTPSConnection("api.github.com", timeout=20), "GET", prefix + str(page), token
        )
        if (
            not isinstance(items, list)
            or len(items) > 100
            or (promised and not items)
            or not all(isinstance(item, dict) for item in items)
        ):
            raise ValueError("Invalid page")
        yield from items
        relations = re.findall(r';\s*rel\s*=\s*("[^"]+"|[a-z]+)', link.lower())
        if link and not relations:
            raise ValueError("Invalid pagination header")
        promised = any("next" in rel.strip('"').split() for rel in relations)
        if not promised and len(items) < 100:
            return
    raise ValueError("Too many pages")


def _timestamp(value):
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("Missing time zone")
    return int(when.timestamp())


def _title(item, wanted):
    title = item.get("title")
    if not wanted or not isinstance(title, str) or not title.isprintable() or len(title) > 256:
        return ""
    return "" if re.search(r"(?:github_pat_|gh[pousr]_|crew_[a-z]+_)[\w-]{20,}", title) else title


STATUS_QUERY = """query($owner:String!,$name:String!,$after:String){
repository(owner:$owner,name:$name){pullRequests(states:OPEN,first:50,after:$after,orderBy:{field:CREATED_AT,direction:DESC}){
pageInfo{hasNextPage endCursor} nodes{number isDraft mergeable reviewDecision headRefOid
latestOpinionatedReviews(first:20){nodes{state}}
commits(last:1){nodes{commit{statusCheckRollup{state}}}}
files(first:100){totalCount nodes{path}}}}}}"""


def _status(node):
    reviews = {r["state"] for r in node["latestOpinionatedReviews"]["nodes"]}
    if node["reviewDecision"] == "CHANGES_REQUESTED" or "CHANGES_REQUESTED" in reviews:
        review = "changes"
    elif node["reviewDecision"] == "APPROVED" or (not node["reviewDecision"] and "APPROVED" in reviews):
        review = "approved"
    else:
        review = "pending" if node["reviewDecision"] == "REVIEW_REQUIRED" else "none"
    commits = node["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    states = {
        "SUCCESS": "pass",
        "FAILURE": "fail",
        "ERROR": "fail",
        "PENDING": "pending",
        "EXPECTED": "pending",
    }
    files = node["files"] or {"totalCount": 0, "nodes": []}
    paths = [f["path"] for f in files["nodes"]]
    return {
        "pr": node["number"],
        "sha": node["headRefOid"],
        "checks": states.get(rollup["state"], "unknown") if rollup else "none",
        "review": review,
        "conflict": {"MERGEABLE": "clean", "CONFLICTING": "conflict"}.get(node["mergeable"], "unknown"),
        "draft": node["isDraft"],
        "files": [p for p in paths if len(p) <= 500 and p.isprintable()],
        "files_total": files["totalCount"],
    }


def github_status(repo: str, token: str) -> list:
    """Checks, reviews, conflicts and changed paths of up to 300 open PRs. Never file contents."""
    owner, name = REPOS[repo].split("/")
    rows, after = [], None
    while len(rows) < 300:
        query = {"query": STATUS_QUERY, "variables": {"owner": owner, "name": name, "after": after}}
        reply, _ = _request(
            http.client.HTTPSConnection("api.github.com", timeout=30),
            "POST",
            "/graphql",
            token,
            data=json.dumps(query).encode(),
        )
        if reply.get("errors"):
            raise ValueError("Incomplete pull request status")
        page = reply["data"]["repository"]["pullRequests"]
        rows += [_status(node) for node in page["nodes"]]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return rows[:300]


def github_snapshot(repo: str, token: str, *, details=False, titles=False) -> dict:
    rows = []
    names = set()
    for item in _pages(repo, "branches", token):
        name = item.get("name")
        commit = item.get("commit")
        if (
            not isinstance(name, str)
            or name in names
            or not isinstance(commit, dict)
            or not commit.get("sha")
        ):
            raise ValueError("Incomplete branch listing")
        names.add(name)
        rows.append(area(repo, "branch", name, state="active", sha=commit["sha"]))
    if not names or len(names) > MAX_ROWS:
        raise ValueError("Unexpected branch count")
    for item in _pages(repo, "pulls", token):
        number, state = item["number"], item["state"]
        if type(number) is not int or state not in ("open", "closed"):
            raise ValueError("Invalid PR")
        merged = item["merged_at"] is not None
        refs = {"branch": item["head"]["ref"], "base": item["base"]["ref"]}
        rows.append(
            area(
                repo,
                "pr",
                str(number),
                state="merged" if merged else state,
                sha=item["head"]["sha"],
                updated_at=_timestamp(item["updated_at"]),
                title=_title(item, titles),
                **refs,
            )
        )
        # An unmerged pull can carry a provisional merge_commit_sha. Never import it.
        if merged:
            sha = item["merge_commit_sha"]
            rows.append(
                area(
                    repo,
                    "merge",
                    sha,
                    state="merged",
                    sha=sha,
                    pr=number,
                    updated_at=_timestamp(item["merged_at"]),
                    **refs,
                )
            )
        if len(rows) > MAX_ROWS:
            raise ValueError("Too many rows")
    snapshot = {"repo": repo, "areas": rows, "complete_branches": True}
    if not details:
        return snapshot
    # Issues can be turned off, and a narrow token may not read checks. Branches still count.
    try:
        issues = [i for i in _pages(repo, "issues", token) if "pull_request" not in i]
        found = [
            area(
                repo,
                "issue",
                str(i["number"]),
                state="open",
                title=_title(i, titles),
                updated_at=_timestamp(i["updated_at"]),
            )
            for i in issues
        ]
        if len(rows) + len(found) > MAX_ROWS:
            raise ValueError("Too many rows")
        rows += found
        snapshot["complete_issues"] = True
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        print(f"{repo}: issues not available", file=sys.stderr)
    try:
        snapshot["status"] = github_status(repo, token)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        print(f"{repo}: pull request status not available", file=sys.stderr)
    return snapshot


MARK = "<!-- crew:{} -->"


def post_comments(key, token, port):
    """Post comments that a person sent from the board. Safe to repeat after an interruption."""
    items = _request(_board(port), "GET", "/crew/api/outbox", key)[0]["items"]
    for item in items:
        repo, number, oid, body = item["repo"], item["number"], item["id"], item["body"]
        if (
            repo not in REPOS
            or any(type(n) is not int or n < 1 for n in (number, oid))
            or not isinstance(body, str)
            or token in body
            or key in body
        ):
            raise ValueError("Unexpected comment")
        path, mark = f"/repos/{REPOS[repo]}/issues/{number}/comments", MARK.format(oid)
        url = None
        for page in range(1, 21):
            found, _ = _request(
                http.client.HTTPSConnection("api.github.com", timeout=20),
                "GET",
                f"{path}?per_page=100&page={page}",
                token,
            )
            url = next((c["html_url"] for c in found if mark in (c.get("body") or "")), None)
            if url or len(found) < 100:
                break
        if not url:
            made, _ = _request(
                http.client.HTTPSConnection("api.github.com", timeout=20),
                "POST",
                path,
                token,
                data=json.dumps({"body": body + "\n\n" + mark}).encode(),
                expected=201,
            )
            url = made["html_url"]
        _request(
            _board(port),
            "POST",
            f"/crew/api/outbox/{oid}/posted",
            key,
            data=json.dumps({"url": url}).encode(),
        )
    print(f"comments={len(items)}")


def encode(snapshot: dict) -> bytes:
    rows = snapshot["areas"]
    if not 1 <= len(rows) <= MAX_ROWS or len({(row["kind"], row["ref"]) for row in rows}) != len(rows):
        raise ValueError("Missing, duplicate or oversized metadata")
    data = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > 3 * 1024 * 1024:
        raise ValueError("Payload too large")
    return data


def _board(port):
    # crew.json names the board. Only explicit numerical loopback permits HTTP.
    if port is not None:
        return http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    url = urlsplit(ORIGIN)
    if url.scheme != "https":
        raise ValueError("Publishing needs an https origin or --loopback-port")
    return http.client.HTTPSConnection(url.netloc, timeout=20)


def _publish(data, key, port):
    ack, _ = _request(_board(port), "POST", "/crew/api/sync", key, data=data, limit=16384)
    batch = json.loads(data)
    if (
        not isinstance(ack, dict)
        or ack.get("ok") is not True
        or type(ack.get("received")) is not int
        or ack["received"] != len(batch["areas"])
        or type(ack.get("changed")) is not int
        or ack["changed"] < 0
    ):
        raise ValueError("Missing sync acknowledgement")
    print(f"{batch['repo']}: received={ack['received']} changed={ack['changed']}")


def _sync_key():
    # Never put a personal AI or GitHub token in a board sync header.
    # File configuration wins; a bad path is not permission to try another credential.
    if "CREW_SYNC_KEY_FILE" in os.environ:
        try:
            path = Path(os.environ["CREW_SYNC_KEY_FILE"])
            if (
                not path.is_absolute()
                or path.is_symlink()
                or not path.is_file()
                or path.resolve(strict=True) != path
                or path.stat().st_size > 128
            ):
                return None
            with path.open("rb") as src:
                stat = os.fstat(src.fileno())
                if os.name == "posix" and (stat.st_uid != os.getuid() or stat.st_mode & 0o077):
                    return None
                token = src.read(129).decode("ascii").rstrip("\r\n")
                return token if re.fullmatch(r"crew_sync_[A-Za-z0-9_-]{43}", token) else None
        except (ValueError, OSError, RuntimeError):
            return None
    return os.getenv("CREW_SYNC_KEY")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--local", action="store_true", help="cached origin refs only; no fetch")
    source.add_argument(
        "--github", action="store_true", help="read GitHub with GITHUB_TOKEN or Git Credential Manager"
    )
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="folder containing your checkouts"
    )
    parser.add_argument("--repo", choices=REPOS, help="default: every repository in crew.json")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--publish",
        action="store_true",
        help="send metadata using a private CREW_SYNC_KEY_FILE or CREW_SYNC_KEY",
    )
    parser.add_argument("--loopback-port", type=int, help="publish to test server on 127.0.0.1 only")
    action.add_argument("--dry-run", action="store_true", help="no board request (default)")
    parser.add_argument("--export", type=Path, help="new JSON file: array of per-repo payloads")
    parser.add_argument(
        "--details",
        action="store_true",
        help="with --github: also open issues, and checks, reviews, conflicts and file names of open PRs",
    )
    parser.add_argument("--titles", action="store_true", help="with --github: also PR and issue titles")
    parser.add_argument(
        "--comments",
        action="store_true",
        help="with --github --publish: post comments people sent from the board (writes to GitHub)",
    )
    args = parser.parse_args(argv)
    if (args.details or args.titles or args.comments) and not args.github:
        parser.error("--details, --titles and --comments need --github")
    if args.comments and not args.publish:
        parser.error("--comments requires --publish")
    if args.loopback_port is not None and (not args.publish or not 1 <= args.loopback_port <= 65535):
        parser.error("--loopback-port requires --publish and a valid TCP port")
    if args.export and args.publish:
        parser.error("--export is dry-run only")
    key = _sync_key() if args.publish else None
    if args.publish and (
        not key
        or not BEARER.fullmatch(key)
        or GITHUB_KEY.match(key)
        or key.startswith(("crew_ai_", "crew_session_", "crew_inv_"))
    ):
        print(
            "Publishing requires a separate valid CREW_SYNC_KEY_FILE or CREW_SYNC_KEY.", file=sys.stderr
        )
        return 1
    try:
        token = _github_token() if args.github else None
        payloads = []
        for repo in [args.repo] if args.repo else REPOS:
            snapshot = (
                github_snapshot(repo, token, details=args.details, titles=args.titles)
                if args.github
                else local_snapshot(repo, args.root)
            )
            data = encode(snapshot)
            if token and (token == key or token.encode() in data):
                raise ValueError("Credential separation failure")
            payloads.append(data)
            counts = Counter(row["kind"] for row in snapshot["areas"])
            print(
                f"{repo}: branches={counts['branch']} prs={counts['pr']} merges={counts['merge']} "
                f"rows={counts.total()} bytes={len(data)} complete_branches={snapshot['complete_branches']}"
            )
        if args.publish:
            for data in payloads:
                _publish(data, key, args.loopback_port)
            if args.comments:
                post_comments(key, token, args.loopback_port)
        if args.export:
            with open(args.export, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
                out.write(b"[" + b",".join(payloads) + b"]\n")
        return 0
    except (
        OSError,
        subprocess.SubprocessError,
        http.client.HTTPException,
        ValueError,
        OverflowError,
        TypeError,
        KeyError,
        RecursionError,
    ):
        if args.github:
            print(
                "Check saved GitHub credentials and connectivity, or retry with --local.",
                file=sys.stderr,
            )
        print(
            "Refresh failed. Check checkout, limits, output or board access; verify any earlier uploads.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
