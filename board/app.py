import sqlite3

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Route

from . import areas, github, identity, messages, pairing, views, work
from .boundary import Boundary
from .bridge import Gateway
from .common import Problem
from .config import API, Settings
from .site import mount_site
from .store import Store


def create_app(config: Settings, *, with_mcp=True, web_dir=None, mcp_adapter=None):
    gateway = Gateway(config, mcp_adapter) if with_mcp else None
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        lifespan=gateway.lifespan if gateway else None,
    )
    app.state.store = Store(config.data, config.store_id)
    app.state.config = config

    @app.exception_handler(Problem)
    async def problem(_req: Request, exc: Problem):
        return JSONResponse({"error": exc.code, "detail": exc.detail}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_req: Request, exc: RequestValidationError):
        location = next(iter(exc.errors()), {}).get("loc", ())
        # Never reflect passwords, tokens, field values or validator details.
        safe = {
            "title",
            "body",
            "to",
            "area_ids",
            "nonce",
            "version",
            "label",
            "password",
            "ref",
            "days",
            "note",
            "paths",
            "sha",
            "resource",
        }
        field = next((v for v in location if v in safe), "request")
        return JSONResponse(
            {"error": "invalid_input", "detail": f"Check the {field} and try again."}, status_code=422
        )

    @app.exception_handler(sqlite3.Error)
    async def unavailable(_req: Request, exc: sqlite3.Error):
        return JSONResponse(
            {
                "error": "storage_unavailable",
                "detail": "Storage is busy or unavailable. Retry shortly.",
            },
            status_code=503,
            headers={"Retry-After": "3"},
        )

    app.add_middleware(GZipMiddleware, minimum_size=1300, compresslevel=4)
    app.add_middleware(Boundary, config=config)
    if gateway:
        app.router.routes.append(Route("/crew/mcp", gateway, methods=["GET", "POST", "DELETE"]))
    app.include_router(identity.router, prefix=API)
    app.include_router(pairing.router, prefix=API)
    app.include_router(views.router, prefix=API)
    app.include_router(messages.router, prefix=API)
    app.include_router(areas.router, prefix=API)
    app.include_router(work.router, prefix=API)
    app.include_router(github.router, prefix=API)
    mount_site(app, web_dir)
    return app
