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

import logging
import sys
import threading
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import db, identity, photo, sync
from app.paths import STATIC_DIR
from app.web.errors import (
    CrossSiteRequest,
    LearningDataChanging,
    NotFound,
    NotYetAssigned,
    TenantRefused,
    generic_server_error,
    show_cross_site_refusal,
    show_database_unavailable,
    show_learning_data_changing,
    show_not_found,
    show_not_yet_assigned,
    show_refusal,
    show_sign_in_problem,
)
from app.web.middleware import FormBodyLimit, PortalStaticFiles, SecurityHeaders
from app.web.routes.account import my_photo, switch_customer, who_am_i_page
from app.web.routes.admin import admin_page, assign_user, audit_rows, set_access, simulate_change, sync_now
from app.web.routes.contact import contact_page
from app.web.routes.health import healthz
from app.web.routes.orders import order_document, order_page, orders_page
from app.web.routes.overview import overview_page
from app.web.routes.people import people_page, person_page, person_photo
from app.web.routes.products import product_page, products_page
from app.web.routes.programmes import programme_page
from app.web.routes.public import (
    favicon,
    how_it_works_page,
    owner_sign_in,
    owner_sign_in_page,
    privacy_page,
    robots_txt,
    signed_out_page,
    switch_local_user,
)
from app.web.routes.reports import reports_page

log = logging.getLogger("portal")

SYNC_INTERVAL_SECONDS = 30 * 60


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


# ---------------------------------------------------------------------------
# The sign-in gate and the request transaction
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Rendering. Every page goes through render_page with a template name and plain
# display values. Everything a template shows is formatted here first (dates, from app/dates.py, as
# "15 Nov 2026", pounds, numbers, labels in sentence case), so templates only lay it out.
# Identifiers are passed whole; templates show them whole and let them wrap.
# ---------------------------------------------------------------------------


# ---------- formatting values for screens ----------


# ---------- page by page ----------


# ---------- course colours ----------


# ---------- the staff page ----------


# ---------------------------------------------------------------------------
# Public routes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Customer pages
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Staff pages and actions
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Error and refusal pages
# ---------------------------------------------------------------------------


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
