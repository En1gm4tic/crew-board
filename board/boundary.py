"""HTTP policy shared by browser, JSON endpoints, static files and MCP."""

import json
import math
import time
from collections import OrderedDict
from ipaddress import ip_address, ip_network
from threading import Lock
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from .common import Problem
from .config import API
from .identity import identify


def check_sync(request):
    # This is the only endpoint with a multi-MiB body. Authenticate before
    # decoding or validating that body, then recheck in the write transaction.
    with request.app.state.store.tx() as db:
        try:
            return identify(db, request, sync=True)
        except Problem:
            return None


def unambiguous_json(raw):
    def pairs(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("duplicate key")
        return obj

    def invalid(_value):
        raise ValueError("non-finite value")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
        # Check for lone surrogates and numeric overflow before any request reaches a handler.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf8")
        return True
    except (ValueError, RecursionError, OverflowError):
        return False


class Budget:
    """One process, bounded memory, monotonic clock; no client-provided XFF."""

    def __init__(self):
        self.buckets = OrderedDict()
        self.lock = Lock()

    def attempt(self, key, burst, per_minute):
        with self.lock:
            now = time.monotonic()
            prev, last = self.buckets.pop(key, (burst, now))
            budget = min(burst, prev + max(0, now - last) * per_minute / 60)
            self.buckets[key] = (budget - 1 if budget >= 1 else budget, now)
            if len(self.buckets) > 8192:
                self.buckets.popitem(last=False)
            return 0 if budget >= 1 else max(1, math.ceil((1 - budget) * 60 / per_minute))


def client_address(scope, headers, cfg):
    peer = (scope.get("client") or ("unknown",))[0]
    if cfg.forwarded_from and peer == cfg.forwarded_from:
        peer = headers.get("x-crew-client", peer)
    try:
        ip = ip_address(peer)
        return str(ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)
    except ValueError:
        return "unknown"


class Boundary:
    def __init__(self, app, config):
        self.app = app
        self.config = config
        self.host = urlsplit(config.origin).netloc.lower()
        self.limits = Budget()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        method, path = scope["method"], scope["path"]
        headers = Headers(scope=scope)
        cfg = self.config

        async def secure_send(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["Cache-Control"] = "private, no-store, no-transform"
                h["Content-Security-Policy"] = (
                    "default-src 'none'; script-src 'self'; style-src 'self'; "
                    "img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; "
                    "form-action 'self'; frame-ancestors 'none'; object-src 'none'"
                )
                h["X-Frame-Options"] = "DENY"
                h["X-Content-Type-Options"] = "nosniff"
                h["Referrer-Policy"] = "no-referrer"
                h["Cross-Origin-Resource-Policy"] = "same-origin"
                h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            await send(message)

        async def reject(status, code, detail, extra=None):
            return await JSONResponse(
                {"error": code, "detail": detail}, status_code=status, headers=extra
            )(scope, receive, secure_send)

        for key in ("host", "origin", "authorization", "content-length", "content-type"):
            if len(headers.getlist(key)) > 1:
                return await reject(400, "invalid_headers", "Ambiguous request headers.")
        host = headers.get("host", "").lower()
        peer = (scope.get("client") or ("",))[0]
        internal = peer == "127.0.0.1" and host == f"127.0.0.1:{cfg.port}"
        if not internal and host != self.host:
            return await reject(400, "wrong_host", "Open the configured board address.")
        if len(path) > 512 or len(scope.get("query_string", b"")) > 4096:
            return await reject(414, "too_long", "Shorten the address.")
        if not path.startswith("/crew/") and path != "/crew":
            return await reject(404, "not_found", "Page not found.")
        if method not in ("GET", "HEAD", "POST", "DELETE"):
            return await reject(405, "method", "Method not allowed.")
        if method == "DELETE" and path != "/crew/mcp":
            return await reject(405, "method", "Method not allowed.")
        origin = headers.get("origin")
        if origin is not None and origin != cfg.origin:
            return await reject(403, "origin", "Use the original board address.")
        # The signature is checked against the raw body before anything is parsed or stored.
        signed = path == API + "/github" and headers.get("x-hub-signature-256")
        public_device = path in {API + "/device/start", API + "/device/token"}
        if method in ("POST", "DELETE"):
            if (
                not origin
                and not public_device
                and not signed
                and not headers.get("authorization", "").startswith("Bearer ")
                and path != "/crew/mcp"
            ):
                return await reject(403, "origin", "Use the original board address.")
            if headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
                return await reject(403, "origin", "Use the original board address.")
        if path.startswith(API) or path == "/crew/mcp":
            addr = client_address(scope, headers, cfg)
            if path in {
                API + suffix
                for suffix in (
                    "/auth/login",
                    "/auth/join",
                    "/auth/password",
                    "/auth/check",
                    "/account/pair",
                    "/account/pair/check",
                    "/device/start",
                )
            }:
                delay = self.limits.attempt((addr, path), 12, 12)
                delay = max(delay, self.limits.attempt(("shared", "identity"), 80, 80))
            elif method == "POST" and path != "/crew/mcp":
                delay = self.limits.attempt((addr, "post"), 160, 180)
            else:
                delay = self.limits.attempt((addr, "read"), 480, 480)
            if delay:
                return await reject(
                    429,
                    "slow_down",
                    "Too many requests. Try again shortly.",
                    {"Retry-After": str(delay)},
                )
        if method == "POST":
            if (
                headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                or headers.get("content-encoding", "identity").lower() != "identity"
            ):
                return await reject(415, "json_required", "Send uncompressed JSON.")
            limit = (
                3 * 1024 * 1024
                if path == API + "/sync" or signed
                else (160 * 1024 if path == "/crew/mcp" else 65536)
            )
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                return await reject(400, "invalid_length", "Check the request size.")
            if not 0 <= length <= limit:
                return await reject(413, "too_large", "The request exceeds the size limit.")
            if path == API + "/sync" and not await run_in_threadpool(check_sync, Request(scope)):
                return await reject(401, "unauthorized", "Check your repository sync key.")
            data = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                data.extend(event.get("body", b""))
                if len(data) > limit:
                    return await reject(413, "too_large", "The request exceeds the size limit.")
                if not event.get("more_body"):
                    break
            valid = (
                await run_in_threadpool(unambiguous_json, data)
                if len(data) > 65536
                else unambiguous_json(data)
            )
            if not valid:
                return await reject(
                    400, "invalid_json", "Send a valid UTF-8 JSON document with distinct keys."
                )
            original = receive
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": bytes(data), "more_body": False}
                return await original()

            receive = replay
        await self.app(scope, receive, secure_send)
