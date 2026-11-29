# What it is for: the extra password accounts that share the owner sign-in form, each with its own identity and session.
# What uses it: pytest, alongside the owner sign-in tests in test_owner_auth.py.
# What would break without it: a session could resolve to the wrong person, a removed account could keep its access, or an unknown username could be told apart.
import base64
import hashlib
import json
import re
import secrets
import threading
import time
import uuid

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


def test_owner_cookie_from_the_unchanged_binding_still_verifies(monkeypatch):
    """A known answer for the session signature: cookies issued before a release keep working after it."""
    config = {"username": "owner-test", "salt": base64.b64encode(bytes(range(16))).decode(),
              "password_hash": base64.b64encode(bytes(range(32, 64))).decode(),
              "session_key": base64.b64encode(bytes(range(100, 132))).decode(),
              "tenant_id": "11111111-2222-4333-8444-555555555555", "object_id": "66666666-7777-4888-9999-aaaaaaaaaaaa"}
    use(monkeypatch, config)
    monkeypatch.setattr(owner_auth.time, "time", lambda: 1800000000 + 60)
    cookie = {owner_auth.COOKIE: "1800000000." + "ab" * 16
              + ".d4ad804c49383675e59a3d52aead524e7f65ad138beb5e35a6fd9a7f27f992ab"}
    caller = owner_auth.session_identity(cookie)
    assert (caller.tenant_id, caller.object_id, caller.display_name) == (config["tenant_id"], config["object_id"], "Owner")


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
    slots = threading.BoundedSemaphore(2)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    slots.acquire()
    slots.acquire()
    release = threading.Timer(0.1, slots.release)
    release.start()
    try:
        assert sign_in(client, "robin", passwords["robin"]).status_code == 303
    finally:
        release.join()
        slots.release()


def test_a_sign_in_is_refused_when_no_hash_slot_frees_in_time(accounts, monkeypatch):
    client, _, _, passwords = accounts
    slots = threading.BoundedSemaphore(2)
    monkeypatch.setattr(owner_auth, "_hash_slots", slots)
    monkeypatch.setattr(owner_auth, "HASH_WAIT", 0.05)
    slots.acquire()
    slots.acquire()
    try:
        started = time.monotonic()
        reply = sign_in(client, "robin", passwords["robin"])
        assert time.monotonic() - started >= 0.05
        assert reply.status_code == 401
        assert owner_auth.COOKIE not in reply.cookies
    finally:
        slots.release()
        slots.release()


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
