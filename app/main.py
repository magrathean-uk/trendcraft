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
import datetime
import hashlib
import html
import json
import logging
import os
import sys
import threading
import zoneinfo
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
DELETION_DAY = datetime.date(2026, 12, 31)  # everything stored is deleted by this date (shown on /privacy)
PLATFORM_SIGN_OUT = "/.auth/logout?post_logout_redirect_uri=/signed-out"
STAFF_ACCESS_REFUSED = "staff access refused"
CROSS_SITE_FORM_REFUSED = "cross-site form refused"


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


class PortalStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        if scope["path"].endswith("/"):
            raise StarletteHTTPException(404)
        return await super().get_response(path, scope)


# ---------------------------------------------------------------------------
# Building the app
# ---------------------------------------------------------------------------

def create_app():
    """Build the portal after checking the local identity setting and host."""
    identity.refuse_to_start_if_shim_is_unsafe()
    if experiment_mode_is_on():
        return create_experiment_app()
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=run_sync_timer_while_app_runs)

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
        web.mount("/static", PortalStaticFiles(directory=str(STATIC_DIR)), name="static")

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
# display values. Everything a template shows is formatted here first (dates as
# dd/MM/yy, pounds, tabular numbers, IDs shortened), so templates only lay it out.
# ---------------------------------------------------------------------------

UK_TIME = zoneinfo.ZoneInfo("Europe/London")
THEMES = ("light", "dark", "system")
ENVIRONMENT_NAMES = {"local": "Local", "test": "Test", "prod": "Production"}
AUDIT_ROWS_SHOWN = 12


def render_page(request, template, status=200, **values):
    """Every HTML page goes through here: the template, the shell values, and no caching."""
    values.update(shell_values(request))
    return TEMPLATES.TemplateResponse(request, template, values, status_code=status, headers=NO_STORE)


def shell_values(request):
    """What the shell around every page needs: the theme and the footer. Nothing here depends on who is asking."""
    shim_users = list(identity.local_users()) if identity.shim_is_enabled() else []
    theme = request.cookies.get("theme", "system")
    return {"theme": theme if theme in THEMES else "system",
            "environment_name": ENVIRONMENT_NAMES.get(environment_name(), environment_name().title()),
            "app_version": app_version(),
            "sign_out_url": "/signed-out" if shim_users else PLATFORM_SIGN_OUT, "shim_users": shim_users}


def signed_in_values(caller, user, customer, active_nav, page_title):
    """The shell values for a signed-in person: which tab is lit, the page title and the account panel."""
    return {"page_title": page_title, "active_nav": active_nav, "user": account_values(caller, user, customer)}


def account_values(caller, user, customer):
    """The account panel ("who am I"): first name, tenant and object ID shortened, customer and role."""
    first_name = caller.first_name or ""
    return {"first_name": first_name, "initial": first_name[:1].upper(),
            "customer_name": customer["name"] if customer else "Not assigned",
            "tenant_label": tenant_text(caller.tenant_id), "object_id_short": masked(caller.object_id),
            "role_label": role_of(user).capitalize(), "is_staff": user.is_staff}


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


# ---------- formatting values for screens ----------

def describe_age(seconds):
    """"12 minutes ago" and so on, for the "Updated" stamp. app.js uses the same wording as it ages."""
    if seconds is None:
        return "never"
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def masked(value):
    """An ID shortened to its first and last four characters, 7c1e…a04b. Short text is shown as it is."""
    text = str(value or "")
    return text if len(text) <= 12 else text[:4] + "…" + text[-4:]


def tenant_text(value):
    """A tenant is shown by its last four characters only, …3c50."""
    return "…" + str(value)[-4:] if value else "-"


def pounds_text(pence):
    """Pounds without the sign, which templates draw smaller: 2,426 or 2,426.50."""
    whole, part = divmod(int(pence or 0), 100)
    return f"{whole:,}" if part == 0 else f"{whole:,}.{part:02d}"


def number_text(value):
    return "-" if value is None else f"{int(value):,}"


def short_date(value):
    """dd/MM/yy."""
    return value.strftime("%d/%m/%y") if value else "-"


def uk_time(value):
    return value.astimezone(UK_TIME)


def short_date_time(value):
    return uk_time(value).strftime("%d/%m/%y\u00a0%H:%M") if value else "-"  # no break between date and time


def time_or_date_text(value):
    """"14:05" for today (UK time), otherwise "24/11/26 14:05"."""
    local = uk_time(value)
    if local.date() == datetime.datetime.now(UK_TIME).date():
        return local.strftime("%H:%M")
    return local.strftime("%d/%m/%y\u00a0%H:%M")


def updated_values(synced_at, age_seconds):
    """The "Updated 14:05 · 12 minutes ago" stamp, or None before the first sync."""
    if synced_at is None:
        return None
    return {"iso": synced_at.isoformat(timespec="seconds"), "time_text": time_or_date_text(synced_at),
            "age_text": describe_age(age_seconds)}


def day_part():
    hour = datetime.datetime.now(UK_TIME).hour
    if hour < 12:
        return "morning"
    return "afternoon" if hour < 18 else "evening"


def plural(count, one, many):
    return f"{count:,} {one if count == 1 else many}"


# ---------- page by page ----------

OVERVIEW_TILES = (
    # label, metric, unit, icon, page that explains it
    ("Orders", "orders", "", "receipt-text", "/orders"),
    ("Open Orders", "open_orders", "", "clock", "/orders"),
    ("Learners", "learners", "", "users-round", "/people"),
    ("Programmes", "programmes", "", "graduation-cap", "/reports"),
    ("Completion", "completion_pct", "%", "circle-check", "/reports"),
    ("Attendance", "attendance_pct", "%", "user-check", "/reports"),
)


def overview_tiles(metrics):
    tiles = []
    for label, key, unit, icon, href in OVERVIEW_TILES:
        value = metrics[key]
        tiles.append({"label": label, "value": number_text(value), "unit": unit if value is not None else "",
                      "icon": icon, "href": href})
    return tiles


def contact_values(contact):
    """The point of contact as the Overview card and the contact page show it, or None."""
    if not contact or not contact["full_name"]:
        return None
    phone = contact["phone"] or ""
    return {"name": contact["full_name"], "initial": contact["full_name"][:1].upper(), "role": contact["job_title"],
            "email": contact["email"], "phone": phone, "phone_href": "tel:" + "".join(c for c in phone if c.isdigit()),
            "href": "/contact"}


ORDER_LOOK = {
    # status: label, tone, icon
    "confirmed": ("Confirmed", "accent", "calendar-clock"),
    "delivered": ("Delivered", "accent", "package-check"),
    "invoiced": ("Invoiced", "warning", "receipt-text"),
    "paid": ("Paid", "success", "circle-check"),
    "cancelled": ("Cancelled", "neutral", "circle-x"),
}


def order_look(status):
    label, tone, icon = ORDER_LOOK.get(status, (status.capitalize(), "neutral", "receipt-text"))
    return {"status": label, "tone": tone, "icon": icon}


def order_row(order):
    return {"href": f"/orders/{order['order_id']}", "title": order["reference"],
            "meta": [short_date(order["ordered_on"]), order["purchase_order"], plural(order["lines"], "line", "lines")],
            "amount": pounds_text(order["total_pence"]), **order_look(order["status"])}


def orders_values(orders):
    open_rows = [order_row(o) for o in orders if o["status"] in data.OPEN_ORDER_STATUSES]
    closed_rows = [order_row(o) for o in orders if o["status"] not in data.OPEN_ORDER_STATUSES]
    total = sum(o["total_pence"] for o in orders)
    summary = f"{plural(len(orders), 'order', 'orders')} · £{pounds_text(total)}" if orders else None
    return {"summary": summary, "sections": [{"title": "Open", "orders": open_rows},
                                             {"title": "Closed", "orders": closed_rows}]}


def order_detail_values(order):
    look = order_look(order["status"])
    lines = [{"title": line["product_name"],
              "meta": [line["product_reference"], f"{line['quantity']:,} at £{pounds_text(line['unit_price_pence'])}"],
              "amount": pounds_text(line["line_pence"])} for line in order["lines"]]
    return {"title": order["reference"], **look, "purchase_order": order["purchase_order"],
            "quantity": number_text(sum(line["quantity"] for line in order["lines"])),
            "amount": pounds_text(order["total_pence"]), "date_text": short_date(order["ordered_on"]),
            "lines": lines}


def product_rows(products):
    return [{"title": p["name"], "meta": [p["reference"], p["format"]], "amount": pounds_text(p["price_pence"])}
            for p in products]


def person_rows(people):
    rows = []
    for p in people:
        local, _, domain = (p["email"] or "").partition("@")
        rows.append({"name": p["full_name"], "initial": p["full_name"][:1].upper(), "job_title": p["job_title"],
                     "email_local": local, "email_domain": domain, "reference": p["reference"]})
    return rows


def programme_state(programme, today):
    """Running, finished or not started yet, from the programme's dates and today's date."""
    if programme["starts_on"] and programme["starts_on"] > today:
        return {"label": "Starts " + short_date(programme["starts_on"]), "tone": "neutral"}
    if programme["ends_on"] and programme["ends_on"] < today:
        return {"label": "Finished", "tone": "success"}
    return {"label": "Running", "tone": "accent"}


def share(part, whole):
    """part as a percentage of whole, rounded to one decimal, for chart widths."""
    return round(100 * part / whole, 1) if whole else 0


def reports_values(programmes, learners):
    """Everything Reports shows: totals, the two charts (already measured, in percent) and the programme rows."""
    today = datetime.datetime.now(UK_TIME).date()
    rows = []
    for index, g in enumerate(programmes):
        enrolled = g["enrolled"] or 0
        rows.append({
            "name": g["name"], "reference": g["reference"],
            "dates_text": f"{short_date(g['starts_on'])}\u00a0to\u00a0{short_date(g['ends_on'])}",  # never breaks
            "enrolled": number_text(enrolled), "completed": number_text(g["completed"]),
            "learners_text": plural(enrolled, "learner", "learners"),
            "attendance": None if g["attendance_pct"] is None else int(g["attendance_pct"]),
            "score": None if g["average_score"] is None else int(g["average_score"]),
            "completed_share": share(g["completed"], enrolled), "in_progress_share": share(g["in_progress"], enrolled),
            "withdrawn_share": share(g["withdrawn"], enrolled),
            "completion_text": f"{g['completed']:,} of {enrolled:,}",
            "in_progress": number_text(g["in_progress"]), "withdrawn": number_text(g["withdrawn"]),
            "state": programme_state(g, today), "index": index,
        })
    enrolled = sum(g["enrolled"] or 0 for g in programmes)
    completed = sum(g["completed"] or 0 for g in programmes)
    totals = [{"label": "Programmes", "value": number_text(len(programmes)), "unit": ""},
              {"label": "Enrolments", "value": number_text(enrolled), "unit": ""},
              {"label": "Completion", "value": number_text(round(100 * completed / enrolled)) if enrolled else "-",
               "unit": "%" if enrolled else ""}]
    return {"programmes": rows, "totals": totals, "scale": [100, 75, 50, 25, 0],
            "summary": plural(learners, "learner", "learners") if programmes else None}


# ---------- the staff page ----------

AUDIT_LOOK = {
    # event: label, icon, tone
    "refused tenant": ("Tenant Refused", "shield-x", "danger"),
    "unassigned visit": ("Unassigned Visit", "user-round-x", "warning"),
    "detail not found": ("Detail Not Found", "search-x", "accent"),
    "staff assign": ("Membership Change", "user-check", "success"),
    "simulate change": ("Upstream Change", "git-compare-arrows", "accent"),
    "sync": ("Sync", "refresh-cw", "accent"),
}
AUDIT_OUTCOME_LOOK = {
    STAFF_ACCESS_REFUSED: ("Staff Access Refused", "shield-x", "danger"),
    CROSS_SITE_FORM_REFUSED: ("Cross-Site Form Refused", "shield-x", "danger"),
    "no membership to remove": ("Membership Unchanged", "user-round-x", "neutral"),
}
CLASSIFICATION_TONES = {"another customer's record": "danger", "unknown ID": "warning", "own record": "neutral"}


def audit_row_for_screen(row, customer_names):
    """One audit row as the staff page shows it, IDs shortened. Used by the page and by the live list."""
    look = AUDIT_LOOK.get(row["event"], (row["event"].capitalize(), "shield", "neutral"))
    label, icon, tone = AUDIT_OUTCOME_LOOK.get(row["outcome"], look)
    classification = row.get("classification") or ""
    at = uk_time(row["at"])
    customer = customer_names.get(row["customer_id"]) or masked(row["customer_id"])
    # Labels are tied to their values with a no-break space, so a wrap never leaves "Tenant" alone on a line.
    where = ["Page\u00a0" + row["route"] if row["route"].startswith("/") else first_upper(row["route"])]
    if row["target_id"]:
        target = data.uuid_text_or_none(row["target_id"])
        where.append("ID\u00a0" + (masked(target) if target else "hidden"))
    who = []
    if row["tenant_id"]:
        who.append("Tenant\u00a0" + tenant_text(row["tenant_id"]))
    if row["object_id"]:
        who.append("Object\u00a0" + masked(row["object_id"]))
    if row["customer_id"]:
        who.append(customer)
    return {"key": str(row["audit_id"]), "event": label, "icon": icon, "tone": tone,
            "outcome": first_upper(row["outcome"]), "time_text": at.strftime("%H:%M"),
            "date_text": at.strftime("%d/%m/%y"), "where_parts": where, "who_parts": who,
            "classification": first_upper(classification),
            "classification_tone": CLASSIFICATION_TONES.get(classification, "neutral")}


def user_row(row):
    return {"key": str(row["user_id"]), "user_id": str(row["user_id"]), "title": masked(row["object_id"]),
            "tenant": tenant_text(row["tenant_id"]), "first_seen": short_date_time(row["first_seen"]),
            "last_seen": short_date_time(row["last_seen"]), "customer": row["customer_name"] or "",
            "is_staff": row["is_staff"]}


def sync_values(report):
    """The sync card: snapshots, the stamp, per-table counts and the list of changes from the last sync."""
    counts = []
    for table, count in sorted((report["counts"] or {}).items()):
        parts = [f"{count[kind]:,}\u00a0{word}" for kind, word in  # "1 new, 1 changed" breaks only after the comma
                 (("inserted", "new"), ("updated", "changed"), ("deleted", "removed")) if count.get(kind)]
        counts.append({"key": table, "label": table.replace("_", " ").title(), "total": number_text(count.get("total")),
                       "changes_text": ", ".join(parts) or "No change", "changed": bool(parts)})
    age = None
    if report["synced_at"] is not None:
        age = int((datetime.datetime.now(datetime.timezone.utc) - report["synced_at"]).total_seconds())
    pending = report["upstream_snapshot"] != report["applied_snapshot"]
    return {"upstream": f"Snapshot {report['upstream_snapshot']}",
            "applied": f"Snapshot {report['applied_snapshot']}" if report["applied_snapshot"] else "None",
            "pending": pending, "updated": updated_values(report["synced_at"], age), "counts": counts,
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
    "completed_on": "Completed On", "attendance_pct": "Attendance", "purchase_order": "Purchase Order",
    "ordered_on": "Ordered", "starts_on": "Starts", "ends_on": "Ends", "job_title": "Job Title", "full_name": "Name",
    "price_pence": "Price", "unit_price_pence": "Unit Price", "client_since": "Client Since",
}
# Enrolment states as the Reports legend writes them.
COMPLETION_LABELS = {"completed": "Completed", "in progress": "In Progress", "withdrawn": "Withdrawn"}


def first_upper(text):
    """Capital first letter, the rest untouched (so references such as SO-UEMPW3 keep their case)."""
    return text[:1].upper() + text[1:]


def change_value(table, field, text):
    """A value from the list of changes as the other pages show it: nothing as "-", statuses with the labels
    Orders and Reports use, pounds with the sign, ISO dates as dd/MM/yy."""
    if text in (None, "", "None"):
        return "-"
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
    return {"pending": [user_row(row) for row in users if row["customer_id"] is None],
            "members": [user_row(row) for row in users if row["customer_id"] is not None],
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
    return render_page(request, "privacy.html", page_title="Privacy", deletion_date=short_date(DELETION_DAY))


def how_it_works_page(request: Request):
    return render_page(request, "how_it_works.html", page_title="How It Works")


def signed_out_page(request: Request):
    return render_page(request, "signed_out.html", page_title="Portal Sign-Out")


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
    next_session = os.environ.get("PORTAL_NEXT_SESSION", "").strip()
    return render_page(
        request, "overview.html", **signed_in_values(caller, user, page["customer"], "overview", "Overview"),
        day_part=day_part(), updated=updated_values(page["stamp"]["synced_at"], page["stamp"]["age_seconds"]),
        tiles=overview_tiles(page["metrics"]), recent_orders=[order_row(o) for o in page["recent_orders"]],
        contact=contact_values(contact_override() or page["contact"]),
        next_session={"title": next_session} if next_session else None)


def orders_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_orders_page)
    return render_page(request, "orders.html", **signed_in_values(caller, user, page["customer"], "orders", "Orders"),
                       **orders_values(page["orders"]))


def order_page(request: Request, order_id: str):
    """One order. A malformed ID, a missing ID and another customer's ID all give the same not-found page."""
    reject_control_ids(order_id)
    wanted = data.uuid_text_or_none(order_id)
    caller, user, page = run_customer_request(request, lambda conn: data.read_order_page(conn, wanted))
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    order = order_detail_values(page["order"])
    return render_page(request, "order_detail.html",
                       **signed_in_values(caller, user, page["customer"], "orders", order["title"]),
                       back_href="/orders", order=order)


def products_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_products_page)
    products = page["products"]
    return render_page(request, "products.html",
                       **signed_in_values(caller, user, page["customer"], "products", "Products"),
                       products=product_rows(products),
                       summary=plural(len(products), "product", "products") if products else None)


def people_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_people_page)
    return render_page(request, "people.html", **signed_in_values(caller, user, page["customer"], "people", "People"),
                       sections=[{"title": "Contacts", "key": "contacts", "people": person_rows(page["contacts"])},
                                 {"title": "Learners", "key": "learners", "people": person_rows(page["learners"])}])


def reports_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_reports_page)
    return render_page(request, "reports.html",
                       **signed_in_values(caller, user, page["customer"], "reports", "Reports"),
                       **reports_values(page["programmes"], page["learners"]))


def contact_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_contact_page)
    return render_page(request, "contact.html",
                       **signed_in_values(caller, user, page["customer"], "overview", "Point of Contact"),
                       back_href="/", contact=contact_values(contact_override() or page["contact"]))


def who_am_i_page(request: Request):
    caller, user, page = run_customer_request(request, data.read_who_am_i_page)
    return render_page(request, "me.html", **signed_in_values(caller, user, page["customer"], "overview", "Who Am I"),
                       back_href="/")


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
    own_customer = next((row for row in customers if row["customer_id"] == user.customer_id), None)
    return render_page(request, "admin.html", **signed_in_values(caller, user, own_customer, "admin", "Admin"),
                       **admin_values(users, customers, audit, report))


def audit_rows(request: Request):
    """Staff only: the newest audit rows as JSON, for the admin page to poll. Answers 304 when nothing changed."""
    _caller, user = staff_caller(request)
    with db.staff_transaction(user) as conn:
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
    """Staff: give a pending user access to one customer."""
    reject_control_ids(user_id, customer_id)
    caller, staff = staff_form_caller(request)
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
    reject_control_ids(user_id)
    caller, staff = staff_form_caller(request)
    user_id = data.uuid_text_or_none(user_id)
    if user_id is None:
        raise NotFound()
    with db.staff_transaction(staff) as conn:
        customer_id = db.remove_membership(conn, user_id)
    outcome = "membership removed" if customer_id is not None else "no membership to remove"
    db.write_audit("staff assign", outcome, route_of(request),
                   caller.tenant_id, caller.object_id, customer_id, user_id)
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
    return render_page(request, "sign_in_problem.html", status=401 if problem.missing else 403,
                       page_title="Sign-In Problem")


def show_refusal(request: Request, _problem):
    return render_page(request, "refused.html", status=403, page_title="Not Available")


def show_not_yet_assigned(request: Request, problem: NotYetAssigned):
    return render_page(request, "not_assigned.html", page_title="Not Yet Assigned", is_staff=problem.user.is_staff,
                       tenant=tenant_text(problem.caller.tenant_id), object_id=masked(problem.caller.object_id))


def show_not_found(request: Request, _problem):
    """The one not-found page. The same bytes whatever the reason, so nothing can be learnt from it."""
    return render_page(request, "not_found.html", status=404, page_title="Page Not Found")


def show_cross_site_refusal(request: Request, _problem):
    log.warning("cross-site form post refused on %s", request.url.path)
    return render_page(request, "cross_site.html", status=403, page_title="Request Refused")


def generic_server_error(request: Request, problem: Exception):
    """Any crash: the designed error page with no detail. The error type goes to the server log only.
    If even that page cannot be drawn, a bare page with the same words."""
    log.error("unhandled error on %s: %s", request.url.path, type(problem).__name__)
    try:
        return render_page(request, "error.html", status=500, page_title="Page Unavailable")
    except Exception:
        return HTMLResponse("<!doctype html><html lang=\"en-GB\"><head><meta charset=\"utf-8\"><title>Page Unavailable"
                            "</title></head><body><h1>Page Unavailable</h1><p>The portal could not finish this "
                            "request, so try again in a moment.</p></body></html>", status_code=500, headers=NO_STORE)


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
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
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
