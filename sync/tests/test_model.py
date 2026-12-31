import pytest
from pydantic import ValidationError

from sync import model


def test_normalized_branch():
    area = model.AreaInput(repo="app", kind="branch", ref="feat/AbC#1")
    assert area.model_dump() == {
        "repo": "app",
        "kind": "branch",
        "ref": "feat/AbC#1",
        "title": "",
        "state": "",
        "branch": "",
        "pr": None,
        "base": "",
        "sha": "",
        "updated_at": 0,
    }
    assert area.url == "https://github.com/acme/app/tree/feat/AbC%231"


SHA = "a" * 40


def test_pull_and_merge():
    pull = model.AreaInput(
        repo="server", kind="pr", ref="19", branch="Hot/Fix", state="merged", title=" Fix 🛠  "
    )
    assert pull.title == "Fix 🛠"
    assert pull.url == "https://github.com/acme/server/pull/19"
    merge = model.AreaInput(repo="api", kind="merge", ref=SHA, pr=19, base="main")
    assert merge.url == f"https://github.com/acme/api/commit/{SHA}"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "@",
        "HEAD",
        "-a",
        "x/",
        ".git",
        "a//b",
        "a..b",
        "abc.",
        "a.lock/b",
        "foo/.bar",
        "a@{b",
        "a b",
        "a\n",
        "a\u202e",
        "foo\\bar",
        "https://evil",
        "x" * 300,
    ],
)
def test_invalid_git_ref(value):
    with pytest.raises(ValidationError):
        model.AreaInput(repo="api", kind="branch", ref=value)


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "other"},
        {"kind": "repo"},
        {"ref": 1},
        {"url": "https://example.org"},
        {"ref": "1\n"},
        {"ref": "#1"},
        {"ref": "01"},
        {"ref": "0"},
        {"ref": "٠١"},
        {"ref": "9" * 30},
        {"pr": 1},
        {"branch": "a/../b"},
        {"base": "http://user"},
        {"title": "foo\nbar"},
        {"title": "x" * 300},
        {"state": "active"},
        {"sha": "abc"},
        {"updated_at": "1"},
        {"updated_at": True},
        {"updated_at": -1},
        {"updated_at": 10**18},
        {"kind": "merge", "ref": SHA.upper()},
        {"kind": "merge", "ref": "abc"},
        {"kind": "merge", "ref": SHA, "pr": False},
        {"kind": "merge", "ref": SHA, "pr": 0},
        {"kind": "merge", "ref": SHA, "sha": "b" * 40},
        {"kind": "branch", "branch": "source"},
    ],
)
def test_invalid_context(change):
    with pytest.raises(ValidationError):
        model.AreaInput.model_validate({"repo": "api", "kind": "pr", "ref": "1", **change})
