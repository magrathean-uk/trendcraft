# What it is for: builds the web application: the route table, the request wrappers and the error handlers; `app = create_app()` is what the server runs.
# What uses it: gunicorn on Azure (app.main:app), `uvicorn app.main:app` on the Mac, and the route and request-flow tests.
# What would break without it: nothing would answer web requests, because every route and error handler is registered here.

import psycopg
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import identity, profile_photo
from app.paths import STATIC_DIR
from app.sync_timer import run_sync_timer_while_app_runs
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
from app.web.middleware import FormBodyLimit, PortalStaticFiles, SecurityHeaders, stylesheet_bundle_route
from app.web.stylesheets import BUNDLES
from app.web.routes.account import my_photo, switch_customer, who_am_i_page
from app.web.routes.admin import (admin_page, admin_user_page, operations_page, set_account_state,
                                  assign_user, audit_rows, set_access, simulate_change, sync_now)
from app.web.routes.contact import contact_page
from app.web.routes.health import healthz
from app.web.routes.orders import order_document, order_page, orders_page
from app.web.routes.overview import overview_page
from app.web.routes.people import people_page, person_page, person_photo
from app.web.routes.products import product_page, products_page
from app.web.routes.programmes import programme_page
from app.web.routes.public import (
    faq_page,
    favicon,
    owner_sign_in,
    owner_sign_in_page,
    privacy_page,
    robots_txt,
    signed_out_page,
    switch_local_user,
)
from app.web.routes.reports import reports_page


def create_app():
    """Build the portal after checking the local identity setting and host."""
    identity.refuse_to_start_if_shim_is_unsafe()
    profile_photo.refuse_to_start_if_local_photos_are_unsafe()
    web = FastAPI(debug=False, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=run_sync_timer_while_app_runs)
    web.add_middleware(FormBodyLimit)
    # Added after the form limit, so it wraps it and sees every response, including the 413 above.
    web.add_middleware(SecurityHeaders)

    # Public: no sign-in needed. The health check reads the database; the help pages read it only to show a signed-in visitor their own navigation.
    web.add_api_route("/healthz", healthz, methods=["GET"])
    web.add_api_route("/healthz/", healthz, methods=["GET"])
    web.add_api_route("/privacy", privacy_page, methods=["GET"])
    web.add_api_route("/faq", faq_page, methods=["GET"])
    # The FAQ's earlier address, kept so old links still work.
    web.add_api_route("/how-it-works", faq_page, methods=["GET"])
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
    web.add_api_route("/admin/operations", operations_page, methods=["GET"])
    web.add_api_route("/admin/users/{user_id}", admin_user_page, methods=["GET"])
    web.add_api_route("/admin/state", set_account_state, methods=["POST"])
    web.add_api_route("/admin/audit-rows", audit_rows, methods=["GET"])
    web.add_api_route("/admin/assign", assign_user, methods=["POST"])
    web.add_api_route("/admin/access", set_access, methods=["POST"])
    web.add_api_route("/admin/simulate-change", simulate_change, methods=["POST"])
    web.add_api_route("/admin/sync", sync_now, methods=["POST"])

    if identity.shim_is_enabled():
        web.add_api_route("/local/switch/{label}", switch_local_user, methods=["GET"])
    if STATIC_DIR.is_dir():
        # The stylesheet bundles come first: the mount below would otherwise answer /static/* itself.
        for bundle in BUNDLES:
            web.add_api_route(f"/static/{bundle}", stylesheet_bundle_route(bundle), methods=["GET", "HEAD"], include_in_schema=False)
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


app = create_app()
