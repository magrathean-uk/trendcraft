# Optional owner credentials and short-lived signed sessions for portal-only access.
# Used by the public sign-in route and the existing request identity gate.
# Without the configured secret, no owner session or login is accepted.
import base64
import binascii
from collections import deque
import hashlib
import hmac
import ipaddress
import itertools
import json
import os
import re
import secrets
import threading
import time

from app import identity

COOKIE = "__Host-portal-owner"
LIFETIME = 30 * 60
MAX_BODY = 4096
ATTEMPT_WINDOW = 15 * 60
ATTEMPT_LIMIT = 5
MAX_CLIENTS = 1024
_attempts = {}
_reservations = itertools.count(1)
_attempts_lock = threading.Lock()
_hash_slots = threading.BoundedSemaphore(2)


def _binary(value, length):
    if not isinstance(value, str):
        raise ValueError("Invalid binary field")
    result = base64.b64decode(value, validate=True)
    if len(result) != length or base64.b64encode(result).decode() != value:
        raise ValueError("Invalid binary field")
    return result


def config():
    """Read the complete configuration, returning none for an unavailable login."""
    try:
        raw = os.environ.get("PORTAL_OWNER_AUTH", "")
        if not raw or len(raw) > MAX_BODY:
            return None
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate field")
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict) or set(value) != {
            "username", "salt", "password_hash", "session_key", "tenant_id", "object_id"
        }:
            return None
        username = value["username"]
        if not isinstance(username, str) or not 1 <= len(username.encode("utf-8")) <= 128 or not username.isprintable():
            return None
        return {
            "username": username,
            "salt": _binary(value["salt"], 16),
            "password_hash": _binary(value["password_hash"], 32),
            "session_key": _binary(value["session_key"], 32),
            "tenant_id": identity.clean_uuid(value["tenant_id"], "tenant"),
            "object_id": identity.clean_uuid(value["object_id"], "object"),
        }
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, binascii.Error, identity.IdentityError):
        return None


def _signature(settings, payload):
    binding = b"\0".join((
        b"portal-owner-v1", payload.encode("ascii"), settings["username"].encode("utf-8"),
        settings["tenant_id"].encode("ascii"), settings["object_id"].encode("ascii"),
        settings["salt"], settings["password_hash"],
    ))
    return hmac.new(settings["session_key"], binding, hashlib.sha256).hexdigest()


def make_session(settings):
    payload = f"{int(time.time())}.{secrets.token_hex(16)}"
    return payload + "." + _signature(settings, payload)


def session_identity(cookies):
    settings = config()
    token = cookies.get(COOKIE, "")
    if not settings or not re.fullmatch(r"[0-9]{10}\.[0-9a-f]{32}\.[0-9a-f]{64}", token):
        return None
    issued, nonce, signature = token.split(".")
    now = int(time.time())
    if int(issued) > now or now - int(issued) >= LIFETIME:
        return None
    if not hmac.compare_digest(signature, _signature(settings, issued + "." + nonce)):
        return None
    return identity.Identity(settings["tenant_id"], settings["object_id"], "Owner", "Owner")


def client_address(request):
    """Use the App Service front end's overwritten Client-IP, never forwarded headers."""
    if not os.environ.get("WEBSITE_SITE_NAME"):
        return request.client.host if request.client else "unknown"
    values = request.headers.getlist("Client-IP")
    if len(values) != 1:
        return "unknown"
    value = values[0]
    if not value or len(value) > 80 or "%" in value:
        return "unknown"
    try:
        if value.startswith("["):
            match = re.fullmatch(r"\[([^\]]+)\](?::([0-9]{1,5}))?", value)
            if not match or (match[2] is not None and not 1 <= int(match[2]) <= 65535):
                return "unknown"
            address = ipaddress.IPv6Address(match[1])
        else:
            try:
                address = ipaddress.ip_address(value)
            except ValueError:
                match = re.fullmatch(r"([0-9.]+):([0-9]{1,5})", value)
                if not match or not 1 <= int(match[2]) <= 65535:
                    return "unknown"
                address = ipaddress.IPv4Address(match[1])
        return str(address)
    except ValueError:
        return "unknown"


def allow_attempt(address):
    """Bound attempts and concurrent hashing within the single configured web worker. Returns a reservation for
    the attempt just recorded (pass it to forgive_attempt), or None when the address is over the limit."""
    with _attempts_lock:
        now = time.monotonic()
        for key in list(_attempts):
            if not _attempts[key] or now - _attempts[key][-1][0] >= ATTEMPT_WINDOW:
                del _attempts[key]
        if address not in _attempts and len(_attempts) >= MAX_CLIENTS:
            return None  # a full table of unexpired failures is never evicted to make room
        attempts = _attempts.setdefault(address, deque())
        while attempts and now - attempts[0][0] >= ATTEMPT_WINDOW:
            attempts.popleft()
        if len(attempts) >= ATTEMPT_LIMIT:
            return None
        reservation = next(_reservations)
        attempts.append((now, reservation))
        return reservation


def forgive_attempt(address, reservation):
    """A successful sign-in does not count against the limit: remove that sign-in's own reservation, never
    another request's."""
    with _attempts_lock:
        attempts = _attempts.get(address, ())
        for entry in attempts:
            if entry[1] == reservation:
                attempts.remove(entry)
                break


def credentials_match(settings, username, password):
    if not _hash_slots.acquire(blocking=False):
        return False
    try:
        digest = hashlib.scrypt(password.encode("utf-8"), salt=settings["salt"], n=32768, r=8, p=1,
                                dklen=32, maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(username.encode("utf-8"), settings["username"].encode("utf-8")) & hmac.compare_digest(
            digest, settings["password_hash"]
        )
    finally:
        _hash_slots.release()
