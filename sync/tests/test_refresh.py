import json
import os
import subprocess
from pathlib import Path

import pytest

from sync import refresh
from sync.model import AreaInput

A, B, C = "a" * 40, "b" * 40, "c" * 40


def fixture_git(monkeypatch, origin="https://github.com/acme/api.git"):
    def git(cmd, **kw):
        assert Path(cmd[0]).is_absolute() and Path(cmd[0]).stem == "git"
        assert kw["cwd"] == Path("repos/api")
        assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kw["env"]["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert "CREW_SYNC_KEY" not in kw["env"]
        if "config" in cmd:
            assert "remote.origin.url" in cmd
            data = origin + "\n"
        elif "for-each-ref" in cmd:
            assert cmd[-1] == "refs/remotes/origin/"
            data = f"HEAD\t{A}\t10\trefs/remotes/origin/main\nmain\t{A}\t10\t\n"
        else:
            assert "log" in cmd and "--merges" in cmd and "--stdin" in cmd
            assert "--all" not in cmd and kw["input"] == (A + "\n").encode()
            data = (
                f"{B}\t9\tMerge pull request #23 from acme/feat/Gone\0"
                f"{C}\t8\tMerge branch 'private-worktree' into C:/sensitive/path\0"
            )
        return subprocess.CompletedProcess(cmd, 0, data.encode())

    monkeypatch.setenv("CREW_SYNC_KEY", "not-for-git")
    monkeypatch.setattr(subprocess, "run", git)


def test_git_ignores_project_and_relative_path_entries(monkeypatch, tmp_path):
    project = tmp_path / "checkout"
    local = project / "scripts"
    local.mkdir(parents=True)
    (project / ".git").touch()  # a linked worktree uses a file, not a directory
    trusted = tmp_path / "installed git"
    trusted.mkdir()
    name = "git.exe" if os.name == "nt" else "git"
    for folder in (project, local, trusted):
        (folder / name).touch()
        (folder / name).chmod(0o755)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(project), str(local), str(trusted)]))
    assert Path(refresh._git_executable()) == (trusted / name).resolve()
    assert refresh._git_env()["PATH"] == str(trusted.resolve())
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(project), str(local)]))
    with pytest.raises(FileNotFoundError):
        refresh._git_executable()


def test_local_snapshot(monkeypatch):
    fixture_git(monkeypatch)
    snapshot = refresh.local_snapshot("api", Path("repos"))
    assert snapshot.keys() == {"repo", "complete_branches", "areas"}
    assert snapshot["repo"] == "api" and snapshot["complete_branches"] is False
    areas = [AreaInput.model_validate(a) for a in snapshot["areas"]]
    rows = {(a.kind, a.ref): a for a in areas}
    assert rows.keys() == {("branch", "main"), ("pr", "23"), ("merge", B), ("merge", C)}
    assert rows["branch", "main"].sha == A
    assert rows["pr", "23"].branch == "feat/Gone"
    assert rows["pr", "23"].state == "merged"
    assert rows["merge", B].pr == 23
    assert rows["merge", C].updated_at == 8
    assert all(not a.title for a in areas)
    assert not any(s in json.dumps(snapshot) for s in ("private-worktree", "sensitive", "not-for-git"))


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com.evil/acme/api.git",
        "https://github.com/acme/app.git",
    ],
)
def test_wrong_checkout_rejected(monkeypatch, origin):
    fixture_git(monkeypatch, origin)
    with pytest.raises(ValueError):
        refresh.local_snapshot("api", Path("repos"))


def test_explicit_local_export(monkeypatch, tmp_path, capsys):
    fixture_git(monkeypatch)
    out = tmp_path / "batch.json"
    assert (
        refresh.main(["--local", "--root", "repos", "--repo", "api", "--dry-run", "--export", str(out)])
        == 0
    )
    assert json.loads(out.read_bytes()) == [refresh.local_snapshot("api", Path("repos"))]
    stdout, stderr = capsys.readouterr()
    assert "api" in stdout and "not-for-git" not in stdout + stderr
    assert "feat/Gone" not in stdout + stderr
    assert refresh.main(["--local", "--root", "repos", "--repo", "api", "--export", str(out)]) != 0


def test_row_and_byte_limits():
    row = AreaInput(repo="api", kind="branch", ref="main").model_dump()
    for count, title in [(4001, ""), (4000, "🎞" * 256)]:
        rows = [dict(row, ref=str(i), title=title) for i in range(count)]
        with pytest.raises(ValueError):
            refresh.encode({"repo": "api", "areas": rows, "complete_branches": False})


def test_source_required():
    with pytest.raises(SystemExit) as err:
        refresh.main([])
    assert err.value.code == 2


class Response:
    def __init__(self, value, status=200, link=None):
        self.status, self.link = status, link
        self.data = json.dumps(value).encode()

    def getheader(self, name, default=None):
        return {"link": self.link, "location": "https://malicious.invalid/redirect"}.get(
            name.lower(), default
        )

    def read(self, limit):
        return self.data[:limit]


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    import http.client
    import socket

    calls, responses = [], []

    def forbidden(*a, **kw):
        pytest.fail("No live sockets or credential lookup")

    class Connection:
        def __init__(self, host, port=None, *, timeout):
            self.host, self.port = host, port
            assert 0 < timeout <= 30

        def request(self, method, path, body=None, headers=None):
            calls.append((self.host, self.port, method, path, body, headers))

        def getresponse(self):
            result = responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        def close(self):
            pass

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.delenv("CREW_SYNC_KEY", raising=False)
    monkeypatch.delenv("CREW_SYNC_KEY_FILE", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return calls, responses


BRANCH = {"name": "main", "commit": {"sha": A}, "protected": True, "url": "secret-data"}
PULL = {
    "number": 3,
    "state": "closed",
    "merged_at": "2024-01-01T00:00:00Z",
    "merge_commit_sha": B,
    "title": "private untrusted text",
    "body": "secret-data",
    "updated_at": "2024-01-02T00:00:00Z",
    "base": {"ref": "main"},
    "head": {"ref": "feature/gone", "sha": C},
    "url": "secret-data",
}


def test_github_projection_and_pagination(wire):
    calls, responses = wire
    responses.extend(
        [
            Response([BRANCH], link='<https://api.github.com.evil/redirect>; rel="next"'),
            Response([dict(BRANCH, name="feature")]),
            Response([PULL, dict(PULL, number=4, state="open", merged_at=None)]),
        ]
    )
    body = refresh.github_snapshot("api", "gh-secret")
    assert body["complete_branches"] is True
    rows = {(x["kind"], x["ref"]): AreaInput.model_validate(x) for x in body["areas"]}
    assert len(rows) == 5
    assert rows["branch", "feature"].sha == A
    assert rows["pr", "3"].state == "merged"
    assert rows["pr", "4"].state == "open"
    assert rows["merge", B].pr == 3
    assert rows["merge", B].updated_at == 1704067200
    assert rows["merge", B].branch == "feature/gone" and rows["merge", B].base == "main"
    assert all(
        value not in json.dumps(body)
        for value in ("secret-data", "gh-secret", "private untrusted text")
    )
    assert len(calls) == 3 and "page=2" in calls[1][3] and "state=all" in calls[2][3]
    for host, port, method, path, data, headers in calls:
        assert (host, port, method, data) == ("api.github.com", None, "GET", None)
        assert path.startswith("/repos/acme/api/")
        assert headers["Authorization"] == "Bearer gh-secret"


@pytest.mark.parametrize(
    "reply",
    [
        Response([], 302),
        Response([], 429),
        Response([]),
        Response([BRANCH, BRANCH]),
        Response([{}]),
        Response("x" * 9000000),
    ],
)
def test_bad_github_pages_fail_closed(wire, reply):
    calls, responses = wire
    responses.append(reply)
    with pytest.raises(ValueError):
        refresh.github_snapshot("api", "gh-secret")
    assert len(calls) == 1


@pytest.fixture
def manager(monkeypatch):
    def fake(cmd, **kw):
        assert Path(cmd[0]).is_absolute() and Path(cmd[0]).stem == "git"
        assert cmd[1:] == ["credential-manager", "get"]
        assert kw["cwd"] == Path(cmd[0]).parent
        assert kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kw["env"]["GCM_INTERACTIVE"] == "never"
        assert "CREW_SYNC_KEY" not in kw["env"]
        assert kw["input"] == b"protocol=https\nhost=github.com\n\n"
        return subprocess.CompletedProcess(cmd, 0, b"username=private\npassword=gh-secret\n\n")

    monkeypatch.setattr(subprocess, "run", fake)


def test_github_opt_in_dry_run(wire, manager, capsys):
    calls, responses = wire
    responses.extend([Response([BRANCH]), Response([PULL])])
    assert refresh.main(["--github", "--dry-run", "--repo", "api"]) == 0
    assert len(calls) == 2 and all(c[2] == "GET" for c in calls)
    assert "gh-secret" not in str(capsys.readouterr())


def test_no_credential(wire, monkeypatch, capsys):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, b"username=private\n")
    )
    assert refresh.main(["--github"]) == 1
    assert not wire[0]
    err = capsys.readouterr().err
    assert "private" not in err and "--local" in err


@pytest.mark.parametrize(
    "bad",
    [
        OSError("gh-secret"),
        Response({"error": "gh-secret"}, 401),
        Response([{"number": 1}]),
        Response([dict(PULL, head=None)]),
    ],
)
def test_network_or_data_failure_does_not_upload(wire, manager, monkeypatch, capsys, bad):
    monkeypatch.setenv("CREW_SYNC_KEY", "sync-secret")
    calls, responses = wire
    responses.extend([Response([BRANCH]), bad])
    assert refresh.main(["--github", "--repo", "api", "--publish"]) == 1
    assert len(calls) == 2 and all(c[2] == "GET" for c in calls)
    assert "secret" not in str(capsys.readouterr())


@pytest.mark.parametrize(
    "opts",
    [
        ["--publish", "--dry-run"],
        ["--publish", "--export", "name"],
        ["--publish", "--loopback-port", "8874@evil"],
        ["--publish", "--loopback-port", "65536"],
        ["--publish", "--loopback-port", "0"],
        ["--pub"],
        ["--publish", "--url", "http://***@evil/"],
    ],
)
def test_no_destination_overrides(opts):
    with pytest.raises(SystemExit) as err:
        refresh.main(["--github", *opts])
    assert err.value.code == 2


def test_sync_key_required_before_github(wire, capsys):
    assert refresh.main(["--github", "--publish"]) == 1
    assert "CREW_SYNC_KEY" in capsys.readouterr().err and not wire[0]


def test_separate_credentials(wire, manager, monkeypatch, capsys):
    monkeypatch.setenv("CREW_SYNC_KEY", "sync-secret")
    monkeypatch.setenv("CREW_ORIGIN", "https://malicious.invalid/")
    calls, responses = wire
    responses.extend(
        [Response([BRANCH]), Response([PULL]), Response({"ok": True, "received": 3, "changed": 1})]
    )
    assert refresh.main(["--github", "--repo", "api", "--publish"]) == 0
    assert len(calls) == 3
    assert all("sync-secret" not in str(call) for call in calls[:2])
    host, port, method, path, data, headers = calls[-1]
    assert (host, port, method, path) == ("crew.example.com", None, "POST", "/crew/api/sync")
    assert (
        headers["Authorization"] == "Bearer sync-secret"
        and headers["Content-Type"] == "application/json"
    )
    assert json.loads(data)["complete_branches"] is True and "gh-secret" not in str(calls[-1])
    assert "secret" not in str(capsys.readouterr())


@pytest.mark.parametrize(
    "reply",
    [
        Response({}, 302),
        Response({"ok": False}),
        Response({"ok": True, "received": 5, "changed": 2}),
        Response({"ok": True, "received": 4, "changed": False}),
    ],
)
def test_loopback_and_bad_ack(wire, monkeypatch, reply, capsys):
    fixture_git(monkeypatch)
    calls, responses = wire
    responses.append(reply)
    assert (
        refresh.main(
            ["--local", "--root", "repos", "--repo", "api", "--publish", "--loopback-port", "8874"]
        )
        == 1
    )
    assert len(calls) == 1 and calls[0][:4] == ("127.0.0.1", 8874, "POST", "/crew/api/sync")
    assert "not-for-git" not in str(capsys.readouterr())


def test_reflected_github_token_is_not_forwarded(wire, manager, monkeypatch):
    monkeypatch.setenv("CREW_SYNC_KEY", "sync-secret")
    calls, responses = wire
    responses.extend([Response([dict(BRANCH, name="topic/gh-secret")]), Response([])])
    assert refresh.main(["--github", "--repo", "api", "--publish"]) == 1
    assert all(c[2] == "GET" for c in calls)


@pytest.mark.parametrize("link", ["<ignored>; rel = next", '<ignored>; rel="next prev"'])
def test_short_page_with_next_never_looks_complete(wire, link):
    calls, replies = wire
    replies.extend([Response([BRANCH], link=link), Response([])])
    with pytest.raises(ValueError):
        refresh.github_snapshot("api", "gh-secret")
    assert len(calls) == 2 and "branches?" in calls[-1][3]


@pytest.mark.parametrize("bad", ["ghp_example", "github_pat_example", "contains whitespace"])
def test_reject_wrong_key_before_github(wire, monkeypatch, bad):
    monkeypatch.setenv("CREW_SYNC_KEY", bad)
    assert refresh.main(["--github", "--publish"]) == 1
    assert not wire[0]


def test_credentials_in_names_do_not_export(wire, manager, tmp_path):
    out = tmp_path / "unsafe.json"
    calls, replies = wire
    replies.extend([Response([dict(BRANCH, name="topic/github_pat_" + "a" * 40)]), Response([])])
    assert refresh.main(["--github", "--repo", "api", "--export", str(out)]) == 1
    assert not out.exists() and all(c[2] == "GET" for c in calls)


def test_use_private_key_file_not_an_env_secret(wire, manager, monkeypatch, tmp_path, capsys):
    path = tmp_path / "private.key"
    raw = "crew_sync_" + "f" * 43
    path.write_text(raw + "\n")
    path.chmod(0o600)
    monkeypatch.delenv("CREW_SYNC_KEY", raising=False)
    monkeypatch.setenv("CREW_SYNC_KEY_FILE", str(path))
    calls, responses = wire
    responses.extend(
        [Response([BRANCH]), Response([PULL]), Response({"ok": True, "received": 3, "changed": 1})]
    )
    assert refresh.main(["--github", "--repo", "api", "--publish"]) == 0
    assert calls[-1][-1]["Authorization"] == "Bearer " + raw
    assert raw not in str(calls[:-1]) + str(capsys.readouterr())
    assert raw not in str(refresh._git_env()) and str(path) not in str(refresh._git_env())


def test_invalid_private_file_does_not_fall_back_or_start_github(
    wire, manager, monkeypatch, tmp_path, capsys
):
    path = tmp_path / "private.key"
    monkeypatch.setenv("CREW_SYNC_KEY", "fallback")
    for content in ["", "x" * 10000, "row\nrow", "crew_ai_" + "x" * 43, "ghp_" + "x" * 36]:
        path.write_text(content)
        path.chmod(0o600)
        monkeypatch.setenv("CREW_SYNC_KEY_FILE", str(path))
        assert refresh.main(["--github", "--repo", "api", "--publish"]) == 1
        assert not wire[0]
    for bad in [tmp_path, tmp_path / "missing", "relative.key"]:
        monkeypatch.setenv("CREW_SYNC_KEY_FILE", str(bad))
        assert refresh.main(["--github", "--repo", "api", "--publish"]) == 1
        assert not wire[0]
    assert str(path) not in str(capsys.readouterr())


NODE = {
    "number": 3,
    "isDraft": False,
    "mergeable": "CONFLICTING",
    "reviewDecision": None,
    "headRefOid": C,
    "latestOpinionatedReviews": {"nodes": [{"state": "APPROVED"}]},
    "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]},
    "files": {"totalCount": 1, "nodes": [{"path": "src/a.py"}]},
}


def graph(*nodes, more=False):
    page = {"pageInfo": {"hasNextPage": more, "endCursor": "x"}, "nodes": list(nodes)}
    return Response({"data": {"repository": {"pullRequests": page}}})


ISSUE = {"number": 8, "state": "open", "updated_at": "2024-01-02T00:00:00Z", "title": "Crash"}


def test_details_are_opt_in_and_titles_separately(wire):
    calls, responses = wire
    responses += [
        Response([BRANCH]),
        Response([PULL]),
        Response([ISSUE, {**ISSUE, "number": 9, "pull_request": {}}]),
        graph(NODE, more=True),
        graph(dict(NODE, number=4, commits={"nodes": []}, reviewDecision="REVIEW_REQUIRED")),
    ]
    body = refresh.github_snapshot("api", "gh-secret", details=True)
    assert body["complete_issues"] and [a["ref"] for a in body["areas"] if a["kind"] == "issue"] == [
        "8"
    ]
    assert "Crash" not in json.dumps(body)
    first, second = body["status"]
    assert (first["checks"], first["review"], first["conflict"]) == ("fail", "approved", "conflict")
    assert (second["checks"], second["review"]) == ("none", "pending")
    assert calls[3][2:4] == ("POST", "/graphql") and "mutation" not in calls[3][4].decode()
    responses += [Response([BRANCH]), Response([PULL]), Response([ISSUE]), graph()]
    named = refresh.github_snapshot("api", "gh-secret", details=True, titles=True)
    assert {"Crash", "private untrusted text"} <= {a["title"] for a in named["areas"]}
    assert refresh._title({"title": "ghp_" + "a" * 30}, True) == ""


def test_missing_permissions_leave_out_details_only(wire, capsys):
    _, responses = wire
    responses += [Response([BRANCH]), Response([PULL]), Response({}, 403), Response({"errors": [1]})]
    body = refresh.github_snapshot("api", "gh-secret", details=True)
    assert "status" not in body and "complete_issues" not in body and body["complete_branches"]
    assert "not available" in capsys.readouterr().err


def test_comments_post_once_even_after_an_interruption(wire, manager, monkeypatch):
    monkeypatch.setenv("CREW_SYNC_KEY", "sync-secret")
    calls, responses = wire
    link = "https://github.com/acme/api/issues/8#issuecomment-1"
    item = {"id": 5, "repo": "api", "number": 8, "body": "Agreed."}
    args = ["--github", "--repo", "api", "--publish", "--comments"]
    sync = [Response([BRANCH]), Response([PULL]), Response({"ok": True, "received": 3, "changed": 0})]
    responses += [*sync, Response({"items": [item]}), Response([]), Response({"html_url": link}, 201)]
    responses += [Response({"ok": True})]
    assert refresh.main(args) == 0
    made = calls[5]
    assert made[:4] == ("api.github.com", None, "POST", "/repos/acme/api/issues/8/comments")
    assert json.loads(made[4]) == {"body": "Agreed.\n\n<!-- crew:5 -->"}
    assert made[5]["Authorization"] == "Bearer gh-secret"
    assert calls[6][3] == "/crew/api/outbox/5/posted" and json.loads(calls[6][4]) == {"url": link}
    calls.clear()
    done = {"body": "Agreed.\n\n<!-- crew:5 -->", "html_url": link}
    responses += [
        Response([BRANCH]),
        Response([PULL]),
        Response({"ok": True, "received": 3, "changed": 0}),
    ]
    responses += [Response({"items": [item]}), Response([done]), Response({"ok": True})]
    assert refresh.main(args) == 0
    assert [c[2] for c in calls if c[0] == "api.github.com"] == ["GET", "GET", "GET"]
    for bad in (
        ["--local", "--details"],
        ["--github", "--comments"],
        ["--local", "--publish", "--comments"],
    ):
        with pytest.raises(SystemExit):
            refresh.main(bad)


def test_an_action_token_replaces_the_credential_manager(wire, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "from-actions")
    wire[1].extend([Response([BRANCH]), Response([PULL])])
    assert refresh.main(["--github", "--repo", "api"]) == 0
    assert all(c[5]["Authorization"] == "Bearer from-actions" for c in wire[0])
