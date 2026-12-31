"""The team comes from crew.json. Only exact origins are accepted; plaintext is for local testing."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

API = "/crew/api"
DAY = 86400
HANDLE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
GITHUB = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def _entry(item, where, required, optional=()):
    if not isinstance(item, dict):
        raise ValueError(f"crew.json: {where} must be an object")  # noqa: TRY004
    unknown = item.keys() - {*required, *optional}
    missing = set(required) - item.keys()
    if unknown or missing:
        names = ", ".join(sorted(unknown or missing))
        raise ValueError(
            f"crew.json: {where} has {'unknown' if unknown else 'missing'} fields: {names}"
        )
    return item


def _handle(value, where):
    if not isinstance(value, str) or not HANDLE.fullmatch(value):
        raise ValueError(f"crew.json: {where} needs a lowercase id of up to 32 letters, digits, - or _")
    return value


def _name(value, where):
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or value != value.strip()
        or not 1 <= len(value) <= 48
    ):
        raise ValueError(f"crew.json: {where} needs a name of 1 to 48 characters")
    return value


def _several(value, where):
    if not isinstance(value, list) or not 1 <= len(value) <= 50:
        raise ValueError(f"crew.json: {where} must list 1 to 50 entries")
    return value


@dataclass(frozen=True)
class Team:
    name: str
    origin: str
    owner: str
    seats: dict  # human id -> (name, AI id, AI name)
    repos: dict  # repo id -> (name, "owner/repository")
    resources: dict  # resource id -> (name, human owner or "", slots)

    @classmethod
    def parse(cls, data):
        _entry(data, "the file", ("name", "origin", "owner", "members", "repos"), ("resources",))
        seats, handles = {}, []
        for item in _several(data["members"], "members"):
            _entry(item, "a member", ("id", "name"), ("ai",))
            seat, name = _handle(item["id"], "a member"), _name(item["name"], "a member")
            ai = _entry(item.get("ai", {}), f"the AI of {seat}", (), ("id", "name"))
            ai_id = _handle(ai.get("id", seat + "-ai"), f"the AI of {seat}")
            seats[seat] = (name, ai_id, _name(ai.get("name", name + " AI"), f"the AI of {seat}"))
            handles += [seat, ai_id]
        if len(set(handles)) != len(handles):
            raise ValueError("crew.json: every person and AI needs a different id")
        if data["owner"] not in seats:
            raise ValueError("crew.json: owner must be the id of a member")
        repos = {}
        for item in _several(data["repos"], "repos"):
            _entry(item, "a repository", ("id", "name", "github"))
            slug = _handle(item["id"], "a repository")
            if not isinstance(item["github"], str) or not GITHUB.fullmatch(item["github"]):
                raise ValueError(f"crew.json: repository {slug} needs github set to owner/name")
            if slug in repos:
                raise ValueError(f"crew.json: repository {slug} is listed twice")
            repos[slug] = (_name(item["name"], f"repository {slug}"), item["github"])
        if len({github.lower() for _, github in repos.values()}) != len(repos):
            raise ValueError("crew.json: a GitHub repository is listed twice")
        resources = {}
        for item in _several(data["resources"], "resources") if data.get("resources") else ():
            _entry(item, "a resource", ("id", "name"), ("owner", "slots"))
            slug, holder = _handle(item["id"], "a resource"), item.get("owner", "")
            slots = item.get("slots", 1)
            if slug in resources:
                raise ValueError(f"crew.json: resource {slug} is listed twice")
            if holder and holder not in seats:
                raise ValueError(f"crew.json: the owner of {slug} must be the id of a member")
            if type(slots) is not int or not 1 <= slots <= 50:
                raise ValueError(f"crew.json: {slug} needs 1 to 50 slots")
            resources[slug] = (_name(item["name"], f"resource {slug}"), holder, slots)
        if not isinstance(data["origin"], str):
            raise ValueError("crew.json: origin must be a web address")  # noqa: TRY004
        return cls(
            _name(data["name"], "the board"), data["origin"], data["owner"], seats, repos, resources
        )

    def public(self, origin):
        """The part a teammate's client needs. There are no secrets in crew.json."""
        return {
            "name": self.name,
            "origin": origin,
            "owner": self.owner,
            "members": [
                {"id": seat, "name": name, "ai": {"id": ai, "name": ai_name}}
                for seat, (name, ai, ai_name) in self.seats.items()
            ],
            "repos": [
                {"id": slug, "name": name, "github": github}
                for slug, (name, github) in self.repos.items()
            ],
            "resources": [
                {"id": slug, "name": name, "owner": holder, "slots": slots}
                for slug, (name, holder, slots) in self.resources.items()
            ],
        }


def load_team():
    path = Path(os.environ.get("CREW_CONFIG") or Path(__file__).resolve().parents[1] / "crew.json")
    try:
        return Team.parse(json.loads(path.read_text("utf-8-sig")))
    except FileNotFoundError:
        raise SystemExit(f"No {path}. Copy crew.example.json to crew.json and edit it.") from None
    except ValueError as exc:
        raise SystemExit(f"Check {path}: {exc}") from None


TEAM = load_team()
SEATS, OWNER, REPOS, RESOURCES = TEAM.seats, TEAM.owner, TEAM.repos, TEAM.resources
PUBLIC_ORIGIN = TEAM.origin


@dataclass(frozen=True)
class Settings:
    data: Path
    origin: str = PUBLIC_ORIGIN
    bind: str = "127.0.0.1"
    port: int = 8874
    forwarded_from: str = ""
    store_id: str = ""
    webhook_secret: str = field(default="", repr=False)
    cookie_name: str = "__Secure-crew"

    def __post_init__(self):
        url = urlsplit(self.origin)
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or self.origin != f"{url.scheme}://{url.netloc}"
            or url.scheme not in ("http", "https")
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("CREW_ORIGIN must be an exact origin with no path")
        if not self.secure and (
            url.hostname not in {"localhost", "127.0.0.1"} or self.bind != "127.0.0.1"
        ):
            raise ValueError("HTTP is only allowed on loopback")
        if (self.secure or self.store_id) and not re.fullmatch(r"[0-9a-f]{32}", self.store_id):
            raise ValueError("Set CREW_STORE_ID to the expected store identity before starting Crew.")
        if self.webhook_secret and len(self.webhook_secret) < 32:
            raise ValueError("CREW_WEBHOOK_SECRET needs at least 32 random characters")
        if not re.fullmatch(r"__Secure-[a-z][a-z0-9-]{0,40}", self.cookie_name):
            raise ValueError("CREW_COOKIE must start with __Secure- followed by lowercase letters")

    @property
    def secure(self):
        return self.origin.startswith("https://")

    @property
    def cookie(self):
        return self.cookie_name if self.secure else "crew-dev"

    @classmethod
    def from_env(cls):
        env = os.environ
        return cls(
            Path(env.get("CREW_DATA", ".data")).resolve(),
            env.get("CREW_ORIGIN", PUBLIC_ORIGIN),
            env.get("CREW_BIND", "127.0.0.1"),
            int(env.get("CREW_PORT", "8874")),
            env.get("CREW_PROXY_IP", ""),
            env.get("CREW_STORE_ID", ""),
            env.get("CREW_WEBHOOK_SECRET", ""),
            env.get("CREW_COOKIE") or "__Secure-crew",
        )


if __name__ == "__main__":
    # Used by deploy/initialize.sh to validate crew.json and name the HTTPS host.
    Settings(Path("."), store_id="0" * 32)
    print(urlsplit(PUBLIC_ORIGIN).netloc)
