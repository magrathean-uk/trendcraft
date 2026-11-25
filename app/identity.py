# Works out who is calling: reads the sign-in header the platform adds, or the local test identity.
# Used by app/main.py on every request, and by the tests; the tenant allow-list decision also lives here.
# Without it the portal cannot tell users apart, or would trust something it must not (a name or an email).
import base64
import binascii
import json
import os
import re
from dataclasses import dataclass

# The platform puts the signed-in person into this header as base64 text holding JSON.
PRINCIPAL_HEADER = "X-MS-CLIENT-PRINCIPAL"

# A real header is a few kilobytes. Anything this big is refused before it is decoded.
MAX_HEADER_CHARS = 32768
MAX_CLAIMS = 300
MAX_PRINCIPAL_DEPTH = 8

# The platform sends long ("mapped") claim names; the token itself uses short ones. We accept both.
TENANT_CLAIMS = ("http://schemas.microsoft.com/identity/claims/tenantid", "tid")
OBJECT_CLAIMS = ("http://schemas.microsoft.com/identity/claims/objectidentifier", "oid")
GIVEN_NAME_CLAIMS = ("given_name", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname")
FULL_NAME_CLAIMS = ("name", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name")

LOCAL_COOKIE = "portal_local_user"
MAX_FIRST_NAME_CHARS = 40

UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
LABEL_PATTERN = re.compile(r"[a-z0-9_-]{1,30}")
NIL_UUID = "00000000-0000-0000-0000-000000000000"


class IdentityError(Exception):
    """The caller's identity is missing or cannot be trusted. The message is a short reason code only."""

    def __init__(self, reason, missing=False):
        super().__init__(reason)
        self.reason = reason
        self.missing = missing


@dataclass(frozen=True)
class Identity:
    """Who is calling. The first name is for greeting only and never used to decide anything."""

    tenant_id: str
    object_id: str
    first_name: str


# ---------- reading the platform header ----------


def read_identity_from_header(header_value):
    """Turn the sign-in header into an Identity, or raise IdentityError."""
    principal = decode_principal(header_value)
    claims = claims_of(principal)
    tenant_id = one_uuid_claim(claims, TENANT_CLAIMS, "tenant")
    object_id = one_uuid_claim(claims, OBJECT_CLAIMS, "object")
    return Identity(tenant_id, object_id, first_name_from(claims))


def decode_principal(header_value):
    """Base64 text to a dictionary. Anything odd is refused."""
    if header_value is None or header_value == "":
        raise IdentityError("header_missing", missing=True)
    if len(header_value) > MAX_HEADER_CHARS:
        raise IdentityError("header_too_big")
    try:
        raw = base64.b64decode(header_value, validate=True)
    except (binascii.Error, ValueError):
        raise IdentityError("header_not_base64")
    try:
        principal = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise IdentityError("header_not_json")
    if not isinstance(principal, dict) or not principal_is_shallow(principal):
        raise IdentityError("header_wrong_shape")
    return principal


def principal_is_shallow(value, depth=0):
    """The header is a flat object with a list of claims. Allow a few extra levels."""
    if depth > MAX_PRINCIPAL_DEPTH:
        return False
    if isinstance(value, dict):
        return all(principal_is_shallow(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return all(principal_is_shallow(item, depth + 1) for item in value)
    return True


def claims_of(principal):
    """The list of {typ, val} pairs, checked so every later step can trust the shape."""
    for key in ("auth_typ", "name_typ", "role_typ"):
        if key in principal and not (principal[key] is None or isinstance(principal[key], str)):
            raise IdentityError("header_wrong_shape")
    claims = principal.get("claims")
    if not isinstance(claims, list) or len(claims) > MAX_CLAIMS:
        raise IdentityError("claims_wrong_shape")
    for claim in claims:
        if not isinstance(claim, dict):
            raise IdentityError("claims_wrong_shape")
        if not isinstance(claim.get("typ"), str) or not isinstance(claim.get("val"), str):
            raise IdentityError("claims_wrong_shape")
    return claims


def values_of(claims, names):
    """Every value sent under any of these claim names, in order."""
    return [claim["val"] for claim in claims if claim["typ"] in names]


def one_uuid_claim(claims, names, label):
    """The single UUID held under any of the names. Missing, bad or conflicting values are refused."""
    values = values_of(claims, names)
    if not values:
        raise IdentityError(label + "_missing")
    cleaned = {clean_uuid(value, label) for value in values}
    if len(cleaned) != 1:
        raise IdentityError(label + "_conflict")
    return cleaned.pop()


def clean_uuid(value, label):
    """Strict UUID text (with hyphens, no braces), lower-cased. The all-zero UUID is refused."""
    if not UUID_PATTERN.fullmatch(value):
        raise IdentityError(label + "_not_uuid")
    value = value.lower()
    if value == NIL_UUID:
        raise IdentityError(label + "_not_uuid")
    return value


def first_name_from(claims):
    """For greeting only. Never fails: a missing or odd name just gives an empty string."""
    given = values_of(claims, GIVEN_NAME_CLAIMS)
    if given:
        return tidy_name(given[0])
    full = values_of(claims, FULL_NAME_CLAIMS)
    if full:
        words = full[0].split()
        return tidy_name(words[0]) if words else ""
    return ""


def tidy_name(text):
    """Trim, drop control characters, cap the length."""
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    return text[:MAX_FIRST_NAME_CHARS]


def claim_types_in_header(header_value):
    """The claim names (never the values) in a header. Empty if the header is unreadable."""
    try:
        claims = claims_of(decode_principal(header_value))
    except IdentityError:
        return []
    return sorted({claim["typ"] for claim in claims})


# ---------- tenant allow-list ----------


def allowed_tenants():
    """The set of tenant IDs in PORTAL_ALLOWED_TENANTS. Empty or unset means nobody. Never logged."""
    text = os.environ.get("PORTAL_ALLOWED_TENANTS", "")
    return {part.strip().lower() for part in text.split(",") if part.strip()}


def tenant_is_allowed(tenant_id):
    """True only when this tenant is on the list."""
    return tenant_id.strip().lower() in allowed_tenants()


# ---------- local identity shim (ENV=local only) ----------


def shim_is_enabled():
    """The shim works only when ENV is exactly local and a local identity is configured."""
    return os.environ.get("ENV", "") == "local" and os.environ.get("PORTAL_LOCAL_IDENTITY", "").strip() != ""


def refuse_to_start_if_shim_is_unsafe():
    """Check the host and parse the local setting before the app accepts requests."""
    if not shim_is_enabled():
        return
    if os.environ.get("WEBSITE_SITE_NAME", "") != "":
        raise RuntimeError("The local identity shim is enabled on App Service. Refusing to start.")
    local_users()


def local_users():
    """Read PORTAL_LOCAL_IDENTITY: 'tenant:object:first' or 'label=tenant:object:first;label=...'.

    Returns a dictionary of label to Identity. The first one listed is the default.
    A badly written setting stops the app starting, so a typo is noticed straight away.
    """
    users = {}
    for position, entry in enumerate(os.environ.get("PORTAL_LOCAL_IDENTITY", "").split(";")):
        entry = entry.strip()
        if not entry:
            continue
        label, _, rest = entry.rpartition("=")
        label = label.strip() or ("user" + str(position + 1))
        if not LABEL_PATTERN.fullmatch(label) or label in users:
            raise RuntimeError("PORTAL_LOCAL_IDENTITY has a bad or repeated label.")
        users[label] = local_identity_from(rest)
    if not users:
        raise RuntimeError("PORTAL_LOCAL_IDENTITY is set but holds no identity.")
    return users


def local_identity_from(text):
    """One 'tenant:object:first' entry."""
    parts = text.split(":")
    if len(parts) != 3:
        raise RuntimeError("PORTAL_LOCAL_IDENTITY entries must be tenant:object:firstname.")
    try:
        tenant_id = clean_uuid(parts[0].strip(), "tenant")
        object_id = clean_uuid(parts[1].strip(), "object")
    except IdentityError:
        raise RuntimeError("PORTAL_LOCAL_IDENTITY holds an ID that is not a UUID.")
    return Identity(tenant_id, object_id, tidy_name(parts[2]))


def read_identity_from_local_shim(chosen_label):
    """The shim identity for the label in the cookie, or the first one listed."""
    users = local_users()
    if chosen_label in users:
        return users[chosen_label]
    return next(iter(users.values()))


# ---------- the one entry point the app uses ----------


def who_is_calling(headers, cookies):
    """The caller's Identity. Raises IdentityError when it cannot be established."""
    if shim_is_enabled():
        return read_identity_from_local_shim(cookies.get(LOCAL_COOKIE, ""))
    return read_identity_from_header(headers.get(PRINCIPAL_HEADER))


# ---------- display helpers ----------


def mask_object_id(object_id):
    """First four and last four characters, for screens."""
    return object_id[:4] + "..." + object_id[-4:]


def tenant_label(tenant_id):
    """A short label for a tenant, for screens. Not the full ID."""
    return "tenant ..." + tenant_id[-4:]
