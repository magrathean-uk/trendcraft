# The web app's front door. This is the bare sign-in version: a health check and a page showing who you are.
# Run by gunicorn on Azure (app.main:app) and by the tests; the real pages will be added here later.
# Without it nothing answers web requests, and the sign-in experiment has nothing to show.
import html
import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from app import identity

log = logging.getLogger("portal")

NO_STORE = {"Cache-Control": "private, no-store"}


def create_app():
    """Build the app. Refuses to start if the local identity shim is on while running on Azure."""
    identity.refuse_to_start_if_shim_is_unsafe()
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None)
    web.add_api_route("/healthz", healthz, methods=["GET"])
    web.add_api_route("/healthz/", healthz, methods=["GET"])
    web.add_api_route("/", home, methods=["GET"], response_class=HTMLResponse)
    web.add_exception_handler(Exception, generic_server_error)
    if identity.shim_is_enabled():
        web.add_api_route("/local/switch/{label}", switch_local_user, methods=["GET"])
    if experiment_mode_is_on():
        web.add_api_route("/experiment/principal", show_raw_principal, methods=["GET"])
    return web


def experiment_mode_is_on():
    """PORTAL_EXPERIMENT=1 is set only on the sign-in experiment app, never on the real environments."""
    return os.environ.get("PORTAL_EXPERIMENT", "") == "1"


# ---------- routes ----------


def healthz():
    """Open to everyone, no sign-in. The full health check (database, sync age) comes later."""
    return JSONResponse({"status": "ok"})


def home(request: Request):
    """Shows the parsed identity. Refuses plainly when the identity cannot be read."""
    try:
        caller = identity.who_is_calling(request.headers, request.cookies)
    except identity.IdentityError as problem:
        log.warning("sign-in header refused: %s", problem.reason)
        return plain_page(refusal_html(problem), 401 if problem.missing else 403)
    return plain_page(identity_html(caller, request), 200)


def show_raw_principal(request: Request):
    """Experiment only: hands the signed-in person their own raw header, so a test fixture can be made."""
    header = request.headers.get(identity.PRINCIPAL_HEADER, "")
    return PlainTextResponse(header, headers=NO_STORE)


def switch_local_user(label: str):
    """Local only: choose which invented test user this browser plays."""
    if label not in identity.local_users():
        return plain_page("<h1>Not found</h1>", 404)
    reply = RedirectResponse("/", status_code=303, headers=NO_STORE)
    reply.set_cookie(identity.LOCAL_COOKIE, label, httponly=True, samesite="lax")
    return reply


def generic_server_error(request: Request, problem: Exception):
    """Any crash: a plain page with no detail. The real error goes to the server log only."""
    log.error("unhandled error on %s: %s", request.url.path, type(problem).__name__)
    return plain_page("<h1>Something went wrong</h1>", 500)


# ---------- pages ----------


def plain_page(body, status):
    """A minimal HTML page that browsers and proxies must not keep."""
    page = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Portal</title></head><body>"
    return HTMLResponse(page + body + "</body></html>", status_code=status, headers=NO_STORE)


def refusal_html(problem):
    """The same plain message whatever the reason; the reason code goes to the log, not the page."""
    return "<h1>Sign-in could not be read</h1><p>Please sign in again.</p>"


def identity_html(caller, request):
    """The who-am-I page: tenant label, masked object ID, first name, allowed or not."""
    allowed = "yes" if identity.tenant_is_allowed(caller.tenant_id) else "no"
    rows = [
        ("Tenant", identity.tenant_label(caller.tenant_id)),
        ("Object ID", identity.mask_object_id(caller.object_id)),
        ("First name", caller.first_name or "(none)"),
        ("Tenant allowed", allowed),
    ]
    body = "<h1>Parsed identity</h1><table>"
    for name, value in rows:
        body += "<tr><th>" + html.escape(name) + "</th><td>" + html.escape(value) + "</td></tr>"
    body += "</table>"
    if identity.shim_is_enabled():
        body += local_switch_html()
    if experiment_mode_is_on():
        body += claim_types_html(request)
    return body


def local_switch_html():
    """Links to play each local test user."""
    links = ""
    for label in identity.local_users():
        links += "<li><a href=\"/local/switch/" + html.escape(label) + "\">" + html.escape(label) + "</a></li>"
    return "<h2>Play a local user</h2><ul>" + links + "</ul>"


def claim_types_html(request):
    """Experiment only: the claim names the platform sent, never their values."""
    names = identity.claim_types_in_header(request.headers.get(identity.PRINCIPAL_HEADER))
    items = "".join("<li>" + html.escape(name) + "</li>" for name in names)
    return "<h2>Claim types sent by the platform</h2><ul>" + items + "</ul>"


app = create_app()
