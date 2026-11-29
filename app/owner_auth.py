# Optional owner credentials, and up to four extra password accounts, with signed sessions that last three hours.
# Used by the public sign-in route and the existing request identity gate.
# Without the configured secret, no owner session or login is accepted.
import asyncio
import base64
import binascii
from collections import deque
from concurrent.futures import ThreadPoolExecutor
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
LIFETIME = 3 * 60 * 60
MAX_BODY = 4096
ATTEMPT_WINDOW = 15 * 60
ATTEMPT_LIMIT = 5
MAX_CLIENTS = 1024
_attempts = {}
_reservations = itertools.count(1)
_attempts_lock = threading.Lock()
HASH_SLOTS = 2  # password checks that may run at once in this process
HASH_WAIT = 2  # seconds an attempt may wait for a free check before it is refused
MAX_WAITING = 8  # attempts that may wait at once; one more is refused straight away

# PORTAL_OWNER_AUTH holds one JSON object. The owner's six fields are required, exactly as before. An optional
# "accounts" list adds up to MAX_EXTRA_ACCOUNTS people, each with ACCOUNT_FIELDS and no session key of their own:
#   {"username", "salt", "password_hash", "session_key", "tenant_id", "object_id",
#    "accounts": [{"username", "salt", "password_hash", "tenant_id", "object_id", "display_name"}, ...]}
# Any unknown, missing, repeated or malformed field, or two accounts sharing a username (ignoring case) or an
# identity, disables the whole sign-in.
OWNER_FIELDS = {"username", "salt", "password_hash", "session_key", "tenant_id", "object_id"}
ACCOUNT_FIELDS = {"username", "salt", "password_hash", "tenant_id", "object_id", "display_name"}
MAX_EXTRA_ACCOUNTS = 4
OWNER_NAME = "Owner"


def _binary(value, length):
    if not isinstance(value, str):
        raise ValueError("Invalid binary field")
    result = base64.b64decode(value, validate=True)
    if len(result) != length or base64.b64encode(result).decode() != value:
        raise ValueError("Invalid binary field")
    return result


def _account(value, fields):
    """One validated account. The owner is named OWNER_NAME; an extra account carries its own display name."""
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("Invalid account")
    username = value["username"]
    if not isinstance(username, str) or not 1 <= len(username.encode("utf-8")) <= 128 or not username.isprintable():
        raise ValueError("Invalid username")
    display_name = value.get("display_name", OWNER_NAME)
    if (not isinstance(display_name, str) or not display_name
            or identity.tidy_name(display_name, identity.MAX_DISPLAY_NAME_CHARS) != display_name):
        raise ValueError("Invalid display name")
    return {
        "username": username,
        "salt": _binary(value["salt"], 16),
        "password_hash": _binary(value["password_hash"], 32),
        "tenant_id": identity.clean_uuid(value["tenant_id"], "tenant"),
        "object_id": identity.clean_uuid(value["object_id"], "object"),
        "first_name": identity.tidy_name(display_name.split()[0]),
        "display_name": display_name,
    }


def config():
    """Read the complete configuration, returning none for an unavailable login. Otherwise the shared session key
    and the accounts, the owner first."""
    try:
        raw = os.environ.get("PORTAL_OWNER_AUTH", "")
        if not raw or len(raw.encode("utf-8")) > MAX_BODY:
            return None
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate field")
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict):
            return None
        extras = value.pop("accounts", [])
        if set(value) != OWNER_FIELDS or not isinstance(extras, list) or len(extras) > MAX_EXTRA_ACCOUNTS:
            return None
        session_key = _binary(value.pop("session_key"), 32)
        accounts = (_account(value, OWNER_FIELDS - {"session_key"}),
                    *(_account(extra, ACCOUNT_FIELDS) for extra in extras))
        if (len({account["username"].casefold() for account in accounts}) != len(accounts)
                or len({(account["tenant_id"], account["object_id"]) for account in accounts}) != len(accounts)):
            return None
        return {"session_key": session_key, "accounts": accounts}
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, binascii.Error, identity.IdentityError):
        return None


def _signature(session_key, account, payload):
    """The session signature binds one account: its username, identity, salt and hash, under a version label. Adding
    or removing other accounts leaves it unchanged; a new label ends every session signed under the old one."""
    binding = b"\0".join((
        b"portal-owner-v2", payload.encode("ascii"), account["username"].encode("utf-8"),
        account["tenant_id"].encode("ascii"), account["object_id"].encode("ascii"),
        account["salt"], account["password_hash"],
    ))
    return hmac.new(session_key, binding, hashlib.sha256).hexdigest()


def make_session(settings, account):
    payload = f"{int(time.time())}.{secrets.token_hex(16)}"
    return payload + "." + _signature(settings["session_key"], account, payload)


def session_identity(cookies):
    """The identity of the one configured account whose signature the cookie carries. An account removed from
    the configuration, or changed in any bound field, no longer matches, so its sessions end."""
    settings = config()
    token = cookies.get(COOKIE, "")
    if not settings or not re.fullmatch(r"[0-9]{10}\.[0-9a-f]{32}\.[0-9a-f]{64}", token):
        return None
    issued, nonce, signature = token.split(".")
    now = int(time.time())
    if int(issued) > now or now - int(issued) >= LIFETIME:
        return None
    found = None
    for account in settings["accounts"]:
        if hmac.compare_digest(signature, _signature(settings["session_key"], account, issued + "." + nonce)):
            found = account
    if found is None:
        return None
    return identity.Identity(found["tenant_id"], found["object_id"], found["first_name"], found["display_name"])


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


def _username_tag(session_key, username):
    """A fixed-length keyed tag, so comparing usernames takes the same time whatever their length."""
    return hmac.new(session_key, b"portal-owner-username\0" + username.encode("utf-8"), hashlib.sha256).digest()


def account_for(settings, username, password):
    """The account these credentials belong to, or None. Every attempt compares the username with every account
    and hashes the password once, with the owner's salt when no username matches, so an unknown username costs the
    same work and gets the same answer as a wrong password. It blocks for the hash; check_password runs it."""
    supplied = _username_tag(settings["session_key"], username)
    matched = None
    for account in settings["accounts"]:
        if hmac.compare_digest(supplied, _username_tag(settings["session_key"], account["username"])):
            matched = account
    candidate = settings["accounts"][0] if matched is None else matched
    digest = hashlib.scrypt(password.encode("utf-8"), salt=candidate["salt"], n=32768, r=8, p=1,
                            dklen=32, maxmem=64 * 1024 * 1024)
    password_matches = hmac.compare_digest(digest, candidate["password_hash"])
    return matched if matched is not None and password_matches else None


class HashSlots:
    """At most `size` password checks at once in this process. An attempt that finds them all busy waits on its own
    event loop, holding no thread, and is handed a slot in arrival order when one frees. Each waiter has a monotonic
    deadline: a release passes over a waiter whose deadline has gone, and a waiter that only resumes after its
    deadline refuses a slot it was handed and passes it to the next waiter, so a late attempt never hashes. With
    `max_waiting` attempts already waiting a new one is refused at once. A waiter that is cancelled leaves the queue,
    or passes on a slot it was handed. A thread lock guards the count, so one instance serves every event loop in the
    process and release may be called from any thread."""

    def __init__(self, size, max_waiting, clock=time.monotonic):
        self._lock = threading.Lock()
        self._free = size
        self._waiting = deque()
        self._max_waiting = max_waiting
        self._clock = clock

    async def acquire(self, timeout):
        """True once this caller holds a slot (it must call release), False when refused."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._free and not self._waiting:
                self._free -= 1
                return True
            if len(self._waiting) >= self._max_waiting or timeout <= 0:
                return False
            # [loop, future, deadline, handed a slot]; the last field changes only under the lock.
            ticket = [loop, loop.create_future(), self._clock() + timeout, False]
            self._waiting.append(ticket)
        try:
            await asyncio.wait_for(asyncio.shield(ticket[1]), timeout)
        except asyncio.TimeoutError:
            pass
        except BaseException:
            if self._settle(ticket):
                self.release()
            raise
        # Whether this waiter takes the slot is decided under the lock against its deadline, so neither a timeout
        # racing a release nor an event loop that resumes it late can admit it after the deadline.
        with self._lock:
            if ticket[3] and self._clock() <= ticket[2]:
                return True
        if self._settle(ticket):
            self.release()  # handed a slot too late: offer it to the next waiter
        return False

    def _settle(self, ticket):
        """Leave the queue; True when the ticket had been handed a slot that it now has to pass on."""
        with self._lock:
            if ticket in self._waiting:
                self._waiting.remove(ticket)
            return ticket[3]

    def release(self):
        with self._lock:
            while self._waiting:
                ticket = self._waiting.popleft()
                loop, future, deadline, _ = ticket
                try:
                    loop.call_soon_threadsafe(lambda waiter=future: waiter.done() or waiter.set_result(None))
                except RuntimeError:
                    continue  # that caller's event loop has closed; offer the slot to the next one
                if self._clock() > deadline:
                    continue  # woken only to find its time is up and that it was never handed a slot
                ticket[3] = True
                return
            self._free += 1


_hash_slots = HashSlots(HASH_SLOTS, MAX_WAITING)
# Hashes run on threads of their own, never on the shared pool that blocking routes use.
_hash_threads = ThreadPoolExecutor(max_workers=HASH_SLOTS, thread_name_prefix="password-check")


async def check_password(settings, username, password):
    """account_for with bounded hashing. The wait for a slot happens on the event loop and lasts at most HASH_WAIT
    seconds from this call; only an attempt that holds a slot uses a thread, for the hash itself. A refused attempt
    gets None, the same answer as a wrong password.
    The slot belongs to the hash, not to this coroutine: it is freed when the hash returns or raises, so cancelling
    the request (which cannot stop a running thread) never lets a third hash start beside it."""
    slots = _hash_slots
    if not await slots.acquire(HASH_WAIT):
        return None
    try:
        work = _hash_threads.submit(account_for, settings, username, password)
    except BaseException:
        slots.release()
        raise
    work.add_done_callback(lambda _: slots.release())
    # The shield stops a cancelled request from cancelling the queued work, which would otherwise never run.
    return await asyncio.shield(asyncio.wrap_future(work))
