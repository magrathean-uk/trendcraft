# What it is for: the web app's front door: every route, the sign-in gate in front of each page, the error pages and the 30-minute sync timer.
# What uses it: gunicorn on Azure (app.main:app), `uvicorn app.main:app` on the Mac, and the route and request-flow tests.
# What would break without it: nothing would answer web requests, and nothing would decide which customer's data a person may see.
#
# How a customer page is served (see run_customer_request below):
#   1. Read who is calling from the platform's sign-in header (or the local shim when ENV=local).
#   2. A tenant not on the allow-list gets the refusal page (403) and an audit row.
#   3. One database transaction records the visit, reads the caller's memberships and, if there are any,
#      sets one customer for that transaction (the choice stored on their own user row, or the earliest
#      membership); the page's queries run inside it.
#   4. No membership: the "signed in, not yet assigned" page and an audit row. Nothing else is reachable.
#   5. Audit rows are written only after the transaction has ended, so a rolled-back request keeps them.
import datetime
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
import hashlib
import json
import logging
import os
import re
import sys
import threading
import zoneinfo
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

import psycopg

from app import activity, data, db, identity, order_documents, owner_auth, photo, sync
from app.dates import MISSING, long_date, short_date, short_date_clock

log = logging.getLogger("portal")

NO_STORE = {"Cache-Control": "private, no-store"}
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES = Jinja2Templates(directory=str(APP_DIR / "templates"))
# The product's name wherever a person sees it: tab titles, the rail, the sign-in page, help e-mails and order PDFs.
PRODUCT_NAME = order_documents.SUPPLIER  # defined once, in the order PDF module, which cannot import this one
TEMPLATES.env.globals["product_name"] = PRODUCT_NAME
# Example exercises are written separately from course records; a course without one shows none.
_COURSE_SAMPLE_EXERCISES = {
    sample["product_id"]: sample
    for sample in json.loads((APP_DIR / "course-sample-exercises.json").read_text(encoding="utf-8"))["samples"]
}
# Content versions keep cached assets usable while making a changed file a new browser URL.
# Only names discovered in the static directory can be requested from the template helper.
STATIC_VERSIONS = {
    path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    for path in STATIC_DIR.iterdir()
    if path.is_file() and path.suffix in {".css", ".js"}
} if STATIC_DIR.is_dir() else {}


def static_url(name):
    return f"/static/{name}?v={STATIC_VERSIONS[name]}"


TEMPLATES.env.globals["static_url"] = static_url

SYNC_INTERVAL_SECONDS = 30 * 60
HEALTHY_SYNC_AGE_SECONDS = 2 * 60 * 60
DELETION_DAY = datetime.date(2026, 12, 31)  # everything stored is deleted by this date (shown on /privacy)
PLATFORM_SIGN_OUT = "/.auth/logout?post_logout_redirect_uri=/signed-out"
STAFF_ACCESS_REFUSED = "staff access refused"
SWITCH_REFUSED = "switch refused"
# The pages a switch may return to, as themselves; any other page returns to Overview.
SWITCH_RETURNS = ("/", "/orders", "/products", "/people", "/reports")
CROSS_SITE_FORM_REFUSED = "cross-site form refused"
FORM_BODY_LIMIT = 64 * 1024
FORM_POST_PATHS = {"/switch", "/admin/assign", "/admin/access"}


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


class LearningDataChanging(Exception):
    """A sync kept changing the applied data while a page was read."""


class CrossSiteRequest(Exception):
    """A staff form was posted from another site."""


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
ROBOTS_TXT = "User-agent: *\nDisallow: /\n"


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


# ---------------------------------------------------------------------------
# Building the app
# ---------------------------------------------------------------------------

def create_app():
    """Build the portal after checking the local identity setting and host."""
    identity.refuse_to_start_if_shim_is_unsafe()
    photo.refuse_to_start_if_local_photos_are_unsafe()
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=run_sync_timer_while_app_runs)
    web.add_middleware(FormBodyLimit)
    # Added after the form limit, so it wraps it and sees every response, including the 413 above.
    web.add_middleware(SecurityHeaders)

    # Public: no sign-in, no database (except the health check).
    web.add_api_route("/healthz", healthz, methods=["GET"])
    web.add_api_route("/healthz/", healthz, methods=["GET"])
    web.add_api_route("/privacy", privacy_page, methods=["GET"])
    web.add_api_route("/faq", how_it_works_page, methods=["GET"])
    web.add_api_route("/how-it-works", how_it_works_page, methods=["GET"])
    web.add_api_route("/signed-out", signed_out_page, methods=["GET"])
    web.add_api_route("/owner/sign-in", owner_sign_in_page, methods=["GET"])
    web.add_api_route("/owner/sign-in", owner_sign_in, methods=["POST"])
    web.add_api_route("/favicon.ico", favicon, methods=["GET"])
    web.add_api_route("/robots.txt", robots_txt, methods=["GET"])

    # Customer pages: signed in, one customer's data.
    web.add_api_route("/", overview_page, methods=["GET"])
    web.add_api_route("/orders", orders_page, methods=["GET"])
    web.add_api_route("/orders/{order_id}", order_page, methods=["GET"])
    web.add_api_route("/orders/{order_id}/document.pdf", order_document, methods=["GET"])
    web.add_api_route("/products", products_page, methods=["GET"])
    web.add_api_route("/products/{product_id}", product_page, methods=["GET"])
    web.add_api_route("/people", people_page, methods=["GET"])
    web.add_api_route("/people/{person_id}", person_page, methods=["GET"])
    web.add_api_route("/people/{person_id}/photo", person_photo, methods=["GET"])
    web.add_api_route("/reports", reports_page, methods=["GET"])
    web.add_api_route("/programmes/{programme_id}", programme_page, methods=["GET"])
    web.add_api_route("/contact", contact_page, methods=["GET"])
    web.add_api_route("/me", who_am_i_page, methods=["GET"])
    web.add_api_route("/me/photo", my_photo, methods=["GET"])
    # Signed in with two or more customers: choose which one the next pages show.
    web.add_api_route("/switch", switch_customer, methods=["POST"])

    # Staff only. Everyone else gets the not-found page.
    web.add_api_route("/admin", admin_page, methods=["GET"])
    web.add_api_route("/admin/audit-rows", audit_rows, methods=["GET"])
    web.add_api_route("/admin/assign", assign_user, methods=["POST"])
    web.add_api_route("/admin/access", set_access, methods=["POST"])
    web.add_api_route("/admin/simulate-change", simulate_change, methods=["POST"])
    web.add_api_route("/admin/sync", sync_now, methods=["POST"])

    if identity.shim_is_enabled():
        web.add_api_route("/local/switch/{label}", switch_local_user, methods=["GET"])
    if STATIC_DIR.is_dir():
        web.mount("/static", PortalStaticFiles(directory=str(STATIC_DIR)), name="static")

    web.add_exception_handler(identity.IdentityError, show_sign_in_problem)
    web.add_exception_handler(TenantRefused, show_refusal)
    web.add_exception_handler(NotYetAssigned, show_not_yet_assigned)
    web.add_exception_handler(NotFound, show_not_found)
    web.add_exception_handler(CrossSiteRequest, show_cross_site_refusal)
    web.add_exception_handler(LearningDataChanging, show_learning_data_changing)
    web.add_exception_handler(psycopg.OperationalError, show_database_unavailable)
    web.add_exception_handler(StarletteHTTPException, show_not_found)
    web.add_exception_handler(RequestValidationError, show_not_found)
    web.add_exception_handler(Exception, generic_server_error)
    return web


# infra/build-zip.sh writes the full commit SHA of the files it packs here, inside the zip only (git ignores it).
# It is read once, at start: the version /healthz reports then comes from the code that is actually running,
# so no app setting can make old code look new.
BUILD_COMMIT_FILE = APP_DIR.parent / "build-commit.txt"


def read_build_commit(path):
    """The commit SHA in the build file; None when there is no file (local runs, tests); "unknown" when it holds no SHA."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return "unknown"
    # A damaged file must not fall back to APP_VERSION, which could then hide old code.
    return text if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", text) else "unknown"


BUILD_COMMIT = read_build_commit(BUILD_COMMIT_FILE)


def app_version():
    """The short commit the running code was built from, for /healthz: the build file's, else APP_VERSION (local runs)."""
    if BUILD_COMMIT is not None:
        return BUILD_COMMIT[:7]
    return (os.environ.get("APP_VERSION", "") or "unknown")[:7]


# ---------------------------------------------------------------------------
# The sign-in gate and the request transaction
# ---------------------------------------------------------------------------

def route_of(request):
    """The route's pattern (for example /orders/{order_id}), for the audit log."""
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)


def signed_in_caller(request):
    """Who is calling, from the verified sign-in header or the local shim. A refused tenant stops here."""
    caller = None if identity.shim_is_enabled() else owner_auth.session_identity(request.cookies)
    request.state.owner_session = caller is not None
    if caller is None:
        caller = identity.who_is_calling(request.headers, request.cookies)
    if not identity.tenant_is_allowed(caller.tenant_id):
        db.write_audit("refused tenant", "refusal page shown", route_of(request), caller.tenant_id, caller.object_id)
        raise TenantRefused()
    return caller


def run_customer_request(request, read_page):
    """Run read_page(conn) in the caller's one customer transaction and return (caller, user, page).
    The customer comes only from the caller's memberships and the choice stored with them, never from the browser."""
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        page = read_page(conn) if user.customer_id is not None else None
    if user.customer_id is None:
        db.write_audit("unassigned visit", "not-yet-assigned page shown", route_of(request),
                       caller.tenant_id, caller.object_id)
        raise NotYetAssigned(caller, user)
    return caller, user, page


def read_consistent_learning(conn, read_page):
    """Keep the applied sync generation and all page reads together without locking the sync."""
    for _ in range(3):
        before = data.read_sync_stamp(conn)
        page = read_page(conn)
        after = data.read_sync_stamp(conn)
        if (before["applied_snapshot"], before["synced_at"]) == (after["applied_snapshot"], after["synced_at"]):
            return page, after
    raise LearningDataChanging()


def staff_caller(request):
    """The caller, if they are staff. Anyone else gets the not-found page, as if the route did not exist."""
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (_conn, user):
        pass
    if not user.is_staff:
        audit_staff_refusal(request, caller, user, STAFF_ACCESS_REFUSED)
        raise NotFound()
    return caller, user


def audit_staff_refusal(request, caller, user, outcome):
    # The audit table already uses this event for staff actions. The outcome says what was refused.
    db.write_audit("staff assign", outcome, route_of(request), caller.tenant_id, caller.object_id, user.customer_id)


def staff_form_caller(request):
    caller, staff = staff_caller(request)
    if not is_same_origin(request):
        audit_staff_refusal(request, caller, staff, CROSS_SITE_FORM_REFUSED)
        raise CrossSiteRequest()
    return caller, staff


def is_same_origin(request):
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site not in (None, "same-origin"):
        return False
    origin = request.headers.get("origin")
    if origin is None:
        return fetch_site == "same-origin"
    if not origin or any(ch.isspace() for ch in origin) or data.has_control_characters(origin):
        return False
    try:
        supplied = urlsplit(origin)
        expected = urlsplit(str(request.base_url))
        if supplied.path or supplied.query or supplied.fragment or supplied.username is not None:
            return False
        return origin_key(supplied) == origin_key(expected) and supplied.hostname is not None
    except ValueError:
        return False


def origin_key(url):
    port = url.port
    if port is None:
        port = {"http": 80, "https": 443}.get(url.scheme)
    return url.scheme, url.hostname, port


def reject_control_ids(*values):
    if any(data.has_control_characters(value) for value in values):
        raise NotFound()


# ---------------------------------------------------------------------------
# Rendering. Every page goes through render_page with a template name and plain
# display values. Everything a template shows is formatted here first (dates, from app/dates.py, as
# "15 Nov 2026", pounds, numbers, labels in sentence case), so templates only lay it out.
# Identifiers are passed whole; templates show them whole and let them wrap.
# ---------------------------------------------------------------------------

UK_TIME = zoneinfo.ZoneInfo("Europe/London")
AUDIT_ROWS_SHOWN = 12


THEMES = ("light", "dark")


def render_page(request, template, status=200, **values):
    """Every HTML page goes through here: the template, the shell values, and no caching."""
    owner_session = getattr(request.state, "owner_session", False)
    values["sign_out_url"] = "/signed-out" if identity.shim_is_enabled() or owner_session else PLATFORM_SIGN_OUT
    # Light unless the person chose dark in the rail or on My account; read here so the first paint is right.
    theme = request.cookies.get("theme", "light")
    values["theme"] = theme if theme in THEMES else "light"
    # The account slot asks for /me/photo only when this session can have one (a Graph token, or the local stand-in).
    if isinstance(values.get("user"), dict):
        values["user"]["profile_photo_enabled"] = not owner_session and photo.session_can_have_photo(request.headers, request.cookies)
    return TEMPLATES.TemplateResponse(request, template, values, status_code=status, headers=NO_STORE)


def signed_in_values(caller, user, customer, active_nav, page_title):
    """The shell values for a signed-in person: which tab is lit, the page title and the account panel."""
    return {"page_title": page_title, "active_nav": active_nav, "user": account_values(caller, user, customer)}


def account_values(caller, user, customer):
    """The account menu ("who am I"): first name, tenant ID and object ID in full, customer and role, and the
    person's organisations for the switcher when they hold two or more."""
    first_name = caller.first_name or ""
    display_name = caller.display_name or first_name
    return {"first_name": first_name, "display_name": display_name, "initial": display_name[:1].upper(),
            "customer_name": customer["name"] if customer else "Not assigned",
            "tenant_id": str(caller.tenant_id), "object_id": str(caller.object_id),
            "role_label": role_of(user).capitalize(), "is_staff": user.is_staff,
            "is_assigned": user.customer_id is not None,
            # The customer this page was drawn for, on <body data-customer>: app.js applies a background update, and
            # shows a page restored from the back/forward cache, only while a fresh request names the same one.
            "customer_id": str(user.customer_id) if user.customer_id else "",
            "organisations": organisation_choices(caller, user)}


def organisation_choices(caller, user):
    """The switcher's list, by name: id, name and whether it is the current one. Empty for one customer or none,
    so nothing is drawn. Names are read one customer per transaction (db.read_organisation_names)."""
    if len(user.customer_ids) < 2 or user.customer_id is None:
        return []
    names = db.read_organisation_names(caller.tenant_id, caller.object_id, user.customer_ids)
    choices = [{"id": str(customer_id), "name": name, "current": customer_id == user.customer_id}
               for customer_id, name in sorted(names, key=lambda pair: (pair[1].casefold(), str(pair[0])))]
    # Staff can remove the current customer between the page's read and this one; with no current entry there is
    # nothing to mark, so no switcher is drawn and the next page starts from the memberships as they are then.
    if len(choices) < 2 or not any(choice["current"] for choice in choices):
        return []
    return choices


def role_of(user):
    """The line under the person's name. A contractor reads "contractor" where a member reads "customer member";
    the mark is a label only, so the rest of the line (staff, awaiting access) is the same for both."""
    if user.is_contractor:
        if user.is_staff:
            return "staff and contractor"
        return "contractor" if user.customer_id is not None else "contractor, awaiting access"
    if user.is_staff and user.customer_id is not None:
        return "staff and customer member"
    if user.is_staff:
        return "staff"
    return "customer member" if user.customer_id is not None else "awaiting access"


def contact_override():
    """PORTAL_CONTACT_OVERRIDE, written "name|job title|email|phone", replaces the account manager on screen."""
    text = os.environ.get("PORTAL_CONTACT_OVERRIDE", "").strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split("|")] + ["", "", ""]
    return {"full_name": parts[0], "job_title": parts[1], "email": parts[2], "phone": parts[3]}


# ---------- formatting values for screens ----------

def describe_age(seconds):
    """"12 minutes ago" and so on, for the "last synced" lines. app.js uses the same wording as it ages."""
    if seconds is None:
        return "never"
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def pounds_text(pence):
    """Pounds without the sign, which templates draw smaller: 2,426 or 2,426.50."""
    whole, part = divmod(int(pence or 0), 100)
    return f"{whole:,}" if part == 0 else f"{whole:,}.{part:02d}"


def number_text(value):
    return MISSING if value is None else f"{int(value):,}"


def uk_time(value):
    return value.astimezone(UK_TIME)


def short_date_time(value):
    """"15 Nov 2026 14:05" in UK time: when a person was first or last seen.
    The date comes from app/dates.py, so it matches every other page."""
    return short_date_clock(uk_time(value)) if value else MISSING


def time_or_date_text(value):
    """"14:05" for today (UK time), otherwise "24 Nov 2026 14:05"."""
    local = uk_time(value)
    if local.date() == datetime.datetime.now(UK_TIME).date():
        return local.strftime("%H:%M")
    return short_date_clock(local)


def updated_values(synced_at, age_seconds):
    """When the portal last synced, "14:05" and "12 minutes ago", or None before the first sync."""
    if synced_at is None:
        return None
    return {"iso": synced_at.isoformat(timespec="seconds"), "time_text": time_or_date_text(synced_at),
            "age_text": describe_age(age_seconds)}


SYNC_OVERDUE_SECONDS = 2 * 3600  # syncs run every half hour; four missed in a row means the records may be stale


def overdue_values(stamp):
    """When the last sync is overdue, its time and age for the plain line at the top of the worksheet; otherwise None.
    Before the first sync the pages are simply empty, so that is not reported as overdue."""
    if not stamp or stamp["synced_at"] is None or (stamp["age_seconds"] or 0) <= SYNC_OVERDUE_SECONDS:
        return None
    return updated_values(stamp["synced_at"], stamp["age_seconds"])


def plural(count, one, many):
    return f"{count:,} {one if count == 1 else many}"


# ---------- page by page ----------

def contact_values(contact):
    """The point of contact as the Overview card and the contact page show it, or None."""
    if not contact or not contact["full_name"]:
        return None
    phone = contact["phone"] or ""
    return {"name": contact["full_name"], "initial": contact["full_name"][:1].upper(), "role": contact["job_title"],
            "email": contact["email"], "phone": phone, "phone_href": "tel:" + "".join(c for c in phone if c.isdigit()),
            "href": "/contact"}


ORDER_LOOK = {
    # status: label, tone (the colour of its badge)
    "confirmed": ("Confirmed", "accent"),
    "delivered": ("Delivered", "accent"),
    "invoiced": ("Invoiced", "warning"),
    "paid": ("Paid", "success"),
    "cancelled": ("Cancelled", "neutral"),
}


def order_look(status):
    label, tone = ORDER_LOOK.get(status, (status.capitalize(), "neutral"))
    return {"status": label, "tone": tone}


def order_row(order):
    return {"href": f"/orders/{order['order_id']}",
            "target": f"order-{order['order_id']}",
            "title": order["reference"],
            "purchase_order": order.get("purchase_order"),
            "date_text": short_date(order["ordered_on"]),
            "amount": pounds_text(order["total_pence"]),
            "product_names": order.get("product_names", []),
            "purchase_lines": [
                {**line,
                 "quantity_label": plural(line["quantity"], "unit", "units"),
                 "unit_price": pounds_text(line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None,
                 "line_amount": pounds_text(line["quantity"] * line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None}
                for line in order.get("purchase_lines", [])
            ],
            "show_recorded_prices": order["status"] == "paid",
            **order_look(order["status"]),
            }


def orders_values(orders, tokens=None):
    open_rows = [order_row(o) for o in orders if o["status"] in data.OPEN_ORDER_STATUSES]
    closed_rows = [order_row(o) for o in orders if o["status"] not in data.OPEN_ORDER_STATUSES]
    has_recorded_prices = any(
        order["show_recorded_prices"] and any(line["unit_price"] is not None for line in order["purchase_lines"])
        for order in closed_rows
    )
    has_course_formats = any(
        line.get("format")
        for order in open_rows + closed_rows
        for line in order["purchase_lines"]
    )
    paid_courses = {}
    for order in orders:
        if order["status"] != "paid":
            continue
        for line in order.get("purchase_lines", []):
            product_id = line.get("product_id")
            amount = (line.get("quantity") or 0) * (line.get("unit_price_pence") or 0)
            if product_id is None or amount <= 0:
                continue
            course = paid_courses.setdefault(str(product_id), {
                "id": str(product_id), "name": line.get("name") or "Unnamed course", "amount": 0, "sources": {},
            })
            course["amount"] += amount
            order_id = str(order["order_id"])
            source = course["sources"].setdefault(order_id, {
                "id": order_id, "reference": order["reference"], "purchase_order": order.get("purchase_order"),
                "date": short_date(order["ordered_on"]), "amount": 0, "line_ids": [],
            })
            source["amount"] += amount
            source["line_ids"].append(data.uuid_text_or_none(str(line.get("line_id") or "")))
    ranked_courses = sorted(paid_courses.values(), key=lambda course: (-course["amount"], course["name"]))
    if len(ranked_courses) > 4:
        other_sources = {}
        for course in ranked_courses[3:]:
            for source in course["sources"].values():
                other = other_sources.setdefault(source["id"], {**source, "amount": 0})
                other["amount"] += source["amount"]
        order_positions = {str(order["order_id"]): index for index, order in enumerate(orders)}
        other_sources = dict(sorted(other_sources.items(), key=lambda item: order_positions[item[0]]))
        ranked_courses = ranked_courses[:3] + [{
            "id": "other",
            "name": "Other courses",
            "amount": sum(course["amount"] for course in ranked_courses[3:]),
            "sources": other_sources,
        }]
    paid_total = sum(course["amount"] for course in ranked_courses)
    recorded_paid_total = sum(order["total_pence"] for order in orders if order["status"] == "paid")
    tokens = tokens or {}
    paid_spend = [
        {"name": course["name"], "amount": pounds_text(course["amount"]),
         "token": tokens.get(course["id"], "course-other"),
         "share": round(100 * course["amount"] / paid_total, 2),
         "sources": [
             {"href": (learning_href(f"/orders/{source['id']}", {"paid_course": course["id"]}) + f"#line-{source['line_ids'][0]}"
                       if course["id"] != "other" and len(source["line_ids"]) == 1 and source["line_ids"][0]
                       else learning_href(f"/orders/{source['id']}", {"paid_course": course["id"]})),
              "target": f"paid-spend-{course['id']}-{source['id']}",
              "label": (source["purchase_order"] or "").strip() or source["reference"],
              "reference": source["reference"], "date": source["date"],
              "amount": pounds_text(source["amount"])}
             for source in course["sources"].values()
         ]}
        for course in ranked_courses
    ] if paid_total and paid_total == recorded_paid_total else []
    return {"sections": [{"title": "Open", "orders": open_rows},
                         {"title": "Closed", "orders": closed_rows, "has_recorded_prices": has_recorded_prices}],
            "has_course_formats": has_course_formats, "paid_spend": paid_spend,
            "paid_spend_total": pounds_text(paid_total) if paid_spend else None}


def order_detail_values(order, from_overview, programmes=()):
    """The order page's values; programmes (run on its courses) link through their course's line on this order."""
    look = order_look(order["status"])
    parent = {"order": order["order_id"], "from": "overview" if from_overview else None}
    line_of = {line["product_id"]: str(line["line_id"]) for line in reversed(order["lines"])}  # a course's first line
    origin = {"order": str(order["order_id"]), "section": "overview" if from_overview else "orders"}
    lines = [{"title": line["product_name"], "target": f"line-{line['line_id']}",
              "href": learning_href(f"/products/{line['product_id']}", {**parent, "line": line["line_id"]}),
              "reference": line["product_reference"],
              "quantity": number_text(line["quantity"]),
              "unit_price": pounds_text(line["unit_price_pence"]),
              "amount": pounds_text(line["line_pence"])} for line in order["lines"]]
    return {"title": order["reference"], "target": f"order-{order['order_id']}", **look, "purchase_order": order["purchase_order"],
            "document_href": f"/orders/{order['order_id']}/document.pdf",
            "document_label": "Receipt PDF" if order["status"] == "paid" else "Order PDF",
            "quantity": number_text(sum(line["quantity"] for line in order["lines"])),
            "courses": plural(len(line_of), "course", "courses"),
            "course_scope": "this course" if len(line_of) == 1 else "these courses",
            "amount": pounds_text(order["total_pence"]), "date_text": short_date(order["ordered_on"]),
            "lines": lines, "programmes": [
                course_programme_row(g, {**origin, "line": line_of[g["product_id"]]}, f"order-programme-{g['programme_id']}")
                for g in programmes if g["product_id"] in line_of]}


def order_figures(order):
    """Order total, Ordered, Status and Booked units (across how many courses): each stated here and nowhere below."""
    return [
        {"label": "Order total", "sign": "£", "value": order["amount"]},
        {"label": "Ordered", "value": order["date_text"]},
        {"label": "Status", "value": order["status"]},
        {"label": "Booked units", "value": order["quantity"], "note": "Across " + order["courses"]},
    ]


def read_course_order_context(conn, request, product_id, source_key):
    order_id = data.uuid_text_or_none(request.query_params.get("order"))
    if not product_id or not order_id:
        return None
    line_id = data.uuid_text_or_none(request.query_params.get("line"))
    order = data.read_course_order_line(conn, product_id, order_id, line_id)
    if order is None:
        return None
    overview = request.query_params.get(source_key) == "overview"
    receipt = learning_href(f"/orders/{order_id}", {"from": "overview" if overview else None})
    return {
        "href": f"{receipt}#line-{order['line_id']}", "reference": order["reference"],
        "section": "overview" if overview else "orders", "order": order_id,
        "line": line_id if line_id == str(order["line_id"]) else None,
        "quantity": number_text(order["quantity"]), "unit_price": pounds_text(order["unit_price_pence"]),
        "amount": pounds_text(order["line_pence"]),
    }


def course_order_params(context, source_key):
    if context is None:
        return {}
    return {"order": context["order"], source_key: "overview" if context["section"] == "overview" else None,
            "line": context["line"]}


def product_row(product):
    return {"href": f"/products/{product['product_id']}", "target": f"product-{product['product_id']}",
            "title": product["name"],
            "format": product["format"] or "Format not specified",
            "sample": _COURSE_SAMPLE_EXERCISES.get(str(product["product_id"])),
            "reference": product["reference"], "amount": pounds_text(product["price_pence"])}


def product_detail_values(product, origin):
    return {**product_row(product), "orders": [
        {"href": origin["href"] if origin and origin["order"] == str(order["order_id"]) else f"/orders/{order['order_id']}",
         "title": order["reference"],
         "order_id": str(order["order_id"]),
         "document_href": f"/orders/{order['order_id']}/document.pdf",
         "document_label": "Receipt PDF" if order["status"] == "paid" else "Order PDF",
         "date_text": short_date(order["ordered_on"]),
         "quantity": plural(order["quantity"], "unit", "units"), **order_look(order["status"])}
        for order in product["orders"]
    ], "programmes": [course_programme_row(g, origin, f"course-programme-{g['programme_id']}")
                      for g in product["programmes"]]}


def course_programme_row(g, origin, target):
    """A row of the Programmes register on a course or an order: the programme, its state and its learners."""
    return {**programme_summary(g, datetime.datetime.now(UK_TIME).date(), "products", origin), "target": target,
            "enrolled": number_text(g["enrolled"]), "completed": number_text(g["completed"]), "has_enrolments": bool(g["enrolled"]),
            "in_progress": g["in_progress"], "withdrawn": g["withdrawn"]}


def product_figures(product):
    """The course page's four figures: its list price, the units booked on orders not cancelled, and how many
    orders and programmes use it."""
    units = sum(order["quantity"] or 0 for order in product["orders"] if order["status"] != "cancelled")
    return [
        figure("List price", pounds_text(product["price_pence"]), sign="£", note="Per learner"),
        figure("Booked units", number_text(units), note="Across orders not cancelled"),
        figure("Orders", number_text(len(product["orders"])), note="Orders that include this course"),
        figure("Programmes", number_text(len(product["programmes"])), note="Programmes run on this course"),
    ]


def learning_href(path, context):
    query = urlencode({key: value for key, value in context.items() if value})
    return f"{path}?{query}" if query else path


PEOPLE_VIEWS = {"all": "All people", "contacts": "Contacts", "learners": "Learners"}
PEOPLE_ROLE_GROUPS_FROM = 20  # All people splits its learners by role when there are more than this many


def people_context(request):
    query = request.query_params.get("q", "").strip()
    view = request.query_params.get("view")
    role = request.query_params.get("role", "").strip()
    return {"q": "" if data.has_control_characters(query) else query,
            "view": view if view in ("contacts", "learners") else "",
            "role": role if view == "learners" and not data.has_control_characters(role) else ""}


def people_crumbs(context):
    if not context["view"]:
        return [(learning_href("/people", context), "People")]
    return [(learning_href("/people", {"q": context["q"]}), "People"),
            (learning_href("/people", context), PEOPLE_VIEWS[context["view"]])]


def learner_programme(person, programme_id):
    wanted = data.uuid_text_or_none(programme_id)
    if not wanted or not person:
        return None
    return next((row for row in person.get("enrolments", ()) if str(row["programme_id"]) == wanted), None)


def programme_source(value):
    return value if value in ("overview", "products") else "reports"


def person_href(person_id, context):
    return learning_href(f"/people/{person_id}", context)


def person_target(person_id):
    """The id of a person's row in the People register, so Back from the person returns to it."""
    return f"person-{person_id}"


def person_rows(people, context, history=None):
    """The register rows that match the search and role. history (learners only) maps a person to how many
    programmes they are or were on and their most recent enrolment; contacts have none and show a dash."""
    search_terms = context["q"].casefold().split()
    rows = []
    for person in people:
        searchable = f"{person['full_name']} {person['job_title'] or ''}".casefold()
        same_role = not context["role"] or (person["job_title"] or "").strip().casefold() == context["role"].casefold()
        if same_role and all(term in searchable for term in search_terms):
            record = history.get(person["person_id"]) if history is not None else None
            rows.append({"href": person_href(person["person_id"], context), "name": person["full_name"],
                         "portrait": f"/people/{person['person_id']}/photo" if person["has_photo"] else None,
                         "job_title": person["job_title"], "target": person_target(person["person_id"]),
                         "learner": history is not None, **(record or {"programmes": 0, "latest": None})})
    return rows


def learner_history(programmes, rosters):
    """Per learner: how many programmes they are or were enrolled on, and their most recent enrolment (the
    programme that starts last, as the person page lists it first) as a status word, or its completion date. Built
    from the programmes' own rosters, read once for the page, never one read per person."""
    starts = {row["programme_id"]: (row["starts_on"], row["reference"]) for row in programmes}
    enrolments = {}
    for programme in rosters:
        for row in programme["roster"]:
            enrolments.setdefault(row["person_id"], []).append((starts.get(programme["programme_id"]), row))
    history = {}
    for person_id, rows in enrolments.items():
        rows.sort(key=lambda item: item[0][1] if item[0] else "")
        rows.sort(key=lambda item: item[0][0] if item[0] else datetime.date.min, reverse=True)
        latest = rows[0][1]
        history[person_id] = {
            "programmes": len(rows),
            "latest": {"status": COMPLETION_LABELS.get(latest["status"], latest["status"]),
                       "tone": ENROLMENT_TONES.get(latest["status"], "neutral"),
                       "date": short_date(latest["completed_on"]) if latest["status"] == "completed" and latest["completed_on"] else None}}
    return history


def role_sections(rows):
    """Learners split by role, roles in alphabetical order, for a long register (an empty role is left out)."""
    groups = {}
    for row in rows:
        groups.setdefault(recorded_role(row["job_title"]), []).append(row)
    return [{"title": name, "key": f"role-{role_key(name)}", "people": groups[name], "role_group": True}
            for name in sorted(groups, key=lambda name: (name == "No role recorded", name.casefold()))]


def recorded_role(job_title):
    return (job_title or "").strip() or "No role recorded"


def role_key(name):
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def learner_review(roster, person_id, programme_id, source, origin, role_view=False, course_entry=None):
    """The current learner's neighbours in the programme's in-progress roster."""
    learners = [row for row in roster if row["status"] == "in progress"]
    role = None
    if role_view:
        selected = next((row for row in learners if str(row["person_id"]) == str(person_id)), None)
        if selected is None:
            return None
        role = recorded_role(selected["job_title"])
        learners = [row for row in learners if recorded_role(row["job_title"]) == role]
    index = next((i for i, row in enumerate(learners) if str(row["person_id"]) == str(person_id)), None)
    if index is None:
        return None
    context = {"programme": programme_id, **programme_params(source, origin, course_entry),
               "roster_view": "roles" if role_view else None}

    def entry(row):
        return {"name": row["full_name"], "href": person_href(row["person_id"], context)}

    return {
        "position": index + 1,
        "total": len(learners),
        "role": role,
        "previous": entry(learners[index - 1]) if index else None,
        "next": entry(learners[index + 1]) if index + 1 < len(learners) else None,
    }


def email_action(email):
    local, _, domain = email.partition("@")
    if local and domain and "@" not in domain and not data.has_control_characters(email) and not any(
            char.isspace() for char in email):
        return "mailto:" + quote(email, safe="@.+")
    return ""


def person_detail_values(person, origin_programme_id, origin_href):
    email = (person["email"] or "").strip()
    enrolments = []
    for row in person.get("enrolments", []):
        programme_id = row["programme_id"]
        selected = programme_id == origin_programme_id
        href = origin_href if selected else programme_href(programme_id)
        enrolments.append({"name": row["name"], "href": href, "selected": selected,
                           "checkpoint": programme_checkpoint(row) if selected else None,
                           "programme_attendance": row.get("programme_attendance_pct"),
                           "dates_text": date_range(row["starts_on"], row["ends_on"]), **enrolment_values(row)})
    return {"name": person["full_name"], "role": person["job_title"], "reference": person["reference"],
            "kind": person["kind"].capitalize(), "email": email, "email_href": email_action(email),
            "from_roster": origin_programme_id is not None,
            "enrolments": sorted(enrolments, key=lambda enrolment: not enrolment["selected"])}


ENROLMENT_TONES = {"in progress": "accent", "completed": "success", "withdrawn": "neutral"}


def person_figures(person):
    """A learner's Enrolments, Completed (n of n), Average attendance and Average score, from the enrolments the page
    lists. An organisation contact is not in training, so their page has none: its head stands alone."""
    enrolments = person["enrolments"]
    if person["kind"] != "Learner":
        return []
    total = len(enrolments)
    completed = sum(1 for enrolment in enrolments if enrolment["status"] == "Completed")
    in_progress = sum(1 for enrolment in enrolments if enrolment["status"] == "In progress")
    attendance = rounded_average(enrolment["attendance"] for enrolment in enrolments)
    scores = [enrolment["score"] for enrolment in enrolments if enrolment["score"] is not None]
    score = rounded_average(scores)
    return [
        figure("Enrolments", number_text(total), "programme" if total == 1 else "programmes",
               note=f"{in_progress:,} in progress" if total else "Not enrolled yet"),
        figure("Completed", number_text(completed), f"of {total:,}",
               meter={"share": share(completed, total), "series": "success",
                      "label": f"{completed:,} of {total:,} programmes completed"}),
        figure("Average attendance", MISSING if attendance is None else f"{attendance}%",
               note="Not recorded" if attendance is None else None,
               meter=None if attendance is None else {"share": attendance, "series": "series-attendance",
                                                      "label": f"{attendance}% average attendance"}),
        figure("Average score", MISSING if score is None else f"{score}%",
               note="Not recorded" if score is None else plural(len(scores), "recorded score", "recorded scores")),
    ]


def enrolment_values(row):
    status = row["status"]
    return {"status": COMPLETION_LABELS[status], "tone": ENROLMENT_TONES[status],
            "attendance": row["attendance_pct"], "score": row["score"],
            "completed_on": short_date(row["completed_on"]) if row["completed_on"] is not None else None,
            "completed_on_iso": row["completed_on"].isoformat() if row["completed_on"] is not None else None}


def programme_checkpoint(row):
    """The selected enrolment's recorded reference, dates and learner status."""
    starts, ends = row["starts_on"], row["ends_on"]
    status = row["status"]
    if starts and ends:
        dates = date_range(starts, ends)
    elif starts:
        dates = "From " + short_date(starts)
    elif ends:
        dates = "Until " + short_date(ends)
    else:
        dates = "Not scheduled"
    return {"reference": row["reference"], "dates": dates, "status": COMPLETION_LABELS[status],
            "tone": ENROLMENT_TONES[status]}


SECTION_CRUMBS = {
    "overview": ("/", "Overview"), "orders": ("/orders", "Orders"),
    "products": ("/products", "Courses"), "reports": ("/reports", "Reports"),
}


def programme_params(source, origin=None, course_entry=None):
    return {"from": source if source in ("overview", "products") else None,
            **course_order_params(origin, "order_from"),
            "course_entry": "primary" if source == "products" and course_entry == "primary" else None}


def programme_href(programme_id, source="reports", origin=None, course_entry=None):
    return learning_href(f"/programmes/{programme_id}", programme_params(source, origin, course_entry))


def programme_roles_href(programme_id, source, origin=None, role=None, course_entry=None):
    query = {**programme_params(source, origin, course_entry), "view": "roles", "role": role}
    anchor = f"role-{role}" if role else "roles"
    return f"{learning_href(f'/programmes/{programme_id}', query)}#{anchor}"


def learner_target(person_id):
    return f"learner-{person_id}"


def programme_crumbs(programme, source, origin, course_entry=None):
    if source == "products":
        course = learning_href(f"/products/{programme['product_id']}", course_order_params(origin, "from"))
        target = "course-related-programme" if course_entry == "primary" else f"course-programme-{programme['programme_id']}"
        course += f"#{target}"
        label = programme["product_name"]
        if origin:
            return [SECTION_CRUMBS[origin["section"]], (origin["href"], origin["reference"]), (course, label)]
        return [SECTION_CRUMBS["products"], (course, label)]
    if source == "reports":
        anchor = quote("programme-" + programme["reference"], safe="")
        return [(f"/reports#{anchor}", "Reports")]
    return [SECTION_CRUMBS[source]]


def date_range(starts_on, ends_on):
    """"12 Jan 2026 to 18 Dec 2026": the ordinary spaces around "to" are the only places the range may break."""
    return f"{short_date(starts_on)} to {short_date(ends_on)}"


def programme_summary(row, today, source, origin=None):
    return {"name": row["name"], "href": programme_href(row["programme_id"], source, origin),
            "dates_text": date_range(row["starts_on"], row["ends_on"]), "state": programme_state(row, today)}


def programme_detail_values(programme, source, origin, role_view=False, selected=None, requested_role=None, course_entry=None):
    values = programme_summary(programme, datetime.datetime.now(UK_TIME).date(), source, origin)
    profile_context = {"programme": programme["programme_id"], **programme_params(source, origin, course_entry),
                       "roster_view": "roles" if role_view else None}
    groups = {status: [] for status in ("in progress", "completed", "withdrawn")}
    roles = {}
    for row in programme["roster"]:
        learner = {
            "name": row["full_name"], "attendance": row["attendance_pct"], "score": row["score"],
            "status": COMPLETION_LABELS[row["status"]], "tone": ENROLMENT_TONES[row["status"]],
            "role": recorded_role(row.get("job_title")),
            "href": person_href(row["person_id"], profile_context), "target": learner_target(row["person_id"]),
            "completion": ({"iso": row["completed_on"].isoformat(), "date_text": short_date(row["completed_on"])}
                           if row["status"] == "completed" and row["completed_on"] is not None else None),
        }
        groups[row["status"]].append(learner)
        role = recorded_role(row.get("job_title"))
        group = roles.setdefault(role, {"name": role, "learners": [], "completed": 0,
                                        "in_progress": 0, "withdrawn": 0, "open": False})
        group["learners"].append(learner)
        group[row["status"].replace(" ", "_")] += 1
        group["open"] |= str(row["person_id"]) == selected
    has_selected_learner = any(group["open"] for group in roles.values())
    for group in roles.values():
        group["key"] = role_key(group["name"])
        if not has_selected_learner:
            group["open"] = group["key"] == requested_role
    return {**values, "reference": programme["reference"],
            "ends_text": short_date(programme["ends_on"]),
            "product_href": learning_href(f"/products/{programme['product_id']}", course_order_params(origin, "from")),
            "product_name": programme["product_name"],
            "roles": sorted(roles.values(), key=lambda role: (-role["in_progress"], role["name"].casefold())),
            "role_view": role_view,
            "status_view_href": programme_href(programme["programme_id"], source, origin, course_entry) + "#roster-heading",
            "role_view_href": programme_roles_href(programme["programme_id"], source, origin, course_entry=course_entry),
            "roster_groups": [{"key": status.replace(" ", "-"),
                               "title": COMPLETION_LABELS[status], "learners": learners}
                              for status, learners in groups.items() if learners]}


def rounded_average(values):
    """The mean of the recorded values, rounded half up like the database's round(), or None when none is recorded."""
    values = [value for value in values if value is not None]
    if not values:
        return None
    return int((Decimal(sum(values)) / len(values)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def programme_figures(programme, roster, today):
    """Enrolled, Completed (n of n), Average attendance and, for a running programme, Days left; otherwise Average
    score. All four come from the roster the page lists."""
    enrolled = len(roster)
    counts = Counter(row["status"] for row in roster)
    completed, in_progress = counts["completed"], counts["in progress"]
    attendance = rounded_average(row["attendance_pct"] for row in roster)
    score = rounded_average(row["score"] for row in roster)
    dates = handover_dates(programme, today)
    items = [
        figure("Enrolled", number_text(enrolled), "learner" if enrolled == 1 else "learners",
               note=f"{in_progress:,} in progress" if enrolled else "No learners enrolled"),
        figure("Completed", number_text(completed), f"of {enrolled:,}",
               meter={"share": share(completed, enrolled), "series": "success",
                      "label": f"{completed:,} of {enrolled:,} learners completed"}),
        figure("Average attendance", MISSING if attendance is None else f"{attendance}%",
               note="Not recorded" if attendance is None else None,
               meter=None if attendance is None else {"share": attendance, "series": "series-attendance",
                                                      "label": f"{attendance}% average attendance"}),
    ]
    if dates:
        items.append(figure("Days left", number_text(dates["remaining_days"]),
                            note=f"Ends {dates['end']['label']}"))
    else:
        items.append(figure("Average score", MISSING if score is None else f"{score}%",
                            note="Not recorded" if score is None else "Across recorded scores"))
    return items


def programme_state(programme, today):
    """Running, finished or not started yet, from the programme's dates and today's date."""
    if programme["starts_on"] and programme["starts_on"] > today:
        return {"label": "Starts " + short_date(programme["starts_on"]), "tone": "neutral"}
    if programme["ends_on"] and programme["ends_on"] < today:
        return {"label": "Finished", "tone": "success"}
    return {"label": "Running", "tone": "accent"}


def programme_register(programme):
    """Return exact status counts only when every enrolment is accounted for."""
    enrolled = programme.get("enrolled")
    counts = tuple(programme.get(key) for key in ("completed", "in_progress", "withdrawn"))
    return (counts if isinstance(enrolled, int) and 1 <= enrolled <= 24
            and all(isinstance(count, int) and count >= 0 for count in counts)
            and sum(counts) == enrolled else None)


def latest_completion_values(programme, source):
    latest = programme.get("latest_completion")
    if not latest:
        return None
    completed_on = datetime.date.fromisoformat(latest["completed_on"])
    return {"name": latest["name"], "iso": latest["completed_on"],
            "date_text": short_date(completed_on),
            "href": f"{programme_href(programme['programme_id'], source)}#{learner_target(latest['person_id'])}"}


def handover_dates(programme, today):
    start, end = programme.get("starts_on"), programme.get("ends_on")
    if start is None or end is None or start >= end or not start <= today <= end:
        return None

    def point(day):
        return {"iso": day.isoformat(), "label": short_date(day), "long": long_date(day)}

    total_days = (end - start).days
    return {
        "start": point(start), "end": point(end),
        "remaining_days": (end - today).days,
        "elapsed_days": (today - start).days, "total_days": total_days,
        "elapsed_share": share((today - start).days, total_days),
    }


def role_coverage_values(programme, source):
    counts = ("total", "in_progress", "completed", "withdrawn")
    roles = {}
    for row in programme.get("role_counts") or ():
        name = recorded_role(row["job_title"])
        group = roles.setdefault(name, {"name": name, **dict.fromkeys(counts, 0)})
        for label in counts:
            group[label] += row[label]
    groups = sorted((role for role in roles.values() if role["in_progress"]),
                    key=lambda role: (-role["in_progress"], role["name"].casefold(), role["name"]))
    if groups:
        for group in groups:
            group["href"] = programme_roles_href(programme["programme_id"], source, role=role_key(group["name"]))
        return {"href": programme_roles_href(programme["programme_id"], source), "groups": groups}
    return None


def report_role_counts(programme):
    """Return a small, fully reconciled list of roles with learners in progress."""
    enrolled, in_progress = programme.get("enrolled"), programme.get("in_progress")
    if (not isinstance(enrolled, int) or isinstance(enrolled, bool) or not 0 <= enrolled <= 24
            or not isinstance(in_progress, int) or isinstance(in_progress, bool)
            or not 0 <= in_progress <= enrolled):
        return None
    rows = programme.get("role_counts")
    if rows is None:
        return [] if enrolled == 0 else None
    if not isinstance(rows, list) or len(rows) > 24:
        return None
    roles = {}
    recorded_total = 0
    for row in rows:
        if not isinstance(row, dict):
            return None
        total, progress = row.get("total"), row.get("in_progress")
        if (not isinstance(total, int) or isinstance(total, bool) or total < 0
                or not isinstance(progress, int) or isinstance(progress, bool)
                or not 0 <= progress <= total):
            return None
        job_title = row.get("job_title")
        if job_title is not None and not isinstance(job_title, str):
            return None
        name = recorded_role(job_title)
        roles[name] = roles.get(name, 0) + progress
        recorded_total += total
    if recorded_total != enrolled or sum(roles.values()) != in_progress:
        return None
    return [[name, count] for name, count in sorted(roles.items(), key=lambda item: (item[0].casefold(), item[0]))
            if count]


def programme_end_order(programme):
    """The one order running programmes take on Overview and Reports: ending soonest first, then by name."""
    ends_on = programme["ends_on"] or datetime.date.max
    return ends_on, programme["name"].casefold(), programme["name"], programme["reference"]


def lead_programme(running):
    """The running programme whose roles Overview and Reports both follow up: the first, in programme_end_order, with
    learners in progress. running is already in that order; None when nobody is in progress."""
    return next((programme for programme in running if programme["follow_up_text"]), None)


def overview_programmes(programmes):
    """Running customer programmes, in programme_end_order, with their learner progress."""
    today = datetime.datetime.now(UK_TIME).date()
    rows = []
    for programme in programmes:
        if programme_state(programme, today)["label"] != "Running":
            continue
        register, handover = programme_register(programme), handover_dates(programme, today)
        enrolled = programme["enrolled"] or 0
        completed = programme["completed"] or 0
        in_progress = programme["in_progress"] or 0
        rows.append((programme_end_order(programme), {
            "name": programme["name"],
            "programme_id": programme["programme_id"],
            "reference": programme["reference"],
            "href": programme_href(programme["programme_id"], "overview"),
            "completion_text": f"{completed:,} of {enrolled:,}" if enrolled else "No learners enrolled",
            "follow_up_text": f"{plural(in_progress, 'learner', 'learners')} in progress" if in_progress else None,
            "in_progress": in_progress,
            "completed": completed,
            "withdrawn": programme.get("withdrawn") or 0,
            "enrolled": enrolled,
            "register": register,
            "role_coverage": role_coverage_values(programme, "overview"),
            "latest_completion": latest_completion_values(programme, "overview"),
            "handover": handover,
            "dates_text": date_range(programme["starts_on"], programme["ends_on"]),
            "attendance": None if programme["attendance_pct"] is None else int(programme["attendance_pct"]),
            "score": None if programme.get("average_score") is None else int(programme["average_score"]),
        }))
    rows.sort(key=lambda row: row[0])
    return [row[1] for row in rows]


def share(part, whole):
    """part as a percentage of whole, rounded to one decimal, for chart widths."""
    return round(100 * part / whole, 1) if whole else 0


# ---------- course colours ----------

COURSE_SLOTS = 6  # --course-1 to --course-6 in tokens.css; a seventh and later course shares --course-other


def course_tokens(products):
    """Each course in the customer's catalogue gets its colour token in catalogue order (name, then reference, as
    Courses lists them), so a course has the same colour on every page that shows it."""
    return {str(product["product_id"]): f"course-{index + 1}" if index < COURSE_SLOTS else "course-other"
            for index, product in enumerate(products)}


def course_part(product_id, products_by_id, tokens):
    """The token and the name a chart shows for one course; courses past the sixth are one "Other courses" part."""
    token = tokens.get(str(product_id), "course-other")
    product = products_by_id.get(str(product_id))
    return token, (product["name"] if product and token != "course-other" else "Other courses")


def course_legend(products, tokens, present):
    """Mark and name for each course a chart shows, in catalogue order, with "Other courses" last."""
    items, other = [], False
    for product in products:
        product_id = str(product["product_id"])
        if product_id not in present:
            continue
        if tokens[product_id] == "course-other":
            other = True
        else:
            items.append({"name": product["name"], "token": tokens[product_id]})
    if other or any(product_id not in tokens for product_id in present):
        items.append({"name": "Other courses", "token": "course-other"})
    return items


def course_months(counts, today, products):
    """A twelve-month series whose every month is split by course: counts maps a month's first day to a Counter of
    product IDs. Each month's parts add up to its printed total; None when the twelve months hold nothing."""
    if not any(sum(month.values()) for month in counts.values()):
        return None
    months = [activity.month_start(today, offset) for offset in range(-11, 1)]
    series = activity.monthly_series({month: sum(counts.get(month, Counter()).values()) for month in months}, today)
    tokens = course_tokens(products)
    by_id = {str(product["product_id"]): product for product in products}
    order = {product_id: index for index, product_id in enumerate(by_id)}
    present = set()
    for month, item in zip(months, series["items"]):
        parts = {}
        for product_id, count in sorted(counts.get(month, Counter()).items(),
                                        key=lambda entry: (order.get(entry[0], len(order)), entry[0])):
            if not count:
                continue
            present.add(product_id)
            token, name = course_part(product_id, by_id, tokens)
            part = parts.setdefault(token, {"token": token, "name": name, "value": 0})
            part["value"] += count
        item["parts"] = list(parts.values())
    series["legend"] = course_legend(products, tokens, present)
    return series


def completions_by_course(rosters, today):
    """Completions in the last twelve months by month and course, from the programmes' own rosters."""
    first = activity.month_start(today, -11)
    counts = {}
    for programme in rosters:
        for row in programme["roster"]:
            day = row["completed_on"]
            if row["status"] == "completed" and day and first <= day <= today:
                counts.setdefault(activity.month_start(day), Counter())[str(programme["product_id"])] += 1
    return counts


def orders_by_course(orders, products, today):
    """Orders placed in the last twelve months by month and course. An order is counted once, under the course of its
    largest line (by amount, then catalogue order), so each month's parts add up to its number of orders."""
    first = activity.month_start(today, -11)
    order = {str(product["product_id"]): index for index, product in enumerate(products)}
    counts = {}
    for row in orders:
        day = row["ordered_on"]
        if not day or not first <= day <= today:
            continue
        lines = [line for line in row.get("purchase_lines") or [] if line.get("product_id")]
        main = min(lines, key=lambda line: (-(line.get("quantity") or 0) * (line.get("unit_price_pence") or 0),
                                            order.get(str(line["product_id"]), len(order)))) if lines else None
        counts.setdefault(activity.month_start(day), Counter())[str(main["product_id"]) if main else "none"] += 1
    return counts


def reports_values(programmes, learners):
    """Everything Reports shows: totals, the two charts (already measured, in percent) and the programme rows."""
    today = datetime.datetime.now(UK_TIME).date()
    rows = []
    for index, g in enumerate(programmes):
        enrolled = g["enrolled"] or 0
        completed, in_progress, withdrawn = (g.get(key) or 0 for key in ("completed", "in_progress", "withdrawn"))
        product_id = str(g.get("product_id"))
        summary_row = programme_summary(g, today, "reports")
        rows.append({
            **summary_row, "reference": g["reference"], "programme_id": g["programme_id"],
            "enrolled": number_text(enrolled), "completed": number_text(g.get("completed")),
            "learners_text": plural(enrolled, "learner", "learners"),
            "attendance": None if g["attendance_pct"] is None else int(g["attendance_pct"]),
            "score": None if g["average_score"] is None else int(g["average_score"]),
            "completed_share": share(completed, enrolled), "in_progress_share": share(in_progress, enrolled),
            "withdrawn_share": share(withdrawn, enrolled),
            "completion_text": f"{completed:,} of {enrolled:,}",
            "in_progress": number_text(g.get("in_progress")), "withdrawn": number_text(g.get("withdrawn")),
            "follow_up_text": f"{plural(in_progress, 'learner', 'learners')} in progress" if in_progress else None,
            "register": programme_register(g),
            "report_role_counts": report_role_counts(g),
            "role_coverage": role_coverage_values(g, "reports") if summary_row["state"]["label"] == "Running" else None,
            "latest_completion": latest_completion_values(g, "reports"),
            "handover": handover_dates(g, today),
            "starts_iso": g["starts_on"].isoformat() if g["starts_on"] else "",
            "ends_iso": g["ends_on"].isoformat() if g["ends_on"] else "",
            "index": index,
            "order": programme_end_order(g),
        })
    # Running programmes lead, in the order Overview uses; the others keep the order they were read in.
    rows.sort(key=lambda row: (0, row["order"]) if row["state"]["label"] == "Running" else (1, (row["index"],)))
    enrolled = sum(g["enrolled"] or 0 for g in programmes)
    completed = sum(g.get("completed") or 0 for g in programmes)
    totals = [{"label": "Programmes", "value": number_text(len(programmes)), "unit": ""},
              {"label": "Enrolments", "value": number_text(enrolled), "unit": ""},
              {"label": "Completion", "value": number_text(round(100 * completed / enrolled)) if enrolled else MISSING,
               "unit": "%" if enrolled else ""}]
    completion_detail = (f"{completed:,} of {plural(enrolled, 'enrolment', 'enrolments')} completed"
                         if enrolled else "No enrolments")
    primary = lead_programme([row for row in rows if row["state"]["label"] == "Running"])
    states = Counter(row["state"]["label"] if row["state"]["label"] in ("Running", "Finished") else "Upcoming"
                     for row in rows)
    summary = [f"{states[label]:,} {label.lower()}" for label in ("Running", "Upcoming", "Finished") if states[label]]
    return {"programmes": rows, "primary_report": primary, "totals": totals, "completion_detail": completion_detail, "scale": [100, 75, 50, 25, 0],
            "summary": summary or None}


# ---------- the staff page ----------

AUDIT_LOOK = {
    # event: label, icon, tone
    "refused tenant": ("Tenant refused", "shield-x", "danger"),
    "unassigned visit": ("Unassigned visit", "user-round-x", "warning"),
    "detail not found": ("Detail not found", "search-x", "accent"),
    "staff assign": ("Membership change", "user-check", "success"),
    "switch customer": ("Organisation switch", "refresh-cw", "accent"),
    "contractor mark": ("Contractor mark", "user-check", "neutral"),
    "simulate change": ("Source change", "git-compare-arrows", "accent"),
    "sync": ("Data update", "refresh-cw", "accent"),
}
AUDIT_OUTCOME_LOOK = {
    STAFF_ACCESS_REFUSED: ("Staff access refused", "shield-x", "danger"),
    CROSS_SITE_FORM_REFUSED: ("Cross-site form refused", "shield-x", "danger"),
    "no membership to remove": ("Membership unchanged", "user-round-x", "neutral"),
    "membership already held": ("Membership unchanged", "user-check", "neutral"),
    "membership removed": ("Membership removed", "user-minus", "warning"),
    SWITCH_REFUSED: ("Switch refused", "shield-x", "danger"),
    db.CONTRACTOR_OUTCOMES[True]: ("Marked as contractor", "user-plus", "accent"),
    db.CONTRACTOR_OUTCOMES[False]: ("Contractor mark cleared", "user-minus", "neutral"),
}
CLASSIFICATION_TONES = {"another customer's record": "danger", "unknown ID": "warning", "own record": "neutral"}


def audit_row_for_screen(row, customer_names):
    """One audit row as the staff page shows it, every identifier whole. Used by the page and by the live list."""
    look = AUDIT_LOOK.get(row["event"], (first_upper(row["event"]), "shield", "neutral"))
    label, icon, tone = AUDIT_OUTCOME_LOOK.get(row["outcome"], look)
    classification = row.get("classification") or ""
    at = uk_time(row["at"])
    outcome = first_upper(row["outcome"])
    if row["route"].startswith("/"):
        details = [detail("Page", row["route"])]
    else:
        details = [detail("Started by", first_upper(row["route"]))]
    if row["target_id"]:
        target = data.uuid_text_or_none(row["target_id"])
        details.append(detail("Record ID", target, is_id=True) if target else detail("Record ID", "Not a valid ID"))
    if row["tenant_id"]:
        details.append(detail("Tenant ID", row["tenant_id"], is_id=True))
    if row["object_id"]:
        details.append(detail("Object ID", row["object_id"], is_id=True))
    if row["customer_id"]:
        name = customer_names.get(row["customer_id"])
        details.append(detail("Customer", name) if name else detail("Customer ID", row["customer_id"], is_id=True))
    return {"key": str(row["audit_id"]), "event": label, "icon": icon, "tone": tone,
            # An outcome that only repeats the event's name is left out.
            "outcome": "" if outcome.lower() == label.lower() else outcome,
            "time_text": at.strftime("%H:%M"), "date_text": short_date(at), "details": details,
            "classification": first_upper(classification),
            "classification_tone": CLASSIFICATION_TONES.get(classification, "neutral")}


def detail(label, value, is_id=False):
    """One labelled fact on an audit row. is_id marks an identifier, which the page sets in the identifier style."""
    return {"label": label, "value": str(value), "is_id": is_id}


def user_row(row, customers=()):
    """One person on the staff page. access: one entry per customer (id, name, held), for the tick boxes. name is the
    directory display name of the People record linked to this sign-in, if any; reference tells people apart
    without one: the object ID's first group, which staff can match against the ID the person sees."""
    held = set(row["customer_ids"] or [])
    names = list(row["customer_names"] or [])
    return {"key": str(row["user_id"]), "user_id": str(row["user_id"]), "object_id": str(row["object_id"]),
            "name": row.get("display_name"), "reference": "Account " + str(row["object_id"]).split("-", 1)[0],
            "tenant_id": str(row["tenant_id"]), "first_seen": short_date_time(row["first_seen"]),
            "last_seen": short_date_time(row["last_seen"]), "customer": ", ".join(names),
            "access": [{"id": str(c["customer_id"]), "name": c["name"], "held": c["customer_id"] in held}
                       for c in customers],
            "is_staff": row["is_staff"], "is_contractor": row["kind"] == "contractor"}


def sync_values(report):
    """The sync card: snapshots, the stamp, per-table counts and the list of changes from the last sync."""
    changes_word = {"inserted": "new", "updated": "changed", "deleted": "removed"}
    counts = []
    for table, count in sorted((report["counts"] or {}).items()):
        parts = [f"{count[kind]:,}\u00a0{word}" for kind, word in changes_word.items() if count.get(kind)]
        counts.append({"key": table, "label": first_upper(table.replace("_", " ")),
                       "total": number_text(count.get("total")),
                       "changes_text": ", ".join(parts), "changed": bool(parts)})  # breaks only after a comma
    age = None
    if report["synced_at"] is not None:
        age = int((datetime.datetime.now(datetime.timezone.utc) - report["synced_at"]).total_seconds())
    pending = report["upstream_snapshot"] != report["applied_snapshot"]
    # The list of changes keeps at most sync.LONGEST_DIFF_KEPT records; the total comes from the per-table counts.
    changed_total = sum(count.get(kind) or 0 for count in (report["counts"] or {}).values() for kind in changes_word)
    return {"upstream": f"version {report['upstream_snapshot']}",
            "applied": f"version {report['applied_snapshot']}" if report["applied_snapshot"] else "nothing yet",
            "pending": pending, "updated": updated_values(report["synced_at"], age), "counts": counts,
            "changed_total": changed_total,
            # Entries from before records were grouped were plain text; the next sync replaces them.
            "changes": [change_for_screen(entry) for entry in (report["diff"] or []) if isinstance(entry, dict)]}


def change_for_screen(entry):
    """One record from the sync's list of changes: its name, and each changed field with old and new values apart."""
    kind, table = entry["kind"], entry["table"]
    fields = [{"label": FIELD_LABELS.get(f["field"], first_upper(f["field"].replace("_", " "))),
               "old": change_value(table, f["field"], f["old"]), "new": change_value(table, f["field"], f["new"])}
              for f in entry.get("fields", [])]
    return {"key": f"{kind} {entry['record']}", "kind": kind, "subject": entry["record"],
            "detail": {"new": "Added", "removed": "Removed"}.get(kind, ""), "fields": fields}


FIELD_LABELS = {
    "completed_on": "Completed on", "attendance_pct": "Attendance", "purchase_order": "Purchase order",
    "ordered_on": "Ordered", "starts_on": "Starts", "ends_on": "Ends", "job_title": "Job title", "full_name": "Name",
    "price_pence": "Price", "unit_price_pence": "Unit price", "client_since": "Client since",
}
# Enrolment states as the Reports legend writes them.
COMPLETION_LABELS = {"completed": "Completed", "in progress": "In progress", "withdrawn": "Withdrawn"}


def first_upper(text):
    """Capital first letter, the rest untouched (so references such as SO-UEMPW3 keep their case)."""
    return text[:1].upper() + text[1:]


def change_value(table, field, text):
    """A value from the list of changes as the other pages show it: nothing as the missing sign, statuses with the labels
    Orders and Reports use, pounds with the sign, ISO dates as "15 Nov 2026"."""
    if text in (None, "", "None"):
        return MISSING
    if field == "status" and table == "orders":
        return order_look(text)["status"]
    if field == "status":
        return COMPLETION_LABELS.get(text, first_upper(text))
    if field.endswith("_pence") and text.isdigit():
        return "£" + pounds_text(int(text))
    if field.endswith("_pct"):
        return f"{text}%"
    try:
        return short_date(datetime.date.fromisoformat(text))
    except ValueError:
        return text


def admin_values(users, customers, audit, report):
    names = {row["customer_id"]: row["name"] for row in customers}
    return {"pending": [user_row(row) for row in users if not row["customer_ids"]],
            "members": [user_row(row, customers) for row in users if row["customer_ids"]],
            "customers": [{"id": str(row["customer_id"]), "name": row["name"]} for row in customers],
            "audit": [audit_row_for_screen(row, names) for row in audit[:AUDIT_ROWS_SHOWN]],
            "audit_limit": AUDIT_ROWS_SHOWN,
            "sync": sync_values(report)}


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
    return render_page(request, "privacy.html", page_title="Privacy", deletion_date=long_date(DELETION_DAY))


def how_it_works_page(request: Request):
    helpdesk_email = os.environ.get("PORTAL_HELPDESK_EMAIL", "").strip()
    helpdesk_href = email_action(helpdesk_email)
    if not helpdesk_href:
        helpdesk_email = ""
        helpdesk_href = "mailto:?subject=" + quote(f"{PRODUCT_NAME} help", safe="")
    else:
        helpdesk_href += "?subject=" + quote(f"{PRODUCT_NAME} help", safe="")
    return render_page(request, "how_it_works.html", page_title="FAQ",
                       helpdesk_email=helpdesk_email, helpdesk_href=helpdesk_href)


def signed_out_page(request: Request):
    response = render_page(request, "signed_out.html", page_title="Signed out")
    response.delete_cookie(owner_auth.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


def owner_sign_in_page(request: Request):
    if not owner_auth.config():
        raise NotFound()
    return render_page(request, "owner_sign_in.html", page_title="Owner sign-in")


async def owner_sign_in(request: Request):
    settings = owner_auth.config()
    if not settings:
        raise NotFound()
    if not is_same_origin(request):
        raise CrossSiteRequest()
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        return render_page(request, "owner_sign_in.html", status=400, page_title="Owner sign-in", error=True)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > owner_auth.MAX_BODY:
            return render_page(request, "owner_sign_in.html", status=400, page_title="Owner sign-in", error=True)
        body.extend(chunk)
    address = owner_auth.client_address(request)
    try:
        raw = body.decode("utf-8")
        if re.search(r"%(?![0-9a-fA-F]{2})", raw):
            raise ValueError("Invalid form encoding")
        fields = parse_qsl(raw, strict_parsing=True, max_num_fields=2, encoding="utf-8", errors="strict")
        values = dict(fields)
        if len(fields) != 2 or set(values) != {"username", "password"}:
            raise ValueError("Invalid form")
        username, password = values["username"], values["password"]
        if not 1 <= len(username.encode("utf-8")) <= 128 or not 1 <= len(password.encode("utf-8")) <= 1024:
            raise ValueError("Invalid form")
    except (UnicodeError, ValueError):
        return render_page(request, "owner_sign_in.html", status=400, page_title="Owner sign-in", error=True)
    reservation = owner_auth.allow_attempt(address)
    if not reservation or not await run_in_threadpool(owner_auth.credentials_match, settings, username, password):
        return render_page(request, "owner_sign_in.html", status=401, page_title="Owner sign-in", error=True)
    owner_auth.forgive_attempt(address, reservation)
    response = RedirectResponse("/", status_code=303, headers=NO_STORE)
    response.set_cookie(owner_auth.COOKIE, owner_auth.make_session(settings), max_age=owner_auth.LIFETIME,
                        secure=True, httponly=True, samesite="strict", path="/")
    return response


def favicon():
    """Browsers ask for /favicon.ico whatever the page says; answer with the designed icon if there is one."""
    icon = STATIC_DIR / "favicon.svg"
    if icon.is_file():
        return FileResponse(icon, media_type="image/svg+xml", headers={"Cache-Control": STATIC_OTHER_CACHE})
    return Response(status_code=204)


def robots_txt():
    """Keep search engines out of a private portal."""
    return Response(ROBOTS_TXT, media_type="text/plain", headers={"Cache-Control": STATIC_OTHER_CACHE})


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

def overview_meta(running):
    """"2 programmes running" under the Overview title: the scope of the four figures, which count across them."""
    if not running:
        return "No programmes running"
    return f"{plural(len(running), 'programme', 'programmes')} running"


def overview_figures(running, attendance):
    """The four Overview figures, each across every running programme; each programme's own figures are in its section.
    attendance is the average recorded attendance over those programmes' enrolments, or None."""
    in_progress = sum(programme["in_progress"] for programme in running)
    completed = sum(programme["completed"] for programme in running)
    enrolled = sum(programme["enrolled"] for programme in running)
    remaining = [programme["handover"]["remaining_days"] for programme in running if programme["handover"]]
    return [
        {"label": "In progress", "value": f"{in_progress:,}", "unit": "learner" if in_progress == 1 else "learners"},
        {"label": "Completed", "value": f"{completed:,}", "unit": f"of {enrolled:,}",
         "meter": {"share": share(completed, enrolled), "series": "success",
                   "label": f"{completed:,} of {enrolled:,} learners completed"}},
        {"label": "Average attendance", "value": MISSING if attendance is None else f"{attendance}%",
         "href": "/reports#attendance", "link_label": "Average attendance, by completion month in Reports",
         **({"note": "Not recorded"} if attendance is None else
            {"meter": {"share": attendance, "series": "series-attendance",
                       "label": f"{attendance}% average attendance"}})},
        {"label": "Days left", "value": f"{min(remaining):,}" if remaining else MISSING,
         "note": "Until the next programme ends" if remaining else None},
    ]


def with_course_months(conn, page):
    """Adds what the completions chart needs to split each month by course: the catalogue (for the colours) and
    every programme's roster, read through the same customer-scoped reads as the programme page."""
    page["products"] = data.read_products(conn)
    page["rosters"] = [programme for programme in (data.read_programme(conn, row["programme_id"])
                                                   for row in page["programmes"]) if programme]
    return page


def training_values(page, today):
    """The completions chart split by course, and attendance by completion month."""
    training = activity.training_series(page["training_months"], today)
    training["completions"] = course_months(completions_by_course(page["rosters"], today), today, page["products"])
    return training


def overview_page(request: Request):
    # The root is also the public front door. A present header still goes through the usual sign-in gate.
    if (identity.PRINCIPAL_HEADER not in request.headers and not identity.shim_is_enabled()
            and owner_auth.session_identity(request.cookies) is None):
        return render_page(request, "landing.html", page_title="Sign in")
    def read(conn):
        page = data.read_overview_page(conn)
        page["running"] = overview_programmes(page["programmes"])
        page["attendance"] = data.read_average_attendance(conn, [row["programme_id"] for row in page["running"]])
        return page

    caller, user, (page, stamp) = run_customer_request(request, lambda conn: read_consistent_learning(conn, read))
    next_session = os.environ.get("PORTAL_NEXT_SESSION", "").strip()
    running = page["running"]
    return render_page(
        request, "overview.html", **signed_in_values(caller, user, page["customer"], "overview", "Overview"),
        sync_overdue=overdue_values(stamp),
        figures=overview_figures(running, page["attendance"]), head_meta=overview_meta(running),
        recent_orders=[order_row(o) for o in page["recent_orders"]],
        running_programmes=running, lead=lead_programme(running),
        contact=contact_values(contact_override() or page["contact"]),
        next_session={"title": next_session} if next_session else None)


def orders_figures(orders):
    """Orders, Open, Total value and Paid, from the customer's own orders."""
    total = sum(o["total_pence"] for o in orders)
    paid = sum(o["total_pence"] for o in orders if o["status"] == "paid")
    open_count = sum(1 for o in orders if o["status"] in data.OPEN_ORDER_STATUSES)
    dates = [o["ordered_on"] for o in orders if o["ordered_on"]]
    return [
        {"label": "Orders", "value": f"{len(orders):,}",
         "note": f"Latest {short_date(max(dates))}" if dates else "None placed yet"},
        {"label": "Open", "value": f"{open_count:,}", "unit": f"of {len(orders):,}",
         "meter": {"share": share(open_count, len(orders)), "label": f"{open_count:,} of {len(orders):,} orders open"}},
        {"label": "Total value", "sign": "£", "value": pounds_text(total)},
        {"label": "Paid", "sign": "£", "value": pounds_text(paid),
         "meter": {"share": share(paid, total), "series": "success",
                   "label": f"£{pounds_text(paid)} of £{pounds_text(total)} paid"}},
    ]


def orders_page(request: Request):
    caller, user, (page, stamp, products) = run_customer_request(
        request, lambda conn: (data.read_orders_page(conn), data.read_sync_stamp(conn), data.read_products(conn)))
    values = orders_values(page["orders"], course_tokens(products))
    today = datetime.datetime.now(UK_TIME).date()
    requested_source = request.query_params.get("paid_source")
    paid_source = next(
        (source["target"] for course in values["paid_spend"] for source in course["sources"]
         if source["target"] == requested_source),
        None,
    )
    override = contact_override()
    contact = contact_values(override or page["contact"])
    return render_page(request, "orders.html", **signed_in_values(caller, user, page["customer"], "orders", "Orders"),
                       order_contact=contact, paid_source=paid_source, sync_overdue=overdue_values(stamp),
                       figures=orders_figures(page["orders"]),
                       order_activity=course_months(orders_by_course(page["orders"], products, today), today, products),
                       **values)


def order_page(request: Request, order_id: str):
    """One order. A malformed ID, a missing ID and another customer's ID all give the same not-found page."""
    from_overview = request.query_params.get("from") == "overview"
    reject_control_ids(order_id)
    wanted = data.uuid_text_or_none(order_id)
    raw_course = request.query_params.get("paid_course")
    course = "other" if raw_course == "other" else data.uuid_text_or_none(raw_course)

    def read(conn):
        page = data.read_order_page(conn, wanted)
        page["stamp"] = data.read_sync_stamp(conn)
        page["contact"] = data.read_point_of_contact(conn) if page["order"] else None
        page["paid_source"] = None
        page["paid_line"] = None
        if not from_overview and course and page["order"] and page["order"]["status"] == "paid":
            target = f"paid-spend-{course}-{wanted}"
            values = orders_values(data.read_orders(conn))
            source = next((source for group in values["paid_spend"] for source in group["sources"]
                           if source["target"] == target), None)
            if source:
                page["paid_source"] = target
                page["paid_line"] = urlsplit(source["href"]).fragment or None
        return page

    caller, user, page = run_customer_request(request, read)
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    order = order_detail_values(page["order"], from_overview, page["programmes"])
    section = "overview" if from_overview else "orders"
    crumbs = [SECTION_CRUMBS["overview"]] if from_overview else [(f"/orders#{order['target']}", "Orders")]
    paid_return_href = None
    if page["paid_source"]:
        target = page["paid_source"]
        paid_return_href = f"/orders?paid_source={target}#{target}"
        if not page["paid_line"]:
            crumbs = [(paid_return_href, "Paid spend")]
    return render_page(request, "order_detail.html",
                       **signed_in_values(caller, user, page["customer"], section, order["title"]),
                       crumbs=crumbs, order=order, paid_line=page["paid_line"], paid_return_href=paid_return_href,
                       sync_overdue=overdue_values(page["stamp"]), figures=order_figures(order),
                       order_contact=contact_values(contact_override() or page["contact"]))


def order_document(request: Request, order_id: str):
    """Download one order from the same customer-scoped read as its detail page."""
    reject_control_ids(order_id)
    wanted = data.uuid_text_or_none(order_id)
    caller, user, page = run_customer_request(
        request, lambda conn: {**data.read_order_page(conn, wanted), "contact": data.read_point_of_contact(conn)})
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    order = page["order"]
    content = order_documents.render_order_document(page["customer"], order, contact_override() or page["contact"])
    reference = re.sub(r"[^A-Za-z0-9_-]+", "-", order["reference"]).strip("-_")[:80] or str(wanted)
    prefix = "receipt" if order["status"] == "paid" else "order"
    return Response(content, media_type="application/pdf", headers={
        **NO_STORE,
        "Content-Disposition": f'attachment; filename="{prefix}-{reference}.pdf"',
    })


def figure(label, value, unit=None, note=None, meter=None, sign=None):
    """One figure for the strip under a page head (see figures in _parts.html)."""
    return {"label": label, "value": value, "unit": unit, "note": note, "meter": meter, "sign": sign}


def course_usage(products, bookings):
    """Booked units by course, in catalogue order, each in its course colour, measured against the largest."""
    tokens = course_tokens(products)
    items = [{"label": product["name"], "value": bookings[product["product_id"]],
              "text": f"{bookings[product['product_id']]:,}", "token": tokens[str(product["product_id"])]}
             for product in products if product["product_id"] in bookings]
    return {"items": items, "peak": max(1, max(item["value"] for item in items))} if items else None


def products_page(request: Request):
    caller, user, (page, stamp) = run_customer_request(
        request, lambda conn: (data.read_products_page(conn), data.read_sync_stamp(conn)))
    products = page["products"]
    units = sum(page["bookings"].get(product["product_id"]) or 0 for product in products)
    prices = sorted({product["price_pence"] for product in products})
    figures = [
        figure("Courses", number_text(len(products)), note="In your catalogue"),
        figure("Booked units", number_text(units), note="Across all orders not cancelled"),
        figure("Programmes", number_text(page["programmes"]), note="Run on these courses"),
        figure("List prices", pounds_text(prices[0]) if prices else MISSING, f"to £{pounds_text(prices[-1])}" if len(prices) > 1 else None,
               sign="£" if prices else None, note=None if len(prices) > 1 else "Per learner"),
    ]
    return render_page(request, "products.html",
                       **signed_in_values(caller, user, page["customer"], "products", "Courses"),
                       sync_overdue=overdue_values(stamp), figures=figures,
                       products=[product_row(product) for product in products],
                       course_usage=course_usage(products, page["bookings"]))


def product_page(request: Request, product_id: str):
    reject_control_ids(product_id)
    wanted = data.uuid_text_or_none(product_id)

    def read(conn):
        page = data.read_product_page(conn, wanted)
        origin = read_course_order_context(conn, request, wanted, "from") if page["product"] else None
        contact = data.read_point_of_contact(conn) if page["product"] else None
        return page, origin, contact

    caller, user, ((page, origin, contact), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    product = page["product"]
    if product is None:
        raise NotFound()
    product_view = product_detail_values(product, origin)
    active_nav = origin["section"] if origin else "products"
    if origin:
        crumbs = [SECTION_CRUMBS[active_nav], (origin["href"], origin["reference"])]
    else:
        crumbs = [(f"/products#{product_view['target']}", "Courses")]
    return render_page(request, "product_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, product["name"]),
                       crumbs=crumbs, product=product_view, booking=origin,
                       sync_overdue=overdue_values(stamp), figures=product_figures(product),
                       course_contact=contact_values(contact_override() or contact),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]))


def people_page(request: Request):
    def read(conn):
        page = data.read_people_page(conn)
        programmes = data.read_programme_reports(conn)
        rosters = [programme for programme in (data.read_programme(conn, row["programme_id"]) for row in programmes)
                   if programme]
        return page, learner_history(programmes, rosters), data.read_sync_stamp(conn)

    caller, user, (page, history, stamp) = run_customer_request(request, read)
    context = people_context(request)
    learner_roles = {(person["job_title"] or "").strip().casefold() for person in page["learners"]
                     if (person["job_title"] or "").strip()}
    people_figures = [
        figure("People", number_text(len(page["contacts"]) + len(page["learners"]))),
        figure("Contacts", number_text(len(page["contacts"])), note="People you work with"),
        figure("Learners", number_text(len(page["learners"])), note="Enrolled in training"),
        figure("Roles", number_text(len(learner_roles)), note="Recorded learner roles"),
    ]
    view = context["view"] or "all"
    query = context["q"]
    search_context = {**context, "role": ""}
    sections = [
        {"title": "Organisation contacts", "key": "contacts", "people": person_rows(page["contacts"], search_context)},
        {"title": "Learners", "key": "learners", "people": person_rows(page["learners"], search_context, history)},
    ]
    counts = {section["key"]: len(section["people"]) for section in sections}
    counts["all"] = sum(counts.values())
    searched_learners = sections[1]["people"]
    role_people = person_rows(page["learners"], context, history) if context["role"] else []
    if context["role"]:
        sections[1]["people"] = role_people
    views = [
        {"key": key, "label": label, "count": number_text(counts[key]),
         "href": learning_href("/people", {"q": query, "view": key if key != "all" else None})}
        for key, label in PEOPLE_VIEWS.items()
    ]
    if view != "all":
        sections = [section for section in sections if section["key"] == view]
    elif len(page["learners"]) > PEOPLE_ROLE_GROUPS_FROM and sections[1]["people"]:
        # A long register gets landmarks: the learners split by role; a role with no match is left out.
        sections = [sections[0], *role_sections(sections[1]["people"])]
    # Learners by role counts the learners the search found, and each role keeps the search when it filters.
    role_counts = Counter(recorded_role(person["job_title"]) for person in searched_learners)
    most = max(role_counts.values(), default=0)
    learners_by_role = [
        {"name": name, "count": count, "share": share(count, most), "current": name.casefold() == context["role"].casefold(),
         "href": learning_href("/people", {"q": query, "view": "learners", "role": name}) if name != "No role recorded" else None}
        for name, count in sorted(role_counts.items(), key=lambda item: (-item[1], item[0].casefold()))
    ]
    return render_page(request, "people.html", **signed_in_values(caller, user, page["customer"], "people", "People"),
                       sync_overdue=overdue_values(stamp), figures=people_figures,
                       query=query, view=view, views=views, sections=sections,
                       role=context["role"], role_count=plural(len(role_people), "learner", "learners"),
                       learners_by_role=learners_by_role,
                       clear_href=learning_href("/people", {"view": context["view"]}),
                       has_records=bool(page["contacts"] or page["learners"]) if view == "all" else bool(page[view]))


def read_person_programme_context(conn, request, person, source_key):
    programme = learner_programme(person, request.query_params.get("programme"))
    source = programme_source(request.query_params.get(source_key))
    origin = None
    if programme and source == "products":
        origin = read_course_order_context(conn, request, programme["product_id"], "order_from")
    return programme, source, origin


def person_page(request: Request, person_id: str):
    reject_control_ids(person_id)
    wanted = data.uuid_text_or_none(person_id)
    requested_programme = data.uuid_text_or_none(request.query_params.get("programme"))
    role_view = request.query_params.get("roster_view") == "roles"
    course_entry = request.query_params.get("course_entry")

    def read(conn):
        page = data.read_person_page(conn, wanted)
        lineage = read_person_programme_context(conn, request, page["person"], "from")
        selected, source, origin = lineage
        review = None
        if selected and selected["status"] == "in progress":
            programme_page = data.read_programme(conn, selected["programme_id"])
            if programme_page:
                review = learner_review(programme_page["roster"], wanted, selected["programme_id"], source, origin, role_view, course_entry)
        return page, lineage, review

    def read_with_stamp(conn):
        return read_consistent_learning(conn, read) if requested_programme else (read(conn), None)

    caller, user, ((page, (programme, source, origin), review), stamp) = run_customer_request(request, read_with_stamp)
    person = page["person"]
    if person is None:
        raise NotFound()
    programme_id, programme_return = None, None
    if programme:
        programme_id = programme["programme_id"]
        programme_context = programme_params(source, origin, course_entry)
        return_params = {**programme_context, "view": "roles" if role_view else None,
                         "selected": wanted if role_view else None}
        programme_return = f"{learning_href(f'/programmes/{programme_id}', return_params)}#{learner_target(wanted)}"
        active_nav = origin["section"] if origin else source
        crumbs = [SECTION_CRUMBS[active_nav], (programme_return, programme["name"])]
        provider_context = {"programme": programme_id, "programme_from": source if source != "reports" else None,
                            "roster_view": "roles" if role_view else None,
                            **course_order_params(origin, "order_from"),
                            "course_entry": programme_context["course_entry"]}
    else:
        provider_context = people_context(request)
        crumbs, active_nav = people_crumbs(provider_context), "people"
        # Back returns to this person's row in the People register, which takes focus there.
        crumbs[-1] = (f"{crumbs[-1][0]}#{person_target(wanted)}", crumbs[-1][1])
    provider_href = None
    provider = contact_values(contact_override() or page["contact"])
    if provider:
        provider_href = learning_href("/contact", {"from": "people", "person": wanted, **provider_context})
    person_values = person_detail_values(person, programme_id, programme_return)
    return render_page(request, "person_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, person["full_name"]),
                       employer=page["customer"]["name"], person=person_values, figures=person_figures(person_values),
                       sync_overdue=overdue_values(stamp),
                       crumbs=crumbs, provider_href=provider_href, provider=provider, review=review,
                       programme_return=programme_return,
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]) if programme and stamp else None,
                       learner_status_href=person_href(wanted, {"programme": programme_id, **programme_context,
                                                                "roster_view": "roles" if role_view else None})
                       if programme and programme["status"] == "in progress" else None)


def programme_page(request: Request, programme_id: str):
    reject_control_ids(programme_id)
    wanted = data.uuid_text_or_none(programme_id)
    source = programme_source(request.query_params.get("from"))
    course_entry = request.query_params.get("course_entry")

    def read(conn):
        page = data.read_programme_page(conn, wanted)
        programme = page["programme"]
        origin = None
        if programme and source == "products":
            origin = read_course_order_context(conn, request, programme["product_id"], "order_from")
        return page, origin

    caller, user, ((page, origin), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    programme = page["programme"]
    if programme is None:
        raise NotFound()
    active_nav = origin["section"] if origin else source
    today = datetime.datetime.now(UK_TIME).date()
    return render_page(request, "programme_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, programme["name"]),
                       crumbs=programme_crumbs(programme, source, origin, course_entry),
                       sync_overdue=overdue_values(stamp), figures=programme_figures(programme, programme["roster"], today),
                       attendance_by_role=activity.attendance_by_role(programme["roster"]),
                       programme=programme_detail_values(programme, source, origin,
                                                         role_view=request.query_params.get("view") == "roles",
                                                         selected=data.uuid_text_or_none(request.query_params.get("selected")),
                                                         requested_role=request.query_params.get("role"),
                                                         course_entry=course_entry),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]))


def reports_page(request: Request):
    today = datetime.datetime.now(UK_TIME).date()
    period = activity.month_start(today, -11), today

    def read(conn):
        page = with_course_months(conn, data.read_reports_page(conn, period))
        values = reports_values(page["programmes"], page["learners"])
        primary = values["primary_report"]
        # The existing register limit bounds this preview and keeps large rosters on their own page.
        if primary and primary["register"]:
            programme = data.read_programme(conn, primary["programme_id"])
            if programme:
                groups = {}
                for row in programme["roster"]:
                    if row["status"] != "in progress":
                        continue
                    name = recorded_role(row.get("job_title"))
                    group = groups.setdefault(name, {"name": name, "learners": []})
                    group["learners"].append({
                        "name": row["full_name"], "attendance": row["attendance_pct"],
                        "id": str(row["person_id"]),
                        "href": person_href(row["person_id"], {"programme": programme["programme_id"], "roster_view": "roles"}),
                    })
                if sum(len(group["learners"]) for group in groups.values()) == primary["register"][1]:
                    primary["worklist"] = sorted(groups.values(), key=lambda group: (-len(group["learners"]), group["name"].casefold(), group["name"]))
        return page, values

    caller, user, ((page, values), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    return render_page(request, "reports.html",
                       training=training_values(page, today),
                       **signed_in_values(caller, user, page["customer"], "reports", "Reports"),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]),
                       sync_overdue=overdue_values(stamp), figures=reports_figures(values["totals"], page["learners"], values["completion_detail"]),
                       **values)


def reports_figures(totals, learners, completion_detail):
    """Programmes, Enrolments, Completion (with its meter) and Learners, from the totals Reports already shows."""
    by_label = {total["label"]: total for total in totals}
    completion = by_label["Completion"]
    share_value = int(completion["value"]) if completion["unit"] == "%" else None
    return [
        figure("Programmes", by_label["Programmes"]["value"]),
        figure("Enrolments", by_label["Enrolments"]["value"], note="Across programmes"),
        figure("Completion", completion["value"] + completion["unit"],
               meter={"share": share_value, "series": "success", "label": completion_detail}
               if share_value is not None else None, note=None if share_value is not None else "No enrolments"),
        figure("Learners", number_text(learners), note="Enrolled at least once"),
    ]


def contact_page(request: Request):
    from_people = request.query_params.get("from") == "people"
    person_id = data.uuid_text_or_none(request.query_params.get("person")) if from_people else None

    def read(conn):
        page = data.read_contact_page(conn, person_id)
        lineage = read_person_programme_context(conn, request, page["person"], "programme_from")
        return page, lineage

    requested_programme = data.uuid_text_or_none(request.query_params.get("programme")) if person_id else None
    caller, user, ((page, (programme, source, origin)), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read) if requested_programme else (read(conn), None))
    active_nav, crumbs = "overview", [SECTION_CRUMBS["overview"]]
    question_context = None
    if from_people:
        context = people_context(request)
        active_nav, crumbs = "people", people_crumbs(context)
        person = page["person"]
        if person:
            if programme and person["kind"] == "learner":
                question_context = {"programme": programme["name"], "learner": person["full_name"],
                                    **programme_checkpoint(programme),
                                    "completed_on": short_date(programme["completed_on"]) if programme["completed_on"] else None,
                                    "completed_on_long": long_date(programme["completed_on"]) if programme["completed_on"] else None,
                                    "completed_on_iso": programme["completed_on"].isoformat() if programme["completed_on"] else None}
                context = {"programme": programme["programme_id"],
                           **programme_params(source, origin, request.query_params.get("course_entry")),
                           "roster_view": "roles" if request.query_params.get("roster_view") == "roles" else None}
                active_nav = origin["section"] if origin else source
                crumbs = [SECTION_CRUMBS[active_nav]]
            crumbs.append((f"{person_href(person_id, context)}#provider-contact", person["full_name"]))
    contact = contact_values(contact_override() or page["contact"])
    contact_email_href = email_action((contact["email"] or "").strip()) if contact else ""
    draft_body = None
    draft_href = None
    if contact_email_href and question_context:
        reference = question_context["reference"]
        if not data.has_control_characters(reference):
            contact_email_href += "?subject=" + quote("Question about " + reference, safe="")
            draft_lines = [
                "Hello,",
                "",
                "Could you check this learner's completion record?",
                "",
                f"Programme: {' '.join(question_context['programme'].split())}",
                f"Programme reference: {' '.join(reference.split())}",
                f"Learner: {' '.join(question_context['learner'].split())}",
                f"Recorded status: {question_context['status']}",
                f"Recorded completion date: {question_context['completed_on_long'] or 'Not recorded'}",
            ]
            if stamp and stamp["synced_at"]:
                local = uk_time(stamp["synced_at"])
                synced = f"{long_date(local)} {local:%H:%M %Z}"
                draft_lines.append(f"Records last updated: {synced}")
            draft_body = "\n".join(draft_lines + ["", "Thank you"])
            draft_href = contact_email_href + "&body=" + quote(draft_body.replace("\n", "\r\n"), safe="")
    return render_page(request, "contact.html",
                       **signed_in_values(caller, user, page["customer"], active_nav,
                                          contact["name"] if contact else "Point of contact"),
                       crumbs=crumbs, contact=contact, contact_email_href=contact_email_href,
                       question_context=question_context, draft_body=draft_body, draft_href=draft_href,
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]) if question_context and stamp else None)


def who_am_i_page(request: Request):
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        page = data.read_who_am_i_page(conn) if user.customer_id is not None else {"customer": None}
        stamp = data.read_sync_stamp(conn) if user.customer_id is not None else None
    # The section the account menu was opened from stays lit and the help links carry it; opened any other way,
    # no section is lit, because My account belongs to none of them.
    source = request.query_params.get("from")
    if source not in ("overview", "orders", "products", "people", "reports", "admin") or (
            source == "admin" and not user.is_staff):
        source = None
    return render_page(request, "me.html",
                       **signed_in_values(caller, user, page["customer"], source, "My account"),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"])
                       if stamp else None)


PHOTO_MISS_HEADERS = {**NO_STORE, "X-Content-Type-Options": "nosniff"}


def person_photo(request: Request, person_id: str):
    """Serve a customer-scoped directory portrait with the same miss for unknown and inaccessible people."""
    caller = signed_in_caller(request)
    person_uuid = data.uuid_text_or_none(person_id)
    if person_uuid is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        row = conn.execute(
            "SELECT directory_photo, directory_photo_type FROM people WHERE person_id = %s", [person_uuid]
        ).fetchone() if user.customer_id is not None else None
    found = photo.checked_photo(bytes(row["directory_photo"]), row["directory_photo_type"]) if row and row["directory_photo"] else None
    if found is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    return Response(found.body, media_type=found.content_type, headers=PHOTO_MISS_HEADERS)


def my_photo(request: Request):
    """The caller's own Microsoft profile photo, from Graph with their session's delegated token. No parameters: the
    session decides whose photo it is. Any miss is an empty 404 and the page keeps the initial; no database write."""
    signed_in_caller(request)
    if getattr(request.state, "owner_session", False):
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    found = photo.photo_for_session(request.headers, request.cookies)
    if found is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    return Response(found.body, media_type=found.content_type, headers=PHOTO_MISS_HEADERS)


def switch_customer(request: Request, customer_id: str = Form(""), return_to: str = Form("")):
    """Make another of the caller's customers the one their pages show. The form names the customer by ID; the
    database stores the choice on the caller's own user row and refuses any customer they hold no membership
    for. A refusal, of whatever kind, gets the not-found page and an audit row; a switch gets an audit row and
    returns to the same section (Overview, Orders, Courses, People or Reports), or else to Overview."""
    caller = signed_in_caller(request)
    if not is_same_origin(request):
        db.write_audit("switch customer", CROSS_SITE_FORM_REFUSED, route_of(request), caller.tenant_id, caller.object_id)
        raise CrossSiteRequest()
    wanted = data.uuid_text_or_none(customer_id)
    stored = False
    try:
        with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
            if wanted is not None:
                stored = db.store_chosen_customer(conn, user, wanted)
    except psycopg.errors.ForeignKeyViolation:
        stored = False  # the membership went between the check and the update; the database refused the choice
    if not stored:
        db.write_audit("switch customer", SWITCH_REFUSED, route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, customer_id or None)
        raise NotFound()
    db.write_audit("switch customer", "customer switched", route_of(request),
                   caller.tenant_id, caller.object_id, wanted)
    destination = return_to if return_to in SWITCH_RETURNS else "/"
    return RedirectResponse(destination, status_code=303, headers=NO_STORE)


# ---------------------------------------------------------------------------
# Staff pages and actions
# ---------------------------------------------------------------------------

def admin_page(request: Request):
    caller, user = staff_caller(request)
    with db.staff_transaction(user, web_request=True) as conn:
        users = data.read_users_for_staff(conn)
        customers = data.read_customers_for_staff(conn)
        audit = db.read_audit_for_staff(conn)
        report = sync.read_sync_report_for_staff(conn)
    own_customer = next((row for row in customers if row["customer_id"] == user.customer_id), None)
    values = admin_values(users, customers, audit, report)
    figures = [
        figure("Customers", number_text(len(customers)), note="Client organisations in the portal"),
        {**figure("With access", number_text(len(values["members"])), note=members_note(values["members"])), "swap": "figure-members"},
        {**figure("Waiting", number_text(len(values["pending"])), note="Signed in, not yet assigned"), "swap": "figure-pending"},
        {**figure("Changed", number_text(values["sync"]["changed_total"]), note="Records the last update changed"), "swap": "figure-changes"},
    ]
    return render_page(request, "admin.html", **signed_in_values(caller, user, own_customer, "admin", "Admin"),
                       figures=figures,
                       **values)


def members_note(members):
    """The With access figure's note: how many of them are contractors, when any are."""
    contractors = sum(1 for person in members if person["is_contractor"])
    if not contractors:
        return "Linked to one or more customers"
    return "Including " + plural(contractors, "contractor", "contractors")


def audit_rows(request: Request):
    """Staff only: the newest audit rows as JSON, for the admin page to poll. Answers 304 when nothing changed."""
    _caller, user = staff_caller(request)
    with db.staff_transaction(user, web_request=True) as conn:
        audit = db.read_audit_for_staff(conn)
        names = {row["customer_id"]: row["name"] for row in data.read_customers_for_staff(conn)}
    rows = [audit_row_for_screen(row, names) for row in audit[:AUDIT_ROWS_SHOWN]]
    body = json.dumps(rows, separators=(",", ":"))
    etag = '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"'
    headers = dict(NO_STORE, ETag=etag)
    if request.headers.get("if-none-match", "") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def assign_user(request: Request, user_id: str = Form(""), customer_id: str = Form("")):
    """Staff: give a person access to one more customer (from the waiting list, the first one). The grant and its
    audit row commit together."""
    reject_control_ids(user_id, customer_id)
    caller, staff = staff_form_caller(request)
    user_id, customer_id = data.uuid_text_or_none(user_id), data.uuid_text_or_none(customer_id)
    with db.staff_transaction(staff, web_request=True) as conn:
        if not (user_id and customer_id and data.user_exists_for_staff(conn, user_id)
                and data.customer_exists_for_staff(conn, customer_id)):
            raise NotFound()
        granted = db.assign_user_to_customer(conn, user_id, customer_id)
        db.insert_audit(conn, "staff assign", "membership assigned" if granted else "membership already held",
                        route_of(request), caller.tenant_id, caller.object_id, customer_id, user_id)
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def set_access(request: Request, user_id: str = Form(""), customer_id: list[str] = Form([]), kind: str = Form("member")):
    """Staff: make a person's memberships exactly the ticked customers, and mark them a contractor when the
    Contractor box is ticked (an unticked box sends nothing, which reads as a member). Each grant, each removal
    and a change of the mark is its own audit row, committed in the same transaction as the change; an unknown
    person, customer or kind changes nothing and gets the not-found page. The person's user row is locked for the
    whole save (db.lock_user). The mark grants nothing: the ticked customers alone decide what the person sees."""
    reject_control_ids(user_id, kind, *customer_id)
    caller, staff = staff_form_caller(request)
    user_id = data.uuid_text_or_none(user_id)
    wanted = [data.uuid_text_or_none(value) for value in customer_id]
    with db.staff_transaction(staff, web_request=True) as conn:
        if not (user_id and kind in db.USER_KINDS and data.user_exists_for_staff(conn, user_id) and all(wanted)
                and all(data.customer_exists_for_staff(conn, value) for value in wanted)):
            raise NotFound()
        granted, removed = db.set_user_access(conn, user_id, wanted)
        marked = db.set_user_kind(conn, user_id, kind)
        for gained in granted:
            db.insert_audit(conn, "staff assign", "membership assigned", route_of(request),
                            caller.tenant_id, caller.object_id, gained, user_id)
        for lost in removed:
            db.insert_audit(conn, "staff assign", "membership removed", route_of(request),
                            caller.tenant_id, caller.object_id, lost, user_id)
        if marked:
            db.insert_audit(conn, "contractor mark", db.CONTRACTOR_OUTCOMES[kind == "contractor"], route_of(request),
                            caller.tenant_id, caller.object_id, None, user_id)
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def simulate_change(request: Request):
    """Staff: the upstream systems move to snapshot 2. Nothing changes on screen until a sync."""
    _caller, staff = staff_form_caller(request)
    sync.simulate_upstream_change(staff, route_of(request))
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def sync_now(request: Request):
    """Staff: apply the current upstream snapshot now."""
    _caller, staff = staff_form_caller(request)
    sync.sync_now(staff, route_of(request))
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


# ---------------------------------------------------------------------------
# Error and refusal pages
# ---------------------------------------------------------------------------

def show_sign_in_problem(request: Request, problem: identity.IdentityError):
    """The header is missing or unreadable. The reason goes to the log, never to the page."""
    log.warning("sign-in header refused: %s", problem.reason)
    response = render_page(request, "sign_in_problem.html", status=401 if problem.missing else 403,
                           page_title="Sign-in problem")
    if problem.missing:
        response.headers["X-Portal-Authentication"] = "sign-in-required"
    return response


def show_refusal(request: Request, _problem):
    return render_page(request, "refused.html", status=403, page_title="Not available")


def show_not_yet_assigned(request: Request, problem: NotYetAssigned):
    return render_page(request, "not_assigned.html", page_title="Not yet assigned", is_staff=problem.user.is_staff,
                       tenant_id=str(problem.caller.tenant_id), object_id=str(problem.caller.object_id))


def show_not_found(request: Request, _problem):
    """The one not-found page: every missing, malformed or other customer's address, and every staff address asked
    for by anyone who is not staff. For one person it is the same bytes whatever the reason, so nothing can be
    learnt from it. A signed-in person with a customer, and staff, keep their own shell, built only from who is
    asking (not_found_shell, just below); anyone else, and any failure while finding out who
    is asking, gets the page with no shell. The organisation switcher is left out of that shell, because its return
    address would echo the address asked for."""
    return render_page(request, "not_found.html", status=404, page_title="Page not found",
                       **not_found_shell(request))


def not_found_shell(request):
    """The not-found page's shell values: {"user": ...} or {}. Writes nothing (no audit row, no visit) and never
    raises."""
    try:
        caller = None if identity.shim_is_enabled() else owner_auth.session_identity(request.cookies)
        request.state.owner_session = caller is not None
        caller = caller or identity.who_is_calling(request.headers, request.cookies)
        if not identity.tenant_is_allowed(caller.tenant_id):
            return {}
        with db.existing_user_request(caller.tenant_id, caller.object_id) as (conn, user):
            customer = data.read_who_am_i_page(conn)["customer"] if user and user.customer_id is not None else None
        if user is None or (customer is None and not user.is_staff):
            return {}
        return {"user": {**account_values(caller, user, customer), "organisations": []}}
    except Exception:
        return {}


def show_cross_site_refusal(request: Request, _problem):
    log.warning("cross-site form post refused on %s", request.url.path)
    return render_page(request, "cross_site.html", status=403, page_title="Request refused")


def show_learning_data_changing(request: Request, _problem):
    return render_page(request, "error.html", status=503, page_title="Page unavailable")


DATABASE_RETRY_SECONDS = 5


def show_database_unavailable(request: Request, problem: Exception):
    """The database is unreachable, too slow or a lock timed out (psycopg's OperationalError, which the pool's
    timeout and closed errors also are): the designed error page as a 503 that asks the
    browser to try again shortly. The error type goes to the server log only."""
    log.warning("database unavailable on %s: %s", request.url.path, type(problem).__name__)
    retry = {"Retry-After": str(DATABASE_RETRY_SECONDS)}
    try:
        response = render_page(request, "error.html", status=503, page_title="Page unavailable")
    except Exception:
        return bare_error_page(503, retry)
    response.headers.update(retry)
    return response


def bare_error_page(status, extra_headers=None):
    """The error page with no template, for when even the designed page cannot be drawn."""
    headers = {**NO_STORE, **SECURITY_HEADERS, **(extra_headers or {})}
    return HTMLResponse("<!doctype html><html lang=\"en-GB\"><head><meta charset=\"utf-8\"><title>Page unavailable"
                        "</title></head><body><h1>Page unavailable</h1><p>" + PRODUCT_NAME + " could not finish this "
                        "request. Try again in a moment.</p></body></html>", status_code=status, headers=headers)


def generic_server_error(request: Request, problem: Exception):
    """Any crash: the designed error page with no detail. The error type goes to the server log only.
    If even that page cannot be drawn, a bare page with the same words."""
    log.error("unhandled error on %s: %s", request.url.path, type(problem).__name__)
    try:
        response = render_page(request, "error.html", status=500, page_title="Page unavailable")
    except Exception:
        return bare_error_page(500)
    # The server's own error layer sits outside the middleware, so this page gets the security headers here.
    response.headers.update(SECURITY_HEADERS)
    return response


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


# Seconds to wait before trying again while no sync has yet finished since the app started (a database that was
# not up yet, or another copy still running one, for instance). The last delay repeats. After the first success the timer keeps to 30 minutes.
FIRST_SYNC_RETRY_SECONDS = (5, 15, 30, 60, 120, 300)


def sync_every_half_hour(stop):
    """Sync once at start, then every 30 minutes. Until the first success a failed run is tried again after a short
    wait. The advisory lock in app/sync.py makes a second copy wait its turn."""
    failures = 0
    synced_once = False
    while True:
        wait = SYNC_INTERVAL_SECONDS
        try:
            result = sync.run_scheduled_sync()
            log.info("scheduled sync: %s", sync.summarise(result))
            # "already running" means another copy holds the lock, not that a sync has finished.
            synced_once = synced_once or result["status"] == "done"
        except Exception as problem:
            log.error("scheduled sync failed: %s", type(problem).__name__)
        if not synced_once:
            wait = FIRST_SYNC_RETRY_SECONDS[min(failures, len(FIRST_SYNC_RETRY_SECONDS) - 1)]
            failures += 1
        if stop.wait(wait):
            return


app = create_app()
