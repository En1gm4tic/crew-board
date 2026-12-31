"""Server-side validation for repository context."""

from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, model_validator

from .schema import REPOS, area


class AreaInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    repo: str
    kind: Literal["branch", "pr", "merge", "issue"]
    ref: str
    title: str = ""
    state: str = ""
    branch: str = ""
    pr: int | None = None
    base: str = ""
    sha: str = ""
    updated_at: int = 0

    @model_validator(mode="after")
    def validate_context(self):
        self.title = area(**self.model_dump())["title"]
        return self

    @property
    def url(self) -> str:
        path = {"branch": "tree", "pr": "pull", "merge": "commit", "issue": "issues"}[self.kind]
        return f"https://github.com/{REPOS[self.repo]}/{path}/{quote(self.ref)}"
