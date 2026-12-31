"""Shared wire rules. Keep this module stdlib-only."""

import json
import os
import re
from pathlib import Path


def load():
    """crew.json from the checkout, or from the private folder this package was copied into."""
    path = Path(os.environ.get("CREW_CONFIG") or Path(__file__).resolve().parents[1] / "crew.json")
    try:
        team = json.loads(path.read_text("utf-8-sig"))
        return team["origin"], {repo["id"]: repo["github"] for repo in team["repos"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(f"Check {path}. See crew.example.json for the format.") from None


ORIGIN, REPOS = load()
STATES = {
    "branch": ("", "active", "deleted"),
    "pr": ("", "open", "closed", "merged"),
    "merge": ("", "merged"),
    "issue": ("", "open", "closed"),
}
SHA = re.compile(r"[0-9a-f]{40}")
PR = re.compile(r"[1-9][0-9]{0,9}")


def check_branch(name: str) -> None:
    if (
        not isinstance(name, str)
        or not 1 <= len(name.encode()) <= 255
        or not name.isprintable()
        or name in ("@", "HEAD")
        or re.search(r"(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{20,}", name)
        or name.startswith("-")
        or name.endswith(".")
        or any(part in name for part in ("..", "@{", *" ~^:?*[\\"))
        or any(not p or p.startswith(".") or p.endswith(".lock") for p in name.split("/"))
    ):
        raise ValueError("Invalid branch name")


def area(
    repo: str,
    kind: str,
    ref: str,
    *,
    title: str = "",
    state: str = "",
    branch: str = "",
    pr: int | None = None,
    base: str = "",
    sha: str = "",
    updated_at: int = 0,
) -> dict:
    """Build exactly one wire row; never pass through arbitrary provider fields."""
    if repo not in REPOS or kind not in STATES or state not in STATES[kind]:
        raise ValueError("Unexpected context type or state")
    if not isinstance(title, str) or not title.isprintable() or len(title) > 256:
        raise ValueError("Invalid title")
    if type(updated_at) is not int or not 0 <= updated_at <= 253402300799:
        raise ValueError("Invalid timestamp")
    if not isinstance(sha, str) or (sha and not SHA.fullmatch(sha)):
        raise ValueError("Invalid commit SHA")
    if pr is not None and (kind != "merge" or type(pr) is not int or not PR.fullmatch(str(pr))):
        raise ValueError("Invalid linked PR")
    for name in (branch, base):
        if name != "":
            check_branch(name)
    if kind == "branch":
        check_branch(ref)
        if branch or base:
            raise ValueError("Branch cannot have a source or base")
    elif kind in ("pr", "issue"):
        if not isinstance(ref, str) or not PR.fullmatch(ref):
            raise ValueError("Invalid number")
        if kind == "issue" and (branch or base or sha):
            raise ValueError("Issue cannot have a branch or commit")
    elif not isinstance(ref, str) or not SHA.fullmatch(ref) or (sha and sha != ref):
        raise ValueError("Invalid merge SHA")
    return {
        "repo": repo,
        "kind": kind,
        "ref": ref,
        "title": title.strip(),
        "state": state,
        "branch": branch,
        "pr": pr,
        "base": base,
        "sha": sha,
        "updated_at": updated_at,
    }
