# What it is for: the web app's front door: every route, the sign-in gate in front of each page, the error pages and the 30-minute sync timer.
# What uses it: gunicorn on Azure (app.main:app), `uvicorn app.main:app` on the Mac, and the route and request-flow tests.
# What would break without it: nothing would answer web requests, and nothing would decide which customer's data a person may see.
#
# How a customer page is served (see run_customer_request below):
#   1. Read who is calling from the platform's sign-in header (or the local shim when ENV=local).
#   2. A tenant not on the allow-list gets the refusal page (403) and an audit row.
#   3. One database transaction records the visit, reads the caller's membership and, if there is one,
#      sets the customer for that transaction; the page's queries run inside it.
#   4. No membership: the "signed in, not yet assigned" page and an audit row. Nothing else is reachable.
#   5. Audit rows are written only after the transaction has ended, so a rolled-back request keeps them.
import hashlib
import html
import json
import logging
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import data, db, identity, sync

log = logging.getLogger("portal")

NO_STORE = {"Cache-Control": "private, no-store"}
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES = Jinja2Templates(directory=str(APP_DIR / "templates"))

SYNC_INTERVAL_SECONDS = 30 * 60
HEALTHY_SYNC_AGE_SECONDS = 2 * 60 * 60
DELETION_DATE = "31 December 2026"
PLATFORM_SIGN_OUT = "/.auth/logout?post_logout_redirect_uri=/signed-out"


class TenantRefused(Exception):
    """The caller signed in from a tenant that is not on the allow-list."""


class NotYetAssigned(Exception):
    """The caller is from an allowed tenant but has no membership yet."""

    def __init__(self, caller, user):
        super().__init__("not yet assigned")
        self.caller = caller
        self.user = user


class NotFound(Exception):
    """Show the one not-found page. Used for missing records, other customers' records and staff routes."""


class CrossSiteRequest(Exception):
    """A staff form was posted from another site."""


# ---------------------------------------------------------------------------
# Building the app
# ---------------------------------------------------------------------------

def create_app():
    """Build the portal. Refuses to start if the local identity shim is on while running on Azure."""
    identity.refuse_to_start_if_shim_is_unsafe()
    if experiment_mode_is_on():
        return create_experiment_app()
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None, lifespan=run_sync_timer_while_app_runs)

    # Public: no sign-in, no database (except the health check).
    web.add_api_route("/healthz", healthz, methods=["GET"])
    web.add_api_route("/healthz/", healthz, methods=["GET"])
    web.add_api_route("/privacy", privacy_page, methods=["GET"])
    web.add_api_route("/how-it-works", how_it_works_page, methods=["GET"])
    web.add_api_route("/signed-out", signed_out_page, methods=["GET"])
    web.add_api_route("/favicon.ico", favicon, methods=["GET"])

    # Customer pages: signed in, one customer's data.
    web.add_api_route("/", overview_page, methods=["GET"])
    web.add_api_route("/orders", orders_page, methods=["GET"])
    web.add_api_route("/orders/{order_id}", order_page, methods=["GET"])
    web.add_api_route("/products", products_page, methods=["GET"])
    web.add_api_route("/people", people_page, methods=["GET"])
    web.add_api_route("/reports", reports_page, methods=["GET"])
    web.add_api_route("/contact", contact_page, methods=["GET"])
    web.add_api_route("/me", who_am_i_page, methods=["GET"])

    # Staff only. Everyone else gets the not-found page.
    web.add_api_route("/admin", admin_page, methods=["GET"])
    web.add_api_route("/admin/audit-rows", audit_rows, methods=["GET"])
    web.add_api_route("/admin/assign", assign_user, methods=["POST"])
    web.add_api_route("/admin/remove", remove_user, methods=["POST"])
    web.add_api_route("/admin/simulate-change", simulate_change, methods=["POST"])
    web.add_api_route("/admin/sync", sync_now, methods=["POST"])

    if identity.shim_is_enabled():
        web.add_api_route("/local/switch/{label}", switch_local_user, methods=["GET"])
    if STATIC_DIR.is_dir():
        web.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    web.add_exception_handler(identity.IdentityError, show_sign_in_problem)
    web.add_exception_handler(TenantRefused, show_refusal)
    web.add_exception_handler(NotYetAssigned, show_not_yet_assigned)
    web.add_exception_handler(NotFound, show_not_found)
    web.add_exception_handler(CrossSiteRequest, show_cross_site_refusal)
    web.add_exception_handler(StarletteHTTPException, show_not_found)
    web.add_exception_handler(RequestValidationError, show_not_found)
    web.add_exception_handler(Exception, generic_server_error)
    return web


def experiment_mode_is_on():
    """PORTAL_EXPERIMENT=1 is set only on Thursday's sign-in experiment app, never on the real environments."""
    return os.environ.get("PORTAL_EXPERIMENT", "") == "1"


def environment_name():
    return os.environ.get("ENV", "") or "unknown"


def app_version():
    """The short commit the app was built from, for the footer and /healthz."""
    return (os.environ.get("APP_VERSION", "") or "unknown")[:12]


# ---------------------------------------------------------------------------
# The sign-in gate and the request transaction
# ---------------------------------------------------------------------------

def route_of(request):
    """The route's pattern (for example /orders/{order_id}), for the audit log."""
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)


def signed_in_caller(request):
    """Who is calling, from the verified sign-in header or the local shim. A refused tenant stops here."""
    caller = identity.who_is_calling(request.headers, request.cookies)
    if not identity.tenant_is_allowed(caller.tenant_id):
        db.write_audit("refused tenant", "refusal page shown", route_of(request), caller.tenant_id, caller.object_id)
        raise TenantRefused()
    return caller


def run_customer_request(request, read_page):
    """Run read_page(conn) in the caller's one customer transaction and return (caller, user, page).
    The customer comes only from the caller's membership row, never from the browser."""
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        page = read_page(conn) if user.customer_id is not None else None
    if user.customer_id is None:
        db.write_audit("unassigned visit", "not-yet-assigned page shown", route_of(request),
                       caller.tenant_id, caller.object_id)
        raise NotYetAssigned(caller, user)
    return caller, user, page


def staff_caller(request):
    """The caller, if they are staff. Anyone else gets the not-found page, as if the route did not exist."""
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (_conn, user):
        pass
    if not user.is_staff:
        raise NotFound()
    return caller, user


def refuse_cross_site_request(request):
    """Staff forms must come from this site: the browser says same-origin, or the Origin matches our host."""
    if request.headers.get("sec-fetch-site", "") == "same-origin":
        return
    origin = request.headers.get("origin", "")
    if origin and urlsplit(origin).netloc == request.headers.get("host", ""):
        return
    raise CrossSiteRequest()


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render_page(request, template, status=200, **values):
    """Every HTML page goes through here: the template, the footer values, and no caching."""
    values.update(footer_values())
    return TEMPLATES.TemplateResponse(request, template, values, status_code=status, headers=NO_STORE)


def footer_values():
    """What every page footer shows. Nothing here depends on who is asking."""
    shim_users = list(identity.local_users()) if identity.shim_is_enabled() else []
    return {"environment": environment_name(), "version": app_version(),
            "sign_out_url": "/signed-out" if shim_users else PLATFORM_SIGN_OUT, "shim_users": shim_users}


def signed_in_values(caller, user, page):
    """What every signed-in page shows in its header."""
    return {"signed_in": True, "is_staff": user.is_staff, "customer": page["customer"],
            "first_name": caller.first_name}


def role_of(user):
    if user.is_staff and user.customer_id is not None:
        return "staff and customer member"
    return "staff" if user.is_staff else "customer member"


def contact_override():
    """PORTAL_CONTACT_OVERRIDE, written "name|job title|email|phone", replaces the account manager on screen."""
    text = os.environ.get("PORTAL_CONTACT_OVERRIDE", "").strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split("|")] + ["", "", ""]
    return {"full_name": parts[0], "job_title": parts[1], "email": parts[2], "phone": parts[3]}


def describe_age(seconds):
    """"12 minutes ago" and so on, for the "Updated" stamp."""
    if seconds is None:
        return "never"
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def pounds(pence):
    return f"£{(pence or 0) / 100:,.2f}"


def long_date(value):
    return value.strftime("%-d %B %Y") if value else ""


def stamp(value):
    return value.strftime("%-d %B %Y, %H:%M UTC") if value else "never"


def masked_object(value):
    return identity.mask_object_id(str(value)) if value else "-"


def masked_tenant(value):
    return identity.tenant_label(str(value)) if value else "-"


TEMPLATES.env.filters.update(pounds=pounds, long_date=long_date, stamp=stamp,
                             masked_object=masked_object, masked_tenant=masked_tenant)


# ---------------------------------------------------------------------------
# Public routes
# ---------------------------------------------------------------------------

def healthz():
    """200 only when the database answers within 3 seconds and the last sync is under 2 hours old."""
    try:
        age = db.read_sync_age_seconds()
    except Exception as problem:  # a missing setting or a pool that cannot open is just "degraded"
        log.warning("health check could not read the database: %s", type(problem).__name__)
        age = None
    if age is None or age >= HEALTHY_SYNC_AGE_SECONDS:
        return JSONResponse({"status": "degraded"}, status_code=503, headers=NO_STORE)
    return JSONResponse({"status": "ok", "sync_age_s": age, "version": app_version()}, headers=NO_STORE)


def privacy_page(request: Request):
    return render_page(request, "plain/privacy.html", deletion_date=DELETION_DATE)


def how_it_works_page(request: Request):
    return render_page(request, "plain/how_it_works.html")


def signed_out_page(request: Request):
    return render_page(request, "plain/signed_out.html")


def favicon():
    """Browsers ask for /favicon.ico whatever the page says; answer with the designed icon if there is one."""
    icon = STATIC_DIR / "favicon.svg"
    if icon.is_file():
        return FileResponse(icon, media_type="image/svg+xml")
    return Response(status_code=204)


def switch_local_user(label: str):
    """Local only: choose which invented test user this browser plays."""
    if label not in identity.local_users():
        raise NotFound()
    reply = RedirectResponse("/", status_code=303, headers=NO_STORE)
    reply.set_cookie(identity.LOCAL_COOKIE, label, httponly=True, samesite="lax")
    return reply


# ---------------------------------------------------------------------------
# Customer pages
# ---------------------------------------------------------------------------

def overview_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_overview_page)
    return render_page(
        request, "plain/overview.html", **signed_in_values(caller, user, page),
        contact=contact_override() or page["contact"], metrics=page["metrics"],
        synced_at=page["stamp"]["synced_at"], synced_age=describe_age(page["stamp"]["age_seconds"]),
        next_session=os.environ.get("PORTAL_NEXT_SESSION", "").strip())


def orders_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_orders_page)
    return render_page(request, "plain/orders.html", **signed_in_values(caller, user, page), orders=page["orders"])


def order_page(request: Request, order_id: str):
    """One order. A malformed ID, a missing ID and another customer's ID all give the same not-found page."""
    wanted = data.uuid_text_or_none(order_id)
    caller, user, page = run_customer_request(request, lambda conn: data.read_order_page(conn, wanted))
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    return render_page(request, "plain/order.html", **signed_in_values(caller, user, page), order=page["order"])


def products_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_products_page)
    return render_page(request, "plain/products.html", **signed_in_values(caller, user, page),
                       products=page["products"])


def people_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_people_page)
    return render_page(request, "plain/people.html", **signed_in_values(caller, user, page),
                       contacts=page["contacts"], learners=page["learners"])


def reports_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_reports_page)
    return render_page(request, "plain/reports.html", **signed_in_values(caller, user, page),
                       programmes=page["programmes"])


def contact_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_contact_page)
    return render_page(request, "plain/contact.html", **signed_in_values(caller, user, page),
                       contact=contact_override() or page["contact"])


def who_am_i_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_who_am_i_page)
    return render_page(request, "plain/me.html", **signed_in_values(caller, user, page),
                       tenant=identity.tenant_label(caller.tenant_id),
                       object_id=identity.mask_object_id(caller.object_id), role=role_of(user))


# ---------------------------------------------------------------------------
# Staff pages and actions
# ---------------------------------------------------------------------------

def admin_page(request: Request):
    caller, user = staff_caller(request)
    with db.staff_transaction(user) as conn:
        users = data.read_users_for_staff(conn)
        customers = data.read_customers_for_staff(conn)
        audit = db.read_audit_for_staff(conn)
        report = sync.read_sync_report_for_staff(conn)
    names = {row["customer_id"]: row["name"] for row in customers}
    return render_page(
        request, "plain/admin.html", signed_in=True, is_staff=True, customer=None, first_name=caller.first_name,
        pending=[row for row in users if row["customer_id"] is None],
        members=[row for row in users if row["customer_id"] is not None],
        customers=customers, audit=audit, customer_names=names, report=report)


def audit_rows(request: Request):
    """Staff only: the newest audit rows as JSON, for the admin page to poll. Answers 304 when nothing changed."""
    _caller, user = staff_caller(request)
    with db.staff_transaction(user) as conn:
        rows = [audit_row_for_screen(row) for row in db.read_audit_for_staff(conn)]
    body = json.dumps(rows, separators=(",", ":"))
    etag = '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"'
    headers = dict(NO_STORE, ETag=etag)
    if request.headers.get("if-none-match", "") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def audit_row_for_screen(row):
    """One audit row with its IDs masked, ready for the screen."""
    return {"at": stamp(row["at"]), "event": row["event"], "outcome": row["outcome"], "route": row["route"],
            "tenant": masked_tenant(row["tenant_id"]), "object": masked_object(row["object_id"]),
            "customer": masked_object(row["customer_id"]), "target": row["target_id"] or "",
            "classification": row["classification"] or ""}


def assign_user(request: Request, user_id: str = Form(""), customer_id: str = Form("")):
    """Staff: give a pending user access to one customer."""
    caller, staff = staff_caller(request)
    refuse_cross_site_request(request)
    user_id, customer_id = data.uuid_text_or_none(user_id), data.uuid_text_or_none(customer_id)
    with db.staff_transaction(staff) as conn:
        if not (user_id and customer_id and data.user_exists_for_staff(conn, user_id)
                and data.customer_exists_for_staff(conn, customer_id)):
            raise NotFound()
        db.assign_user_to_customer(conn, user_id, customer_id)
    db.write_audit("staff assign", "membership assigned", route_of(request),
                   caller.tenant_id, caller.object_id, customer_id, user_id)
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def remove_user(request: Request, user_id: str = Form("")):
    """Staff: take a user's membership away; they return to "not yet assigned"."""
    caller, staff = staff_caller(request)
    refuse_cross_site_request(request)
    user_id = data.uuid_text_or_none(user_id)
    if user_id is None:
        raise NotFound()
    with db.staff_transaction(staff) as conn:
        db.remove_membership(conn, user_id)
    db.write_audit("staff assign", "membership removed", route_of(request),
                   caller.tenant_id, caller.object_id, None, user_id)
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def simulate_change(request: Request):
    """Staff: the upstream systems move to snapshot 2. Nothing changes on screen until a sync."""
    _caller, staff = staff_caller(request)
    refuse_cross_site_request(request)
    sync.simulate_upstream_change(staff, route_of(request))
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def sync_now(request: Request):
    """Staff: apply the current upstream snapshot now."""
    _caller, staff = staff_caller(request)
    refuse_cross_site_request(request)
    sync.sync_now(staff, route_of(request))
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


# ---------------------------------------------------------------------------
# Error and refusal pages
# ---------------------------------------------------------------------------

def show_sign_in_problem(request: Request, problem: identity.IdentityError):
    """The header is missing or unreadable. The reason goes to the log, never to the page."""
    log.warning("sign-in header refused: %s", problem.reason)
    return render_page(request, "plain/sign_in_problem.html", status=401 if problem.missing else 403)


def show_refusal(request: Request, _problem):
    return render_page(request, "plain/refused.html", status=403)


def show_not_yet_assigned(request: Request, problem: NotYetAssigned):
    return render_page(request, "plain/not_assigned.html", is_staff=problem.user.is_staff,
                       tenant=identity.tenant_label(problem.caller.tenant_id),
                       object_id=identity.mask_object_id(problem.caller.object_id))


def show_not_found(request: Request, _problem):
    """The one not-found page. The same bytes whatever the reason, so nothing can be learnt from it."""
    return render_page(request, "plain/not_found.html", status=404)


def show_cross_site_refusal(request: Request, _problem):
    log.warning("cross-site form post refused on %s", request.url.path)
    return render_page(request, "plain/cross_site.html", status=403)


def generic_server_error(request: Request, problem: Exception):
    """Any crash: a plain page with no detail. The error type goes to the server log only."""
    log.error("unhandled error on %s: %s", request.url.path, type(problem).__name__)
    return HTMLResponse("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Something went wrong"
                        "</title></head><body><h1>Something went wrong</h1><p>Please try again in a moment.</p>"
                        "</body></html>", status_code=500, headers=NO_STORE)


# ---------------------------------------------------------------------------
# The 30-minute sync timer
# ---------------------------------------------------------------------------

@asynccontextmanager
async def run_sync_timer_while_app_runs(_web):
    """Starts one background thread with the app (not under the tests) and stops it on shutdown."""
    stop = threading.Event()
    timer = None
    if not running_under_tests():
        timer = threading.Thread(target=sync_every_half_hour, args=(stop,), name="sync-timer", daemon=True)
        timer.start()
    yield
    stop.set()
    if timer is not None:
        timer.join(timeout=10)  # let a sync in progress finish before its connections are closed
    db.close_pool()


def running_under_tests():
    return "pytest" in sys.modules


def sync_every_half_hour(stop):
    """Sync once at start, then every 30 minutes. The advisory lock in app/sync.py makes a second copy wait its turn."""
    while True:
        try:
            log.info("scheduled sync: %s", sync.summarise(sync.run_scheduled_sync()))
        except Exception as problem:
            log.error("scheduled sync failed: %s", type(problem).__name__)
        if stop.wait(SYNC_INTERVAL_SECONDS):
            return


# ---------------------------------------------------------------------------
# Thursday's sign-in experiment (PORTAL_EXPERIMENT=1 only). The experiment app on
# Azure has no database, so this is the bare sign-in app on its own: a health check,
# the parsed identity with the claim types the platform sent, and the caller's own raw
# header for making a test fixture. Remove after the experiment.
# ---------------------------------------------------------------------------

def create_experiment_app():
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None)
    web.add_api_route("/healthz", experiment_healthz, methods=["GET"])
    web.add_api_route("/healthz/", experiment_healthz, methods=["GET"])
    web.add_api_route("/", experiment_home, methods=["GET"])
    web.add_api_route("/experiment/principal", show_raw_principal, methods=["GET"])
    if identity.shim_is_enabled():
        web.add_api_route("/local/switch/{label}", experiment_switch_local_user, methods=["GET"])
    web.add_exception_handler(Exception, generic_server_error)
    return web


def experiment_healthz():
    return JSONResponse({"status": "ok"}, headers=NO_STORE)


def experiment_home(request: Request):
    """Shows the parsed identity and whether the tenant is allowed. Refuses plainly when it cannot be read."""
    try:
        caller = identity.who_is_calling(request.headers, request.cookies)
    except identity.IdentityError as problem:
        log.warning("sign-in header refused: %s", problem.reason)
        return experiment_page("<h1>Sign-in could not be read</h1><p>Please sign in again.</p>",
                               401 if problem.missing else 403)
    return experiment_page(experiment_identity_html(caller, request), 200)


def show_raw_principal(request: Request):
    """Hands the signed-in person their own raw header, so a test fixture can be made."""
    return PlainTextResponse(request.headers.get(identity.PRINCIPAL_HEADER, ""), headers=NO_STORE)


def experiment_switch_local_user(label: str):
    if label not in identity.local_users():
        return experiment_page("<h1>Not found</h1>", 404)
    reply = RedirectResponse("/", status_code=303, headers=NO_STORE)
    reply.set_cookie(identity.LOCAL_COOKIE, label, httponly=True, samesite="lax")
    return reply


def experiment_page(body, status):
    page = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Portal</title></head><body>"
    return HTMLResponse(page + body + "</body></html>", status_code=status, headers=NO_STORE)


def experiment_identity_html(caller, request):
    """Tenant label, masked object ID, first name, allowed or not, and the claim names (never values)."""
    rows = [
        ("Tenant", identity.tenant_label(caller.tenant_id)),
        ("Object ID", identity.mask_object_id(caller.object_id)),
        ("First name", caller.first_name or "(none)"),
        ("Tenant allowed", "yes" if identity.tenant_is_allowed(caller.tenant_id) else "no"),
    ]
    body = "<h1>Parsed identity</h1><table>"
    for name, value in rows:
        body += "<tr><th>" + html.escape(name) + "</th><td>" + html.escape(value) + "</td></tr>"
    body += "</table>"
    if identity.shim_is_enabled():
        links = "".join("<li><a href=\"/local/switch/" + html.escape(label) + "\">" + html.escape(label) + "</a></li>"
                        for label in identity.local_users())
        body += "<h2>Play a local user</h2><ul>" + links + "</ul>"
    names = identity.claim_types_in_header(request.headers.get(identity.PRINCIPAL_HEADER))
    body += "<h2>Claim types sent by the platform</h2><ul>"
    body += "".join("<li>" + html.escape(name) + "</li>" for name in names) + "</ul>"
    return body


app = create_app()
