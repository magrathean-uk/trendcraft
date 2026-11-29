# What it is for: draws every HTML page: the template list, fingerprinted static file URLs, render_page, and the values the shell shows on each signed-in page (who is signed in, the organisation switcher, the point of contact).
# What uses it: every route module in app/web/routes, the error pages in app/web/errors.py and the static-file handler in app/web/middleware.py.
# What would break without it: no page could be drawn, and the signed-in shell (name, organisation switcher, sign-out) would be missing.

import hashlib
import os

from fastapi.templating import Jinja2Templates

from app import db, identity, order_documents, profile_photo
from app.paths import STATIC_DIR, TEMPLATES_DIR
from app.web.stylesheets import BUNDLE_VERSIONS

# Every page goes through render_page with a template name and plain display values. Everything a template shows is
# formatted first (see app/web/formatting.py), so templates only lay it out.
# Identifiers are passed whole; templates show them whole and let them wrap.

NO_STORE = {"Cache-Control": "private, no-store"}
TEMPLATES = Jinja2Templates(directory=str(TEMPLATES_DIR))
# The product's name wherever a person sees it: tab titles, the rail, the sign-in page, help e-mails and order PDFs.
PRODUCT_NAME = order_documents.SUPPLIER  # defined once, in the order PDF module, which cannot import this one
TEMPLATES.env.globals["product_name"] = PRODUCT_NAME


# Content versions keep cached assets usable while making a changed file a new browser URL.
# Only files discovered in the static directory can be requested from the template helper; the key is the path under
# /static/ ("app.js", "css/base.css").
STATIC_VERSIONS = {
    path.relative_to(STATIC_DIR).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    for path in sorted(STATIC_DIR.rglob("*"))
    if path.is_file() and path.suffix in {".css", ".js"}
} if STATIC_DIR.is_dir() else {}


def static_url(name):
    return f"/static/{name}?v={STATIC_VERSIONS[name]}"


def stylesheet_url(name):
    """The address of one stylesheet bundle ("portal.css", "sign-in.css"; see app/web/stylesheets.py) with its fingerprint."""
    return f"/static/{name}?v={BUNDLE_VERSIONS[name]}"


TEMPLATES.env.globals["static_url"] = static_url
TEMPLATES.env.globals["stylesheet_url"] = stylesheet_url


PLATFORM_SIGN_OUT = "/.auth/logout?post_logout_redirect_uri=/signed-out"


THEMES = ("light", "dark")


def render_page(request, template, status=200, **values):
    """Every HTML page goes through here: the template, the shell values, and no caching."""
    owner_session = getattr(request.state, "owner_session", False)
    values["sign_out_url"] = "/signed-out" if identity.shim_is_enabled() or owner_session else PLATFORM_SIGN_OUT
    # Light unless the person chose dark in the rail or on My account; read here so the first paint is right.
    theme = request.cookies.get("theme", "light")
    values["theme"] = theme if theme in THEMES else "light"
    # The account slot asks for /me/photo only when this session can have one (a Graph token, or the local stand-in),
    # at an address keyed to the person so the browser's kept copy is never another person's.
    if isinstance(values.get("user"), dict):
        user = values["user"]
        can_have = not owner_session and profile_photo.session_can_have_photo(request.headers, request.cookies)
        user["photo_url"] = (f"/me/photo?v={profile_photo.cache_key(user['tenant_id'], user['object_id'])}"
                             if can_have else None)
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


def contact_values(contact):
    """The point of contact as the Overview card and the contact page show it, or None."""
    if not contact or not contact["full_name"]:
        return None
    phone = contact["phone"] or ""
    return {"name": contact["full_name"], "initial": contact["full_name"][:1].upper(), "role": contact["job_title"],
            "email": contact["email"], "phone": phone, "phone_href": "tel:" + "".join(c for c in phone if c.isdigit()),
            "href": "/contact"}


PHOTO_MISS_HEADERS = {**NO_STORE, "X-Content-Type-Options": "nosniff"}
# The signed-in person's own photo at their own keyed address: kept by their browser only, for an hour.
OWN_PHOTO_HEADERS = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
