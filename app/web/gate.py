# What it is for: the sign-in gate and the request transaction: who is calling, the one customer a request may see, the staff and same-origin checks, and the audit outcomes a refusal writes.
# What uses it: every customer and staff route in app/web/routes, and the error pages in app/web/errors.py.
# What would break without it: nothing would decide which customer's data a person may see, and staff pages and forms would be open to anyone.

from urllib.parse import urlsplit

from app import db, identity, owner_auth, queries
from app.web.errors import CrossSiteRequest, LearningDataChanging, NotFound, NotYetAssigned, TenantRefused

# How a customer page is served (see run_customer_request below):
#   1. Read who is calling from the platform's sign-in header (or the local shim when ENV=local).
#   2. A tenant not on the allow-list gets the refusal page (403) and an audit row.
#   3. One database transaction records the visit, reads the caller's memberships and, if there are any,
#      sets one customer for that transaction (the choice stored on their own user row, or the earliest
#      membership); the page's queries run inside it.
#   4. No membership: the "signed in, not yet assigned" page and an audit row. Nothing else is reachable.
#   5. Audit rows are written only after the transaction has ended, so a rolled-back request keeps them.

STAFF_ACCESS_REFUSED = "staff access refused"
SWITCH_REFUSED = "switch refused"


CROSS_SITE_FORM_REFUSED = "cross-site form refused"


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
        before = queries.read_sync_stamp(conn)
        page = read_page(conn)
        after = queries.read_sync_stamp(conn)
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
    if not origin or any(ch.isspace() for ch in origin) or queries.has_control_characters(origin):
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
    if any(queries.has_control_characters(value) for value in values):
        raise NotFound()
