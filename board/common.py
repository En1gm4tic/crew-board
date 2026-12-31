import re

from pydantic import BaseModel, ConfigDict


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def require(condition, status, code, detail):
    if not condition:
        raise Problem(status, code, detail)


# A safety net for common accidental pastes, not a DLP scanner.
SECRETS = re.compile(
    r"crew_(?:ai|inv|session|sync)_[\w-]{24,}|gh[opusr]_[a-zA-Z0-9]{30,}|"
    r"github_pat_[\w]{32,}|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"(?:authorization\s*:\s*bearer|x-api-key\s*:)[ \t]+[^\s]{16,}",
    re.IGNORECASE,
)


def shareable(*fields):
    require(
        not any(SECRETS.search(field) for field in fields),
        422,
        "possible_secret",
        "Remove the access key or invitation before sharing this with the team.",
    )
