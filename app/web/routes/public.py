# What it is for: the pages that need no sign-in: privacy, the FAQ, signed out, the owner sign-in form, the favicon, robots.txt and the local user switcher.
# What uses it: the route table in app/main.py; people before they have signed in, the platform's sign-out redirect and web crawlers.
# What would break without it: a signed-out person, the sign-out redirect and the owner sign-in would reach nothing.

import datetime
import os
import re
from urllib.parse import parse_qsl, quote

from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app import db, identity, owner_auth
from app.dates import short_date
from app.paths import STATIC_DIR
from app.web.errors import CrossSiteRequest, NotFound, not_found_shell
from app.web.gate import is_same_origin
from app.web.links import email_action
from app.web.middleware import STATIC_OTHER_CACHE
from app.web.render import NO_STORE, PRODUCT_NAME, render_page

DELETION_DAY = datetime.date(2026, 12, 31)  # everything stored is deleted by this date (shown on /privacy)


ROBOTS_TXT = "User-agent: *\nDisallow: /\n"


def privacy_page(request: Request):
    return render_page(request, "pages/privacy.html", page_title="Privacy", deletion_date=short_date(DELETION_DAY),
                       **not_found_shell(request))


def faq_page(request: Request):
    helpdesk_email = os.environ.get("PORTAL_HELPDESK_EMAIL", "").strip()
    helpdesk_href = email_action(helpdesk_email)
    if not helpdesk_href:
        helpdesk_email = ""
        helpdesk_href = "mailto:?subject=" + quote(f"{PRODUCT_NAME} help", safe="")
    else:
        helpdesk_href += "?subject=" + quote(f"{PRODUCT_NAME} help", safe="")
    return render_page(request, "pages/faq.html", page_title="FAQ",
                       helpdesk_email=helpdesk_email, helpdesk_href=helpdesk_href, **not_found_shell(request))


def signed_out_page(request: Request):
    response = render_page(request, "system/signed_out.html", page_title="Signed out")
    response.delete_cookie(owner_auth.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


def owner_sign_in_page(request: Request):
    if not owner_auth.config():
        raise NotFound()
    return render_page(request, "system/owner_sign_in.html", page_title="Password sign-in")


def password_account_disabled(account):
    """Read only the authenticated account status, without recording a visit."""
    with db.existing_user_request(account["tenant_id"], account["object_id"]) as (_conn, user):
        return user is not None and user.disabled


async def owner_sign_in(request: Request):
    settings = owner_auth.config()
    if not settings:
        raise NotFound()
    if not is_same_origin(request):
        raise CrossSiteRequest()
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        return render_page(request, "system/owner_sign_in.html", status=400, page_title="Password sign-in", error=True)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > owner_auth.MAX_BODY:
            return render_page(request, "system/owner_sign_in.html", status=400, page_title="Password sign-in", error=True)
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
        return render_page(request, "system/owner_sign_in.html", status=400, page_title="Password sign-in", error=True)
    reservation = owner_auth.allow_attempt(address)
    account = await owner_auth.check_password(settings, username, password) if reservation else None
    if account is None:
        return render_page(request, "system/owner_sign_in.html", status=401, page_title="Password sign-in", error=True)
    if await run_in_threadpool(password_account_disabled, account):
        return render_page(request, "system/owner_sign_in.html", status=401, page_title="Password sign-in", error=True)
    owner_auth.forgive_attempt(address, reservation)
    response = RedirectResponse("/", status_code=303, headers=NO_STORE)
    response.set_cookie(owner_auth.COOKIE, owner_auth.make_session(settings, account), max_age=owner_auth.LIFETIME,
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
