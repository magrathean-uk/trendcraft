# The signed-in person's own Microsoft profile photo for the account slot, fetched by the server from Microsoft Graph.
# Used by app/web/routes/account.py (the GET /me/photo route), app/web/routes/people.py (directory photos), app/web/render.py (the photo address), app/main.py (start-up check) and by tests/auth/test_profile_photo.py.
# Without it the account slot can only ever show an initial; with it done badly a token or another person's photo leaks.
#
# How the token arrives: App Service authentication (token store on) adds the signed-in session's delegated Graph access
# token to every request it forwards as X-MS-TOKEN-AAD-ACCESS-TOKEN. The token stays on the server: it is sent to
# Graph only, never put in a response, a cookie or a log line. The browser only ever gets image bytes for its own session.
#
# Each sign-in has an opaque photo address. Only that session's address allows private caching for an hour.
import hmac
import http.client
import logging
import os
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app import identity

log = logging.getLogger("portal")

# Where the call goes is fixed here. Nothing from the request (query, header, cookie, path) is used to build it.
GRAPH_HOST = "graph.microsoft.com"
# 96x96 is one of the sizes Graph documents for Microsoft 365 photos; a person with no photo gives 404.
GRAPH_PHOTO_PATH = "/v1.0/me/photos/96x96/$value"
GRAPH_TIMEOUT_SECONDS = 3.0

TOKEN_HEADER = "X-MS-TOKEN-AAD-ACCESS-TOKEN"
EXPIRES_HEADER = "X-MS-TOKEN-AAD-EXPIRES-ON"
# The token is opaque to the portal (Microsoft may issue one that is not a JWT), so only its shape as a bearer
# value is checked: the characters RFC 6750 allows. Anything else, a space or a line break included, is sent nowhere.
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/\-]+=*")
MAX_TOKEN_CHARS = 16384

# A 96x96 photo is a few kilobytes. Anything bigger than this is refused, not cut short.
MAX_PHOTO_BYTES = 256 * 1024
# The types the portal will ever serve, by their first bytes. The upstream Content-Type is checked against the same
# list but never copied into the response. An image must also end as its format ends (a cut-off one is refused).
JPEG_MAGIC = b"\xff\xd8\xff"
JPEG_END = b"\xff\xd9"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# The IEND chunk that closes every PNG: zero length, the type, and its fixed checksum.
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
UPSTREAM_TYPES = {"image/jpeg": "image/jpeg", "image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg",
                  "image/png": "image/png"}

# Local only: "label=path;label=path", naming an image file for each local shim user. Off when unset.
LOCAL_PHOTOS_SETTING = "PORTAL_LOCAL_PHOTOS"


@dataclass(frozen=True)
class Photo:
    body: bytes
    content_type: str


def image_type_of(body):
    """image/jpeg or image/png when the bytes start and end like a whole one, else None."""
    if body.startswith(JPEG_MAGIC) and body.endswith(JPEG_END):
        return "image/jpeg"
    if body.startswith(PNG_MAGIC) and body.endswith(PNG_END) and len(body) > len(PNG_MAGIC) + len(PNG_END):
        return "image/png"
    return None


def checked_photo(body, upstream_type=None):
    """A Photo when the bytes are a small JPEG or PNG (and agree with the upstream type, if one is given), else None."""
    if not body or len(body) > MAX_PHOTO_BYTES:
        return None
    sniffed = image_type_of(body)
    if sniffed is None:
        return None
    if upstream_type is not None:
        declared = UPSTREAM_TYPES.get(upstream_type.split(";", 1)[0].strip().lower())
        if declared != sniffed:
            return None
    return Photo(body, sniffed)


# ---------- the deployed path: Microsoft Graph with the session's token ----------


def session_token(headers):
    """The session's Graph access token from the platform header, or None when absent, malformed or expired."""
    token = (headers.get(TOKEN_HEADER) or "").strip()
    if not token or len(token) > MAX_TOKEN_CHARS or not TOKEN_PATTERN.fullmatch(token):
        return None
    if token_has_expired(headers.get(EXPIRES_HEADER)):
        return None
    return token


def token_has_expired(expires_on):
    """True only when the platform's expiry stamp is readable and in the past. An unreadable stamp leaves it to Graph."""
    if not expires_on:
        return False
    text = expires_on.strip()
    # The platform writes ISO 8601 with up to seven fractional digits and a Z; Python reads up to six.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text).replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp <= datetime.now(timezone.utc)


def fetch_from_graph(token):
    """The caller's own 96x96 photo from Graph, or None for any miss. Redirects are never followed (http.client does
    not follow them, and any status but 200 is a miss). Only a fixed reason code is ever logged."""
    connection = http.client.HTTPSConnection(GRAPH_HOST, timeout=GRAPH_TIMEOUT_SECONDS,
                                             context=ssl.create_default_context())
    try:
        connection.request("GET", GRAPH_PHOTO_PATH, headers={"Authorization": "Bearer " + token,
                                                             "Accept": "image/jpeg, image/png"})
        response = connection.getresponse()
        if response.status != 200:
            if response.status != 404:
                log.info("account photo: Graph answered %d", response.status)
            return None
        length_header = response.getheader("Content-Length")
        declared_length = None
        if length_header is not None:
            length_header = length_header.strip()
            if not length_header.isascii() or not length_header.isdecimal():
                log.info("account photo: refused, invalid length")
                return None
            declared_length = int(length_header)
            if declared_length > MAX_PHOTO_BYTES:
                log.info("account photo: refused, too big")
                return None
        body = response.read(MAX_PHOTO_BYTES + 1)
        if declared_length is not None and len(body) != declared_length:
            log.info("account photo: refused, length mismatch")
            return None
        photo = checked_photo(body, response.getheader("Content-Type") or "")
        if photo is None:
            log.info("account photo: refused, not a small JPEG or PNG")
        return photo
    except (OSError, http.client.HTTPException, ValueError) as problem:
        # TimeoutError and ssl errors are OSErrors. The exception text is not logged: only its class name.
        log.info("account photo: Graph call failed (%s)", type(problem).__name__)
        return None
    finally:
        connection.close()


# ---------- the local stand-in (ENV=local with the identity shim only) ----------


def local_photos():
    """PORTAL_LOCAL_PHOTOS as {label: Path}. Empty unless the local identity shim is on."""
    if not identity.shim_is_enabled():
        return {}
    photos = {}
    for entry in os.environ.get(LOCAL_PHOTOS_SETTING, "").split(";"):
        label, separator, path = entry.strip().partition("=")
        if not separator:
            continue
        photos[label.strip()] = Path(path.strip())
    return photos


def refuse_to_start_if_local_photos_are_unsafe():
    """The stand-in is for a laptop. Set on App Service, or set without the local shim, the app does not start."""
    if os.environ.get(LOCAL_PHOTOS_SETTING, "").strip() == "":
        return
    if os.environ.get("WEBSITE_SITE_NAME", "") != "":
        raise RuntimeError("PORTAL_LOCAL_PHOTOS is set on App Service. Refusing to start.")
    if not identity.shim_is_enabled():
        raise RuntimeError("PORTAL_LOCAL_PHOTOS needs ENV=local and PORTAL_LOCAL_IDENTITY. Refusing to start.")
    labels = identity.local_users()
    for label in local_photos():
        if label not in labels:
            raise RuntimeError("PORTAL_LOCAL_PHOTOS names a label that PORTAL_LOCAL_IDENTITY does not have.")


def local_label(cookies):
    """The shim label this browser plays: the cookie's, or the first one listed (as identity.read_identity_from_local_shim)."""
    users = identity.local_users()
    chosen = cookies.get(identity.LOCAL_COOKIE, "")
    return chosen if chosen in users else next(iter(users))


def local_photo(cookies):
    path = local_photos().get(local_label(cookies))
    if path is None:
        return None
    try:
        with path.open("rb") as image:
            body = image.read(MAX_PHOTO_BYTES + 1)
    except OSError:
        return None
    return checked_photo(body)


# ---------- what the web routes call ----------


def photo_session_tag(headers, cookies):
    """An opaque address tag derived from the session credential, or None when there can be no photo."""
    if identity.shim_is_enabled():
        label = local_label(cookies)
        credential = f"local:{label}" if label in local_photos() else None
    else:
        credential = session_token(headers)
    if credential is None:
        return None
    return hmac.digest(credential.encode(), b"trendcraft account photo", "sha256")[:16].hex()


def photo_for_session(headers, cookies):
    """The caller's own photo, or None. Locally this never calls Graph."""
    if identity.shim_is_enabled():
        return local_photo(cookies)
    token = session_token(headers)
    if token is None:
        return None
    return fetch_from_graph(token)
