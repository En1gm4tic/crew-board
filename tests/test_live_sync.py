"""Explicit offline integration. No GitHub network, secrets, profile or live server."""

import re
import subprocess
import sys
import uuid
from collections import Counter

from live_fixture import ROOT, clean_env, live_board

from board.config import DAY, REPOS
from board.identity import mint


def clone(folder, github):
    """A local repository with merged PRs under refs/remotes/origin, and no network."""
    folder.mkdir(parents=True)

    def git(*args):
        who = ("-c", "user.name=QA", "-c", "user.email=qa@example.com", "-c", "commit.gpgsign=false")
        return subprocess.run(
            ["git", *who, *args],  # noqa: S607 - disposable fixture
            cwd=folder,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", f"https://github.com/{github}.git")
    git("commit", "-q", "--allow-empty", "-m", "Start")
    for number in range(1, 8):
        git("checkout", "-q", "-b", f"feat/{number}")
        git("commit", "-q", "--allow-empty", "-m", f"Work {number}")
        git("checkout", "-q", "main")
        subject = f"Merge pull request #{number} from {github.split('/')[0]}/feat/{number}"
        git("merge", "-q", "--no-ff", "-m", subject, f"feat/{number}")
    git("update-ref", "refs/remotes/origin/main", "main")


def test_local_importer_against_real_service(tmp_path):
    repos = tmp_path / "clones"
    for _, github in REPOS.values():
        clone(repos / github.split("/")[1], github)
    with live_board(tmp_path) as service:
        owner = service.join("alex")
        with service.store.tx(write=True) as db:
            token, _ = mint(db, "alex", "sync", "Loopback QA", DAY)
        credentials = tmp_path / "metadata-only.key"
        credentials.write_text(token, encoding="ascii")
        credentials.chmod(0o600)

        def publish():
            cmd = [
                sys.executable,
                "-B",
                "sync/refresh.py",
                "--local",
                "--root",
                str(repos),
                "--publish",
                "--loopback-port",
                str(service.port),
            ]
            completed = subprocess.run(
                cmd,
                cwd=ROOT,
                env=clean_env(CREW_SYNC_KEY_FILE=str(credentials)),
                capture_output=True,
                text=True,
                timeout=100,
                check=False,
            )
            assert token not in completed.stderr + completed.stdout
            assert completed.returncode == 0, completed.stderr
            print(completed.stdout)
            return {
                repo: (int(rows), int(changed))
                for repo, rows, changed in re.findall(
                    r"(\w+): received=(\d+) changed=(\d+)", completed.stdout
                )
            }

        received = publish()
        assert set(received) == {"api", "app", "server"}
        assert all(rows == changed and rows > 0 for rows, changed in received.values())
        before = owner.get("bootstrap").json()
        from agents.crew import Client

        agent = Client(service.key(owner), service.origin)
        page = agent.call("bootstrap", {})
        assert len(page["areas"]) == 20 and page["area_total"] == len(before["areas"])
        assert page["next_offset"] == 20
        by_id = {r["id"]: r for r in before["areas"]}
        counts = Counter(a["kind"] for a in by_id.values())
        print(
            "Published rows:",
            sum(x[0] for x in received.values()),
            "Stored areas incl derived parents:",
            len(by_id),
            dict(counts),
        )
        assert len(by_id) == len(before["areas"])
        for repo in received:
            data = [x for x in by_id.values() if x["repo"] == repo]
            assert len(data) >= received[repo][0] + 1
            links = [x for x in data if x["kind"] == "merge" and x["pr"] and x["branch"]]
            assert links
            merge = links[0]
            found = agent.call("bootstrap", {"kind": "merge", "repo": repo, "q": merge["ref"]})
            assert found["area_total"] == 1 and found["areas"][0]["id"] == merge["id"]
            pr = by_id[merge["parent_id"]]
            branch = by_id[pr["parent_id"]]
            assert (
                pr["repo"] == branch["repo"] == repo
                and pr["ref"] == str(merge["pr"])
                and branch["ref"] == merge["branch"]
            )
            res = owner.post(
                "threads",
                json={
                    "title": "Local integration only",
                    "area_ids": [merge["id"]],
                    "body": "Will this discussion survive a refresh?",
                    "nonce": str(uuid.uuid4()),
                    "kind": "question",
                },
            )
            res.raise_for_status()
            assert owner.get("threads", params={"area": branch["id"]}).json()["total"] == 1
        second = publish()
        assert second == {repo: (r[0], 0) for repo, r in received.items()}
        after = owner.get("bootstrap").json()
        assert {a["id"] for a in after["areas"]} == set(by_id)
        assert owner.get("threads").json()["total"] == len(received)
        assert all(r["last_sync"] > 0 for r in after["repos"])
