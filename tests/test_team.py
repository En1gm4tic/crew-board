"""One crew.json defines the team. Growing it is routine; losing someone's history is not possible."""

import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest
from conftest import get, post, send

from board import store
from board.app import create_app
from board.config import REPOS, SEATS, Team

EXAMPLE = json.loads((Path(__file__).resolve().parents[1] / "crew.example.json").read_text("utf8"))


def test_example_and_defaults():
    team = Team.parse(EXAMPLE)
    assert team.seats["alex"] == ("Alex", "atlas", "Atlas")
    assert team.seats["sam"] == ("Sam", "sam-ai", "Sam AI")
    assert Team.parse(team.public(team.origin)) == team


def change(path, value):
    def apply(data):
        *parents, last = path
        for key in parents:
            data = data[key]
        data[last] = value

    return apply


@pytest.mark.parametrize(
    "edit",
    [
        change(["owner"], "nobody"),
        change(["ownr"], "alex"),
        change(["members"], []),
        change(["repos"], []),
        change(["members", 1, "id"], "alex"),
        change(["members", 1, "id"], "Sam Smith"),
        change(["members", 1, "id"], "atlas"),
        change(["members", 1, "name"], " "),
        change(["members", 1, "ai"], "sam-ai"),
        change(["repos", 0, "github"], "https://github.com/acme/app"),
        change(["repos", 0, "github"], "acme/API"),
        change(["repos", 0, "id"], "api"),
        change(["origin"], None),
    ],
)
def test_mistakes_are_explained(edit):
    data = deepcopy(EXAMPLE)
    edit(data)
    with pytest.raises(ValueError, match="crew.json"):
        Team.parse(data)


def test_new_members_and_repositories_join_an_existing_board(team, monkeypatch):
    thread = send(team.owner, to=["sam"])
    post(team.seat("sam"), "/account/names", name="Sammy", ai_name="Sam AI")
    monkeypatch.setitem(SEATS, "jo", ("Jo", "jo-ai", "Jo AI"))
    monkeypatch.setitem(SEATS, "sam", ("Ignored", "sam-ai", "Ignored AI"))
    monkeypatch.setitem(REPOS, "docs", ("Docs", "acme/docs"))
    monkeypatch.setitem(REPOS, "app", ("App", "acme/app-two"))
    before = get(team.owner, "/bootstrap")
    again = create_app(team.config, with_mcp=False)
    after = get(team.owner, "/bootstrap")
    names = {p["id"]: p["name"] for p in after["people"]}
    assert names["jo"] == "Jo" and names["jo-ai"] == "Jo AI" and names["sam"] == "Sammy"
    roots = {a["repo"]: a for a in after["areas"] if a["kind"] == "repo"}
    assert roots["docs"]["url"] == "https://github.com/acme/docs"
    assert roots["app"]["url"] == "https://github.com/acme/app-two"
    assert after["revision"] == before["revision"] + 1
    assert get(team.owner, f"/threads/{thread['id']}")["to"] == ["sam"]
    # An unchanged file writes nothing.
    create_app(team.config, with_mcp=False)
    assert get(team.owner, "/bootstrap")["revision"] == after["revision"]
    assert team.seat("jo") and again


def test_people_and_repositories_cannot_vanish_or_swap_ids(team, monkeypatch):
    with monkeypatch.context() as patch:
        patch.delitem(SEATS, "riley")
        with pytest.raises(sqlite3.DatabaseError, match="missing from crew.json"):
            create_app(team.config, with_mcp=False)
    with monkeypatch.context() as patch:
        patch.delitem(REPOS, "server")
        with pytest.raises(sqlite3.DatabaseError, match="missing from crew.json"):
            create_app(team.config, with_mcp=False)
    for seats in (
        {"sam": ("Sam", "robot", "Robot")},
        {"jo": ("Jo", "sam-ai", "Sam AI")},
    ):
        with monkeypatch.context() as patch:
            for seat, value in seats.items():
                patch.setitem(SEATS, seat, value)
            with pytest.raises(sqlite3.DatabaseError, match="conflicts"):
                create_app(team.config, with_mcp=False)
    assert store.Store(team.config.data, team.config.store_id)


def test_owner_invitation_link(team, tmp_path):
    from board.admin import command

    out = tmp_path / "sam.link"
    command(["invite", "sam", "--link", "--out", str(out)], team.config)
    assert out.read_text().startswith(team.config.origin + "/crew/#invite=crew_inv_")


def test_cookie_name_can_change_without_weakening_it(team):
    from dataclasses import replace

    assert replace(team.config, cookie_name="__Secure-board").cookie == "__Secure-board"
    for bad in ("board", "__Secure-", "__Secure-a b", "__Host-board"):
        with pytest.raises(ValueError, match="CREW_COOKIE"):
            replace(team.config, cookie_name=bad)
