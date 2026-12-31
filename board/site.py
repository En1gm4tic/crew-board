"""Fixed download targets. Only the intended web directory is public."""

import io
import json
import zipfile
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from starlette.staticfiles import StaticFiles

from .common import require
from .config import TEAM
from .identity import identify
from .store import check_layout

ROOT = Path(__file__).resolve().parent.parent
router = APIRouter()


@router.get("/crew")
def slash():
    return RedirectResponse("/crew/", status_code=308)


@router.get("/crew/healthz")
def health(request: Request):
    with request.app.state.store.tx() as db:
        check_layout(db)
    return {"ok": True}


# Never recursively package a client install: it might include a key or local config.
KIT_FILES = (
    "crew.py",
    "desktop.py",
    "WINDOWS.md",
    "Connect Crew.cmd",
    "README.md",
    "crew_alerts/__init__.py",
    "crew_alerts/plugin.yaml",
    "crew_alerts/run_sync.py",
)


def bundle(origin):
    # The kit is generic. This generated file is what points it at one board.
    team = json.dumps(TEAM.public(origin), indent=2, ensure_ascii=False).encode() + b"\n"
    files = {name: (ROOT / "agents" / name).read_bytes() for name in KIT_FILES}
    files |= {"crew.json": team, "crew_alerts/crew.json": team}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, raw in files.items():
            member = zipfile.ZipInfo("Crew/" + name)
            member.create_system = 3
            member.external_attr = 0o100600 << 16
            # Text-only allowlist. Deliver a native Windows launcher even from
            # a Linux image unpacked from a Git archive (LF in the index).
            raw = raw.replace(b"\r\n", b"\n")
            if name.endswith(".cmd"):
                raw = raw.replace(b"\n", b"\r\n")
            z.writestr(member, raw, compress_type=zipfile.ZIP_DEFLATED)
    return archive.getvalue()


@router.get("/crew/download/{name}")
def download(request: Request, name: str):
    with request.app.state.store.tx() as db:
        identify(db, request, human=True)
    require(name == "agent-kit.zip", 404, "not_found", "That download does not exist.")
    return Response(
        bundle(request.app.state.config.origin),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="Crew.zip"'},
    )


def mount_site(app: FastAPI, web_dir=None):
    app.include_router(router)
    app.mount(
        "/crew", StaticFiles(directory=web_dir or ROOT / "web", html=True, check_dir=False), name="web"
    )
