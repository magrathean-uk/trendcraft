# What it is for: the exceptions a request can end with and the page that answers each one: sign-in problem, refused tenant, not yet assigned, not found, cross-site form, changing data, database down, server error.
# What uses it: the sign-in gate in app/web/gate.py and the route modules raise them; create_app in app/main.py registers the handlers.
# What would break without it: a refused, unassigned or failed request would end as a bare error with no explanation, or one that leaks detail.

import logging

from fastapi import Request
from fastapi.responses import HTMLResponse

from app import db, identity, owner_auth, queries
from app.web.middleware import SECURITY_HEADERS
from app.web.render import NO_STORE, PRODUCT_NAME, account_values, render_page

log = logging.getLogger("portal")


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


def show_sign_in_problem(request: Request, problem: identity.IdentityError):
    """The header is missing or unreadable. The reason goes to the log, never to the page."""
    log.warning("sign-in header refused: %s", problem.reason)
    response = render_page(request, "system/sign_in_problem.html", status=401 if problem.missing else 403,
                           page_title="Sign-in problem")
    if problem.missing:
        response.headers["X-Portal-Authentication"] = "sign-in-required"
    return response


def show_refusal(request: Request, _problem):
    return render_page(request, "system/refused.html", status=403, page_title="Not available")


def show_not_yet_assigned(request: Request, problem: NotYetAssigned):
    return render_page(request, "system/not_assigned.html", page_title="Not yet assigned", is_staff=problem.user.is_staff,
                       tenant_id=str(problem.caller.tenant_id), object_id=str(problem.caller.object_id))


def show_not_found(request: Request, _problem):
    """The one not-found page: every missing, malformed or other customer's address, and every staff address asked
    for by anyone who is not staff. For one person it is the same bytes whatever the reason, so nothing can be
    learnt from it. A signed-in person with a customer, and staff, keep their own shell, built only from who is
    asking (not_found_shell, just below); anyone else, and any failure while finding out who
    is asking, gets the page with no shell. The organisation switcher is left out of that shell, because its return
    address would echo the address asked for."""
    return render_page(request, "system/not_found.html", status=404, page_title="Page not found",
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
            customer = queries.read_who_am_i_page(conn)["customer"] if user and not user.disabled and user.customer_id is not None else None
        if user is None or user.disabled or (customer is None and not user.is_staff):
            return {}
        return {"user": {**account_values(caller, user, customer), "organisations": []}}
    except Exception:
        return {}


def show_cross_site_refusal(request: Request, _problem):
    log.warning("cross-site form post refused on %s", request.url.path)
    return render_page(request, "system/cross_site.html", status=403, page_title="Request refused")


def show_learning_data_changing(request: Request, _problem):
    return render_page(request, "system/error.html", status=503, page_title="Page unavailable")


DATABASE_RETRY_SECONDS = 5


def show_database_unavailable(request: Request, problem: Exception):
    """The database is unreachable, too slow or a lock timed out (psycopg's OperationalError, which the pool's
    timeout and closed errors also are): the designed error page as a 503 that asks the
    browser to try again shortly. The error type goes to the server log only."""
    log.warning("database unavailable on %s: %s", request.url.path, type(problem).__name__)
    retry = {"Retry-After": str(DATABASE_RETRY_SECONDS)}
    try:
        response = render_page(request, "system/error.html", status=503, page_title="Page unavailable")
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
        response = render_page(request, "system/error.html", status=500, page_title="Page unavailable")
    except Exception:
        return bare_error_page(500)
    # The server's own error layer sits outside the middleware, so this page gets the security headers here.
    response.headers.update(SECURITY_HEADERS)
    return response
