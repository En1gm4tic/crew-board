"""Never forward a personal browser session into MCP."""

from contextlib import asynccontextmanager

from asgi_lifespan import LifespanManager
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from .common import Problem
from .identity import identify


class Gateway:
    def __init__(self, config, adapter=None):
        if adapter is None:
            from agents.mcp_server import create_mcp

            adapter = create_mcp(f"http://127.0.0.1:{config.port}", config.origin)
        self.adapter = adapter
        self.running = None

    @asynccontextmanager
    async def lifespan(self, app):
        async with LifespanManager(self.adapter) as manager:
            self.running = manager.app
            try:
                yield
            finally:
                self.running = None

    @staticmethod
    def check(request):
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return False
        with request.app.state.store.tx() as db:
            try:
                return identify(db, request).kind == "ai"
            except Problem:
                return False

    async def __call__(self, scope, receive, send):
        if not await run_in_threadpool(self.check, Request(scope)):
            return await JSONResponse(
                {"error": "unauthorized", "detail": "Connect your AI to Crew."},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="Crew"'},
            )(scope, receive, send)
        without_cookies = [(k, v) for k, v in scope["headers"] if k.lower() != b"cookie"]
        await self.running({**scope, "headers": without_cookies}, receive, send)
