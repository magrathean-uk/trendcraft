# What it is for: the extra password accounts that share the owner sign-in form, each with its own identity and session.
# What uses it: pytest, alongside the owner sign-in tests in test_owner_auth.py.
# What would break without it: a session could resolve to the wrong person, a removed account could keep its access, or an unknown username could be told apart.
import asyncio
import base64
import hashlib
import json
import re
import secrets
import threading
import time
import uuid

import anyio
import pytest
from fastapi.testclient import TestClient

from app import main, owner_auth

ORIGIN = {"Origin": "https://testserver"}


def hashed(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
    return base64.b64encode(salt).decode(), base64.b64encode(digest).decode()


def extra_account(username, password, display_name, tenant):
    salt, digest = hashed(password)
    return {"username": username, "salt": salt, "password_hash": digest, "tenant_id": tenant,
            "object_id": str(uuid.uuid4()), "display_name": display_name}


def use(monkeypatch, config):
    monkeypatch.setenv("PORTAL_OWNER_AUTH", config if isinstance(config, str) else json.dumps(config))


@pytest.fixture
def accounts(monkeypatch):
    """An owner entry in the shape that is live today, plus two invented extra people with short numeric passwords."""
    monkeypatch.setattr(owner_auth, "_attempts", {})
    tenant = str(uuid.uuid4())
    owner_password = secrets.token_urlsafe(24)
    salt, digest = hashed(owner_password)
    owner = {"username": "owner-test", "salt": salt, "password_hash": digest,
             "session_key": base64.b64encode(secrets.token_bytes(32)).decode(),
             "tenant_id": tenant, "object_id": str(uuid.uuid4())}
    extras = [extra_account("robin", "4821", "Robin Hale", tenant), extra_account("sam", "7390", "Sam Okafor", tenant)]
    use(monkeypatch, {**owner, "accounts": extras})
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", tenant)
    monkeypatch.delenv("PORTAL_LOCAL_IDENTITY", raising=False)
    client = TestClient(main.create_app(), base_url="https://testserver")
    passwords = {"owner-test": owner_password, "robin": "4821", "sam": "7390"}
    return client, owner, extras, passwords


def sign_in(client, username, password):
    return client.post("/owner/sign-in", data={"username": username, "password": password}, headers=ORIGIN,
                       follow_redirects=False)


def session_of(client):
    return owner_auth.session_identity({owner_auth.COOKIE: client.cookies.get(owner_auth.COOKIE, "")})


def without_nonces(text):
    return re.sub(r'nonce="[^"]*"', "", text)


# ---------- the shape that is live today ----------


def test_single_owner_shape_is_read_as_before(accounts, monkeypatch):
    _, owner, _, _ = accounts
    use(monkeypatch, owner)
    settings = owner_auth.config()
    assert [a["username"] for a in settings["accounts"]] == ["owner-test"]
    only = settings["accounts"][0]
    assert (only["tenant_id"], only["object_id"]) == (owner["tenant_id"], owner["object_id"])
    assert (only["first_name"], only["display_name"]) == ("Owner", "Owner")
    use(monkeypatch, {**owner, "accounts": []})
    assert [a["username"] for a in owner_auth.config()["accounts"]] == ["owner-test"]


def test_owner_session_survives_adding_and_removing_accounts(accounts, monkeypatch):
    client, owner, extras, passwords = accounts
    use(monkeypatch, owner)
    assert sign_in(client, "owner-test", passwords["owner-test"]).status_code == 303
    caller = session_of(client)
    assert (caller.tenant_id, caller.object_id, caller.display_name) == (owner["tenant_id"], owner["object_id"], "Owner")
    use(monkeypatch, {**owner, "accounts": extras})
    assert session_of(client) == caller
    assert client.get("/orders").status_code != 401
    use(monkeypatch, owner)
    assert session_of(client) == caller


# ---------- the extra accounts ----------


def test_each_extra_account_signs_in_as_its_own_identity(accounts, owner_conn):
    from tests.conftest import as_ops
    client, owner, extras, passwords = accounts
    seen = set()
    for extra, first in zip(extras, ("Robin", "Sam")):
        client.cookies.clear()
        assert sign_in(client, extra["username"], passwords[extra["username"]]).status_code == 303
        caller = session_of(client)
        assert (caller.tenant_id, caller.object_id) == (extra["tenant_id"], extra["object_id"])
        assert (caller.first_name, caller.display_name) == (first, extra["display_name"])
        assert client.get("/").status_code == 200
        seen.add(caller.object_id)
    assert owner["object_id"] not in seen and len(seen) == 2
    with as_ops(owner_conn):
        rows = owner_conn.execute("SELECT object_id::text FROM app_users WHERE object_id::text = ANY(%s)",
                                  ([e["object_id"] for e in extras],)).fetchall()
    assert {row["object_id"] for row in rows} == seen


def test_extra_account_shows_its_own_name_and_gets_the_access_it_is_given(accounts, owner_conn, customers):
    from tests.conftest import as_ops
    from app import db
    client, _, extras, passwords = accounts
    robin = extras[0]
    assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    assert "not yet assigned" in client.get("/").text
    with as_ops(owner_conn):
        user_id = owner_conn.execute("SELECT user_id FROM app_users WHERE tenant_id = %s AND object_id = %s",
                                     (robin["tenant_id"], robin["object_id"])).fetchone()["user_id"]
        db.set_user_access(owner_conn, user_id, [customers["A"], customers["B"]])
        owner_conn.execute("UPDATE app_users SET is_staff = true WHERE user_id = %s", (user_id,))
    page = client.get("/orders")
    assert page.status_code == 200
    assert "Robin Hale" in page.text
    assert client.get("/admin").status_code == 200
    assert 'href="/signed-out"' in page.text


def test_wrong_password_unknown_username_and_removed_account_are_refused_identically(accounts, monkeypatch):
    client, owner, extras, passwords = accounts
    calls = []
    real_scrypt = hashlib.scrypt
    monkeypatch.setattr(hashlib, "scrypt", lambda *args, **kwargs: calls.append(1) or real_scrypt(*args, **kwargs))
    refusals = []
    for username, password, config in (
        ("robin", "0000", {**owner, "accounts": extras}),
        ("nobody", "4821", {**owner, "accounts": extras}),
        ("sam", passwords["sam"], {**owner, "accounts": extras[:1]}),
    ):
        use(monkeypatch, config)
        calls.clear()
        reply = sign_in(client, username, password)
        assert len(calls) == 1
        assert owner_auth.COOKIE not in reply.cookies
        refusals.append((reply.status_code, without_nonces(reply.text)))
    assert refusals[0][0] == 401
    assert refusals[0] == refusals[1] == refusals[2]
    calls.clear()
    assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    assert len(calls) == 1


def test_attempt_limit_is_shared_across_usernames(accounts):
    client, _, _, passwords = accounts
    for username in ("robin", "sam", "nobody", "owner-test", "robin"):
        assert sign_in(client, username, "1234").status_code == 401
    assert sign_in(client, "sam", passwords["sam"]).status_code == 401


# ---------- session binding ----------


def test_a_session_is_bound_to_the_account_that_signed_in(accounts, monkeypatch):
    client, owner, extras, passwords = accounts
    robin, sam = extras
    assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    cookie = {owner_auth.COOKIE: client.cookies.get(owner_auth.COOKIE)}
    assert owner_auth.session_identity(cookie).object_id == robin["object_id"]
    # The same identity under another username, salt or hash is another account: the session does not carry over.
    for changed in ({**robin, "username": "robin2"}, {**robin, "salt": sam["salt"]},
                    {**robin, "password_hash": sam["password_hash"]}, {**robin, "object_id": str(uuid.uuid4())}):
        use(monkeypatch, {**owner, "accounts": [changed, sam]})
        assert owner_auth.session_identity(cookie) is None
    # Sam's details in Robin's place cannot make Robin's cookie resolve to Sam.
    use(monkeypatch, {**owner, "accounts": [sam]})
    assert owner_auth.session_identity(cookie) is None
    use(monkeypatch, {**owner, "accounts": [{**sam, "username": "robin"}]})
    assert owner_auth.session_identity(cookie) is None


def test_removing_an_account_ends_only_its_sessions(accounts, monkeypatch):
    client, owner, extras, passwords = accounts
    sessions = {}
    for username in ("owner-test", "robin", "sam"):
        client.cookies.clear()
        assert sign_in(client, username, passwords[username]).status_code == 303
        sessions[username] = client.cookies.get(owner_auth.COOKIE)
    use(monkeypatch, {**owner, "accounts": extras[:1]})
    client.cookies.clear()
    client.cookies.set(owner_auth.COOKIE, sessions["sam"], domain="testserver.local", path="/")
    assert client.get("/orders").status_code == 401
    assert owner_auth.session_identity({owner_auth.COOKIE: sessions["robin"]}).object_id == extras[0]["object_id"]
    assert owner_auth.session_identity({owner_auth.COOKIE: sessions["owner-test"]}).object_id == owner["object_id"]


KNOWN_CONFIG = {"username": "owner-test", "salt": base64.b64encode(bytes(range(16))).decode(),
                "password_hash": base64.b64encode(bytes(range(32, 64))).decode(),
                "session_key": base64.b64encode(bytes(range(100, 132))).decode(),
                "tenant_id": "11111111-2222-4333-8444-555555555555",
                "object_id": "66666666-7777-4888-9999-aaaaaaaaaaaa"}


def test_owner_cookie_signed_under_the_current_label_verifies(monkeypatch):
    """A known answer for the session signature under the portal-owner-v2 label."""
    use(monkeypatch, KNOWN_CONFIG)
    monkeypatch.setattr(owner_auth.time, "time", lambda: 1800000000 + 60)
    cookie = {owner_auth.COOKIE: "1800000000." + "ab" * 16
              + ".e2a8d2b978f4ca6511225ad19bc84debfdf1d74abc74e5ee29fdf6b358100c1a"}
    caller = owner_auth.session_identity(cookie)
    assert (caller.tenant_id, caller.object_id, caller.display_name) == (
        KNOWN_CONFIG["tenant_id"], KNOWN_CONFIG["object_id"], "Owner")


def test_owner_cookie_issued_under_the_old_label_is_refused(monkeypatch):
    """The same cookie signed under portal-owner-v1, as issued before the session rules changed, no longer verifies,
    even inside its lifetime and with every bound field unchanged."""
    use(monkeypatch, KNOWN_CONFIG)
    monkeypatch.setattr(owner_auth.time, "time", lambda: 1800000000 + 60)
    cookie = {owner_auth.COOKIE: "1800000000." + "ab" * 16
              + ".d4ad804c49383675e59a3d52aead524e7f65ad138beb5e35a6fd9a7f27f992ab"}
    assert owner_auth.session_identity(cookie) is None


def test_a_change_of_tenant_id_alone_ends_the_session(accounts, monkeypatch):
    client, owner, extras, passwords = accounts
    assert sign_in(client, "owner-test", passwords["owner-test"]).status_code == 303
    cookie = {owner_auth.COOKIE: client.cookies.get(owner_auth.COOKIE)}
    assert owner_auth.session_identity(cookie).object_id == owner["object_id"]
    use(monkeypatch, {**owner, "tenant_id": str(uuid.uuid4()), "accounts": extras})
    assert owner_auth.session_identity(cookie) is None


def test_an_unknown_username_with_the_owners_password_is_refused(accounts):
    client, _, _, passwords = accounts
    reply = sign_in(client, "nobody", passwords["owner-test"])
    assert reply.status_code == 401
    assert owner_auth.COOKIE not in reply.cookies


# ---------- session lifetime and hash slots ----------


def test_a_session_lasts_three_hours_from_sign_in(accounts, monkeypatch):
    client, _, extras, passwords = accounts
    assert owner_auth.LIFETIME == 3 * 60 * 60
    assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    cookie = {owner_auth.COOKIE: client.cookies.get(owner_auth.COOKIE)}
    issued = int(cookie[owner_auth.COOKIE].split(".")[0])
    monkeypatch.setattr(owner_auth.time, "time", lambda: issued + owner_auth.LIFETIME - 1)
    assert owner_auth.session_identity(cookie).object_id == extras[0]["object_id"]
    monkeypatch.setattr(owner_auth.time, "time", lambda: issued + owner_auth.LIFETIME)
    assert owner_auth.session_identity(cookie) is None


def test_a_third_sign_in_waits_for_a_hash_slot(accounts, monkeypatch):
    client, _, _, passwords = accounts
    slots = owner_auth.HashSlots(0, owner_auth.MAX_WAITING)  # both checks busy
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    release = threading.Timer(0.1, slots.release)
    release.start()
    try:
        assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    finally:
        release.join()


def test_a_sign_in_is_refused_when_no_hash_slot_frees_in_time(accounts, monkeypatch):
    client, _, _, passwords = accounts
    monkeypatch.setattr(owner_auth, "_hash_slots", owner_auth.HashSlots(0, owner_auth.MAX_WAITING))
    monkeypatch.setattr(owner_auth, "HASH_WAIT", 0.05)
    started = time.monotonic()
    reply = sign_in(client, "robin", passwords["robin"])
    assert 0.05 <= time.monotonic() - started < 1
    assert reply.status_code == 401
    assert owner_auth.COOKIE not in reply.cookies
    assert len(owner_auth._attempts["testclient"]) == 1  # refused like a wrong password: the attempt still counts


def test_a_sign_in_is_refused_at_once_when_too_many_are_waiting(accounts, monkeypatch):
    """Eight attempts already waiting, on another event loop in another thread: a ninth is refused without waiting."""
    client, _, _, passwords = accounts
    slots = owner_auth.HashSlots(0, owner_auth.MAX_WAITING)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    monkeypatch.setattr(owner_auth, "HASH_WAIT", 30)
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever)
    runner.start()
    try:
        waiting = [asyncio.run_coroutine_threadsafe(slots.acquire(30), loop) for _ in range(owner_auth.MAX_WAITING)]
        deadline = time.monotonic() + 5
        while len(slots._waiting) < owner_auth.MAX_WAITING and time.monotonic() < deadline:
            time.sleep(0.01)
        assert owner_auth.MAX_WAITING == 8 and len(slots._waiting) == 8
        started = time.monotonic()
        reply = sign_in(client, "robin", passwords["robin"])
        assert time.monotonic() - started < 1
        assert reply.status_code == 401
        assert len(owner_auth._attempts["testclient"]) == 1
        for _ in waiting:
            slots.release()  # hand each waiter a slot, in arrival order
        assert all(future.result(timeout=5) for future in waiting)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join()
        loop.close()


def test_running_and_waiting_checks_leave_the_shared_thread_pool_free(monkeypatch):
    """Two hashes run and eight attempts wait, yet the worker-thread pool that serves every blocking route lends no
    thread and still answers at once. When the hashes finish, the waiters run, never more than two at a time."""
    slots = owner_auth.HashSlots(owner_auth.HASH_SLOTS, owner_auth.MAX_WAITING)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    monkeypatch.setattr(owner_auth, "HASH_WAIT", 30)
    gate = threading.Event()
    running, most = [0], [0]
    count = threading.Lock()

    def slow_hash(settings, username, password):
        with count:
            running[0] += 1
            most[0] = max(most[0], running[0])
        gate.wait(5)
        with count:
            running[0] -= 1
        return username

    monkeypatch.setattr(owner_auth, "account_for", slow_hash)

    async def scenario():
        pool = anyio.to_thread.current_default_thread_limiter()
        tasks = [asyncio.ensure_future(owner_auth.check_password({}, f"person{n}", "x")) for n in range(10)]
        with anyio.fail_after(5):
            while running[0] < 2 or len(slots._waiting) < 8:
                await asyncio.sleep(0.001)
        assert pool.borrowed_tokens == 0
        with anyio.fail_after(1):
            assert await anyio.to_thread.run_sync(lambda: "answered") == "answered"
        assert not any(task.done() for task in tasks) and running[0] == 2
        gate.set()
        return await asyncio.gather(*tasks)

    assert anyio.run(scenario) == [f"person{n}" for n in range(10)]
    assert most[0] == 2
    assert slots._free == 2 and not slots._waiting


def test_cancelling_a_request_mid_hash_keeps_its_slot_until_the_hash_returns(monkeypatch):
    """Task.cancel() ends the request but cannot stop the thread that is hashing, so that hash keeps its slot until
    it returns: no third check may start beside the two still running."""
    slots = owner_auth.HashSlots(owner_auth.HASH_SLOTS, owner_auth.MAX_WAITING)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    gate = threading.Event()
    entered = []

    def slow_hash(settings, username, password):
        entered.append(username)
        gate.wait(5)
        return username

    monkeypatch.setattr(owner_auth, "account_for", slow_hash)

    async def scenario():
        tasks = [asyncio.ensure_future(owner_auth.check_password({}, name, "x")) for name in ("first", "second")]
        with anyio.fail_after(5):
            while len(entered) < 2:
                await asyncio.sleep(0.001)
        tasks[0].cancel()
        await asyncio.wait([tasks[0]])
        assert tasks[0].cancelled()
        assert slots._free == 0 and not await slots.acquire(0)  # both slots still belong to running hashes
        gate.set()
        assert await tasks[1] == "second"
        with anyio.fail_after(5):
            while slots._free < 2:  # the cancelled request's hash frees its slot when it returns
                await asyncio.sleep(0.001)

    anyio.run(scenario)
    assert sorted(entered) == ["first", "second"] and not slots._waiting


def test_a_cancelled_waiter_leaves_the_queue_and_never_keeps_a_slot(monkeypatch):
    slots = owner_auth.HashSlots(0, owner_auth.MAX_WAITING)

    async def until_queued():
        with anyio.fail_after(5):
            while not slots._waiting:
                await asyncio.sleep(0.001)

    async def scenario():
        # Cancelled while queued: it leaves the queue, and the next free slot stays free.
        queued = asyncio.ensure_future(slots.acquire(30))
        await until_queued()
        queued.cancel()
        await asyncio.wait([queued])
        assert queued.cancelled() and not slots._waiting
        slots.release()
        assert slots._free == 1
        # Handed a slot, then cancelled before it could resume: it passes the slot on instead of losing it.
        assert await slots.acquire(0) and slots._free == 0
        handed = asyncio.ensure_future(slots.acquire(30))
        await until_queued()
        slots.release()
        handed.cancel()
        await asyncio.wait([handed])
        assert handed.cancelled() and slots._free == 1 and not slots._waiting

    anyio.run(scenario)


def test_a_slot_handed_over_after_a_waiters_deadline_goes_to_the_next_waiter(monkeypatch):
    now = [0.0]
    slots = owner_auth.HashSlots(1, owner_auth.MAX_WAITING, clock=lambda: now[0])
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    hashed = []
    first_may_finish = threading.Event()

    def counted(settings, username, password):
        hashed.append(username)
        if username == "first":
            first_may_finish.wait(5)
        return None

    monkeypatch.setattr(owner_auth, "account_for", counted)

    async def until_waiting(count):
        with anyio.fail_after(5):
            while len(slots._waiting) != count:
                await asyncio.sleep(0.001)

    async def scenario():
        first = asyncio.ensure_future(owner_auth.check_password({}, "first", "x"))
        with anyio.fail_after(5):
            while not hashed:
                await asyncio.sleep(0.001)
        late = asyncio.ensure_future(owner_auth.check_password({}, "late", "x"))  # deadline HASH_WAIT
        await until_waiting(1)
        now[0] = 1.0
        viable = asyncio.ensure_future(owner_auth.check_password({}, "viable", "x"))  # deadline 1 + HASH_WAIT
        await until_waiting(2)
        # The hash ends in time and hands its slot to the late waiter, but this event loop is held up (blocked here,
        # without yielding) until that waiter's deadline has passed, as a busy loop would be.
        now[0] = owner_auth.HASH_WAIT - 0.5
        first_may_finish.set()
        with anyio.fail_after(5):
            while len(slots._waiting) != 1:
                time.sleep(0.001)
        now[0] = owner_auth.HASH_WAIT + 0.5
        with anyio.fail_after(5):
            assert await late is None
            assert await first is None and await viable is None
            while slots._free != 1:
                await asyncio.sleep(0.001)
        assert hashed == ["first", "viable"] and not slots._waiting

    anyio.run(scenario)


def test_a_release_passes_over_an_expired_waiter_and_keeps_the_slot_when_none_is_left():
    now = [0.0]
    slots = owner_auth.HashSlots(1, owner_auth.MAX_WAITING, clock=lambda: now[0])

    async def until_waiting(count):
        with anyio.fail_after(5):
            while len(slots._waiting) != count:
                await asyncio.sleep(0.001)

    async def scenario():
        assert await slots.acquire(0)
        expired = asyncio.ensure_future(slots.acquire(30))
        await until_waiting(1)
        now[0] = 10.0
        viable = asyncio.ensure_future(slots.acquire(30))
        await until_waiting(2)
        now[0] = 31.0  # the first waiter's deadline (30) has gone; the second's (40) has not
        slots.release()
        assert await viable is True and await expired is False and not slots._waiting
        now[0] = 50.0
        alone = asyncio.ensure_future(slots.acquire(30))
        await until_waiting(1)
        now[0] = 81.0
        slots.release()  # nobody eligible is left, so the slot returns to the free count
        assert await alone is False and slots._free == 1 and not slots._waiting

    anyio.run(scenario)


def test_a_failing_or_unstarted_hash_frees_its_slot(monkeypatch):
    slots = owner_auth.HashSlots(1, owner_auth.MAX_WAITING)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)

    def broken(settings, username, password):
        raise MemoryError("synthetic failure")

    monkeypatch.setattr(owner_auth, "account_for", broken)

    class ClosedPool:
        def submit(self, *args):
            raise RuntimeError("cannot schedule new futures after shutdown")

    async def scenario():
        with pytest.raises(MemoryError):
            await owner_auth.check_password({}, "a", "x")
        assert slots._free == 1
        monkeypatch.setattr(owner_auth, "_hash_threads", ClosedPool())
        with pytest.raises(RuntimeError):
            await owner_auth.check_password({}, "a", "x")
        assert slots._free == 1

    anyio.run(scenario)


# ---------- strict configuration ----------


def broken_configurations(owner, extras):
    robin, sam = extras
    duplicate_key = json.dumps({**owner, "accounts": [robin]}).replace(
        '"display_name": "Robin Hale"', '"display_name": "Robin Hale", "display_name": "Other"')
    return {
        "accounts not a list": {**owner, "accounts": {"robin": robin}},
        "accounts null": {**owner, "accounts": None},
        "entry not an object": {**owner, "accounts": ["robin"]},
        "missing display name": {**owner, "accounts": [{k: v for k, v in robin.items() if k != "display_name"}]},
        "unknown field": {**owner, "accounts": [{**robin, "role": "staff"}]},
        "own session key": {**owner, "accounts": [{**robin, "session_key": owner["session_key"]}]},
        "owner username reused": {**owner, "accounts": [{**robin, "username": "owner-test"}]},
        "username differs only in case": {**owner, "accounts": [robin, {**sam, "username": "Robin"}]},
        "identity reused": {**owner, "accounts": [robin, {**sam, "object_id": robin["object_id"]}]},
        "owner identity reused": {**owner, "accounts": [{**robin, "object_id": owner["object_id"]}]},
        "empty display name": {**owner, "accounts": [{**robin, "display_name": ""}]},
        "control character in name": {**owner, "accounts": [{**robin, "display_name": "Robin\u0007"}]},
        "untrimmed name": {**owner, "accounts": [{**robin, "display_name": " Robin Hale"}]},
        "name not text": {**owner, "accounts": [{**robin, "display_name": 7}]},
        "empty username": {**owner, "accounts": [{**robin, "username": ""}]},
        "unprintable username": {**owner, "accounts": [{**robin, "username": "rob\nin"}]},
        "short salt": {**owner, "accounts": [{**robin, "salt": base64.b64encode(b"x" * 8).decode()}]},
        "bad hash": {**owner, "accounts": [{**robin, "password_hash": "not base64"}]},
        "bad object id": {**owner, "accounts": [{**robin, "object_id": "not-a-uuid"}]},
        "too many accounts": {**owner, "accounts": [
            extra_account(f"person{n}", "1111", f"Person {n}", owner["tenant_id"]) for n in range(5)]},
        "duplicate key inside an entry": duplicate_key,
        "duplicate accounts key": json.dumps(owner)[:-1] + ', "accounts": [], "accounts": []}',
    }


def test_malformed_configurations_disable_the_whole_sign_in(accounts, monkeypatch):
    _, owner, extras, _ = accounts
    for label, config in broken_configurations(owner, extras).items():
        use(monkeypatch, config)
        assert owner_auth.config() is None, label
        client = TestClient(main.create_app(), base_url="https://testserver")
        assert client.get("/owner/sign-in").status_code == 404, label


def test_configuration_cap_counts_encoded_bytes(accounts, monkeypatch):
    """The 4,096 cap is in UTF-8 bytes: a valid value of at most 4,096 characters but more bytes is refused."""
    _, owner, extras, _ = accounts
    robin = {**extras[0], "display_name": "Zoë Ångström"}
    compact = json.dumps({**owner, "accounts": [robin]}, ensure_ascii=False)
    extra_bytes = len(compact.encode("utf-8")) - len(compact)
    assert extra_bytes > 0

    def padded(total_bytes):
        return compact[:-1] + " " * (total_bytes - len(compact.encode("utf-8"))) + "}"

    at_cap, over_cap = padded(owner_auth.MAX_BODY), padded(owner_auth.MAX_BODY + 1)
    assert len(over_cap) <= owner_auth.MAX_BODY < len(over_cap.encode("utf-8"))
    use(monkeypatch, at_cap)
    assert owner_auth.config()["accounts"][1]["display_name"] == "Zoë Ångström"
    use(monkeypatch, over_cap)
    assert owner_auth.config() is None
