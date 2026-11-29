# What it is for: the wrappers around every request: the size cap on form bodies, the security headers on every response and the static-file handler that sets cache lifetimes.
# What uses it: create_app in app/main.py adds them; app/web/routes/public.py reads the static cache lifetime.
# What would break without it: oversized form posts would reach the parser, responses would carry no security headers and static files would lose their cache rules.

from urllib.parse import parse_qsl

from fastapi import Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.web.render import STATIC_VERSIONS
from app.web.stylesheets import BUNDLE_TEXT, BUNDLE_VERSIONS

FORM_BODY_LIMIT = 64 * 1024
FORM_POST_PATHS = {"/switch", "/admin/assign", "/admin/access", "/admin/state"}


class FormBodyLimit:
    """Read bounded form bodies before FastAPI passes them to a parser."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        root = scope.get("root_path", "")
        if root and path.startswith(root + "/"):
            path = path[len(root):]
        if path not in FORM_POST_PATHS:
            await self.app(scope, receive, send)
            return
        buffered = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(buffered) + len(chunk) > FORM_BODY_LIMIT:
                await Response("Request body too large", status_code=413, media_type="text/plain")(scope, receive, send)
                return
            buffered.extend(chunk)
            if not message.get("more_body", False):
                break

        body = bytes(buffered)
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


# Sent with every response. The pages load only their own scripts, styles, images and forms; the one inline style
# block and the style attributes need 'unsafe-inline' for styles, and nothing else is allowed to run or load.
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self'; font-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                                "base-uri 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
STATIC_FINGERPRINTED_CACHE = "public, max-age=31536000, immutable"
STATIC_OTHER_CACHE = "public, max-age=3600"


class SecurityHeaders:
    """Adds the security headers to every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


def etag_matches(header, etag):
    """True when an If-None-Match header names this ETag: a list of validators, weak ones and * all count."""
    tags = [tag.strip() for tag in header.split(",")]
    return "*" in tags or any(tag.removeprefix("W/") == etag for tag in tags)


def stylesheet_bundle_route(name):
    """The handler for one stylesheet bundle, held in memory. It is registered before the static mount so the mount
    never shadows it; the cache rule is the one the static files get."""
    body, version = BUNDLE_TEXT[name], BUNDLE_VERSIONS[name]
    etag = f'"{version}"'

    async def serve(request: Request):
        fingerprinted = ("v", version) in request.query_params.multi_items()
        headers = {"Cache-Control": STATIC_FINGERPRINTED_CACHE if fingerprinted else STATIC_OTHER_CACHE, "ETag": etag}
        if etag_matches(request.headers.get("if-none-match", ""), etag):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="text/css", headers=headers)

    return serve


class PortalStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        if scope["path"].endswith("/"):
            raise StarletteHTTPException(404)
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            # A file asked for under its own current fingerprint never changes; any other URL is checked hourly.
            asked = parse_qsl(scope.get("query_string", b"").decode("latin-1"))
            fingerprinted = ("v", STATIC_VERSIONS.get(path)) in asked
            response.headers["Cache-Control"] = STATIC_FINGERPRINTED_CACHE if fingerprinted else STATIC_OTHER_CACHE
        return response
