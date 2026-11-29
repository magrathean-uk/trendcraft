# What it is for: the My account page, the caller's own profile photo and the switch between customers for a person who belongs to more than one.
# What uses it: the route table in app/main.py and the organisation switcher in every signed-in page.
# What would break without it: no one could see their own details or move between their customers.

import hmac

import psycopg
from fastapi import Form, Request
from fastapi.responses import RedirectResponse, Response

from app import db, profile_photo, queries
from app.web.errors import CrossSiteRequest, NotFound
from app.web.formatting import updated_values
from app.web.gate import CROSS_SITE_FORM_REFUSED, SWITCH_REFUSED, is_same_origin, route_of, signed_in_caller
from app.web.render import NO_STORE, OWN_PHOTO_HEADERS, PHOTO_MISS_HEADERS, render_page, signed_in_values

# The pages a switch may return to, as themselves; any other page returns to Overview.
SWITCH_RETURNS = ("/", "/orders", "/products", "/people", "/reports")


def who_am_i_page(request: Request):
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        page = queries.read_who_am_i_page(conn) if user.customer_id is not None else {"customer": None}
        stamp = queries.read_sync_stamp(conn) if user.customer_id is not None else None
    # The section the account menu was opened from stays lit and the help links carry it; opened any other way,
    # no section is lit, because My account belongs to none of them.
    source = request.query_params.get("from")
    if source not in ("overview", "orders", "products", "people", "reports", "admin") or (
            source == "admin" and not user.is_staff):
        source = None
    return render_page(request, "pages/account.html",
                       **signed_in_values(caller, user, page["customer"], source, "My account"),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"])
                       if stamp else None)


def my_photo(request: Request):
    """The session decides whose photo to return. Its own tagged address may be cached privately, while the bare
    address returns the same photo without caching. A miss gives an empty 404 and the page shows the initial."""
    caller = signed_in_caller(request)
    with db.customer_request(caller.tenant_id, caller.object_id):
        pass
    if getattr(request.state, "owner_session", False):
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    tag = request.query_params.get("s")
    if tag is not None:
        expected = profile_photo.photo_session_tag(request.headers, request.cookies)
        if expected is None or not hmac.compare_digest(tag.encode(), expected.encode()):
            return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    found = profile_photo.photo_for_session(request.headers, request.cookies)
    if found is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    return Response(found.body, media_type=found.content_type,
                    headers=OWN_PHOTO_HEADERS if tag is not None else PHOTO_MISS_HEADERS)


def switch_customer(request: Request, customer_id: str = Form(""), return_to: str = Form("")):
    """Make another of the caller's customers the one their pages show. The form names the customer by ID; the
    database stores the choice on the caller's own user row and refuses any customer they hold no membership
    for. A refusal, of whatever kind, gets the not-found page and an audit row; a switch gets an audit row and
    returns to the same section (Overview, Orders, Courses, People or Reports), or else to Overview."""
    caller = signed_in_caller(request)
    if not is_same_origin(request):
        db.write_audit("switch customer", CROSS_SITE_FORM_REFUSED, route_of(request), caller.tenant_id, caller.object_id)
        raise CrossSiteRequest()
    wanted = queries.uuid_text_or_none(customer_id)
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
