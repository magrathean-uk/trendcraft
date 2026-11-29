# What it is for: proves the request flow end to end through HTTP: refusal, "not yet assigned", audit rows after a 404, staff assignment, sync, caching, health and cross-site protection.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: the sign-in gate, the audit trail or the staff actions could quietly stop working before the demo.
import asyncio
import base64
import hashlib
import json
import os
import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from app import cli, db, identity
from app.main import create_app
from app.web import middleware
from app.web.routes import health
from tests.conftest import as_ops

ALLOWED_TENANT = str(uuid.uuid4())
REFUSED_TENANT = str(uuid.uuid4())
CHANGED_ORDER = "SO-UEMPW3"  # the order whose status snapshot 2 changes (customer B)
CUSTOMER_PAGES = ("/", "/orders", "/products", "/people", "/reports", "/contact", "/me")
SAME_SITE = {"Origin": "http://testserver"}


@pytest.mark.parametrize("path", ["/switch", "/admin/assign", "/admin/access"])
@pytest.mark.parametrize("root", ["", "/portal"])
@pytest.mark.parametrize("content_type", ["application/x-www-form-urlencoded", "multipart/form-data; boundary=example"])
@pytest.mark.parametrize("extra", [0, 1])
def test_form_body_limit_counts_streamed_bytes_before_parsing(path, root, content_type, extra):
    async def exercise():
        body = b"x" * (middleware.FORM_BODY_LIMIT + extra)
        messages = iter([
            {"type": "http.request", "body": body[:100], "more_body": True},
            {"type": "http.request", "body": body[100:], "more_body": False},
        ])
        sent = []
        parsed = []

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)

        async def parser(scope, receive, send):
            parsed.append((await receive())["body"])

        scope = {"type": "http", "method": "POST", "path": root + path, "root_path": root,
                 "headers": [(b"content-type", content_type.encode())]}
        await middleware.FormBodyLimit(parser)(scope, receive, send)
        if extra:
            assert not parsed
            assert sent[0]["status"] == 413
        else:
            assert parsed == [body]

    asyncio.run(exercise())


def header_for(tenant_id, object_id, first_name="Tester"):
    claims = [{"typ": "tid", "val": str(tenant_id)}, {"typ": "oid", "val": str(object_id)},
              {"typ": "given_name", "val": first_name}]
    principal = {"auth_typ": "aad", "name_typ": "name", "role_typ": "roles", "claims": claims}
    return {identity.PRINCIPAL_HEADER: base64.b64encode(json.dumps(principal).encode()).decode()}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", ALLOWED_TENANT)
    for name in ("PORTAL_NEXT_SESSION", "PORTAL_CONTACT_OVERRIDE", "PORTAL_LOCAL_IDENTITY"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.fixture
def new_caller(client):
    """Factory: headers for a new person from the allowed tenant, already seen once (so they are pending)."""
    def make(first_name="Tester"):
        object_id = uuid.uuid4()
        headers = header_for(ALLOWED_TENANT, object_id, first_name)
        client.get("/me", headers=headers)
        return headers, object_id
    return make


def user_id_of(owner_conn, object_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [object_id]).fetchone()["user_id"]


def make_member(owner_conn, object_id, customer_id):
    with as_ops(owner_conn):
        db.assign_user_to_customer(owner_conn, user_id_of(owner_conn, object_id), customer_id)


def make_staff(owner_conn, object_id):
    with as_ops(owner_conn):
        owner_conn.execute("UPDATE app_users SET is_staff = true WHERE object_id = %s", [object_id])


def audit_rows_for(owner_conn, object_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT * FROM audit WHERE object_id = %s ORDER BY at", [object_id]).fetchall()


def order_by_reference(owner_conn, reference):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT order_id, status FROM orders WHERE reference = %s", [reference]).fetchone()


# ---------------------------------------------------------------------------
# Sign-in gate
# ---------------------------------------------------------------------------

def test_public_landing_shows_only_microsoft_sign_in_without_opening_customer_data(client, monkeypatch):
    def refuse_database(*args, **kwargs):
        raise AssertionError("An anonymous visit must not open a customer transaction")

    monkeypatch.setattr(db, "customer_request", refuse_database)
    reply = client.get("/")
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "private, no-store"
    assert 'id="portal-sign-in"' in reply.text
    assert "<title>Sign in · TrendCraft</title>" in reply.text
    assert '<meta name="description" content="TrendCraft shows' in reply.text
    assert '<meta name="theme-color" content="#070B16">' in reply.text
    assert ">Sign in</h1>" not in reply.text
    assert reply.text.count('href="/.auth/login/aad?post_login_redirect_uri=%2F"') == 1
    assert "Continue with Microsoft" in reply.text
    assert "<span>TrendCraft</span>" in reply.text and "'s portal" not in reply.text
    assert 'href="/faq"' in reply.text and 'href="/privacy"' in reply.text
    for hidden in ("Use your work account", "<form", "<input", 'href="/owner/sign-in"'):
        assert hidden not in reply.text


def test_customer_pages_require_a_header_and_a_garbled_one_is_refused(client):
    assert client.get("/orders").status_code == 401
    assert client.get("/", headers={identity.PRINCIPAL_HEADER: "garbage!!"}).status_code == 403
    assert client.get("/", headers={identity.PRINCIPAL_HEADER: ""}).status_code == 401


def test_refused_tenant_gets_the_403_page_and_an_audit_row(client, owner_conn):
    object_id = uuid.uuid4()
    reply = client.get("/orders", headers=header_for(REFUSED_TENANT, object_id))
    assert reply.status_code == 403
    assert "not available to your organisation" in reply.text
    rows = audit_rows_for(owner_conn, object_id)
    assert [(r["event"], r["route"], str(r["tenant_id"])) for r in rows] == [("refused tenant", "/orders", REFUSED_TENANT)]
    with as_ops(owner_conn):
        assert owner_conn.execute("SELECT 1 FROM app_users WHERE object_id = %s", [object_id]).fetchone() is None


def test_unassigned_user_sees_only_the_unassigned_page_and_is_audited(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    order_id = order_by_reference(owner_conn, CHANGED_ORDER)["order_id"]
    for path in tuple(path for path in CUSTOMER_PAGES if path != "/me") + (f"/orders/{order_id}",):
        reply = client.get(path, headers=headers)
        assert reply.status_code == 200, path
        assert "not yet assigned" in reply.text, path
        assert CHANGED_ORDER not in reply.text
    account = client.get("/me", headers=headers)
    assert account.status_code == 200 and "My account" in account.text
    assert "Awaiting access" in account.text and "Customer member" not in account.text and "Not assigned" in account.text
    assert client.get("/admin", headers=headers).status_code == 404
    events = [(r["event"], r["route"]) for r in audit_rows_for(owner_conn, object_id)]
    assert ("unassigned visit", "/orders") in events
    assert ("unassigned visit", "/orders/{order_id}") in events


def test_hostile_first_name_is_escaped(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller("<script>x</script>")
    make_member(owner_conn, object_id, customers["A"])
    reply = client.get("/", headers=headers)
    assert reply.status_code == 200
    assert "<script>x" not in reply.text and "&lt;script&gt;" in reply.text


def test_account_uses_the_first_name_without_a_greeting(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller("Robin")
    make_member(owner_conn, object_id, customers["A"])
    page = client.get("/", headers=headers)
    assert 'aria-label="My account: Robin' in page.text
    assert "overview-greeting" not in page.text


def without_wrap_marks(html):
    """Identifiers carry <wbr> after each hyphen so they can wrap; take those out to read the value."""
    return html.replace("<wbr>", "")


def test_who_am_i_shows_both_ids_whole(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    page = without_wrap_marks(client.get("/me", headers=headers).text)
    assert str(object_id) in page and ALLOWED_TENANT in page
    assert "\u2026" not in page, "an identifier was shortened with an ellipsis"
    assert "customer member" in page.lower()


# ---------------------------------------------------------------------------
# Not found and its audit row
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("supplied", ["not-an-id", str(uuid.uuid4())])
def test_audit_row_exists_after_a_404(client, new_caller, owner_conn, customers, supplied):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    assert client.get(f"/orders/{supplied}", headers=headers).status_code == 404
    rows = [r for r in audit_rows_for(owner_conn, object_id) if r["event"] == "detail not found"]
    assert [(r["route"], r["target_id"], r["customer_id"]) for r in rows] == [
        ("/orders/{order_id}", supplied, customers["A"])]


@pytest.mark.parametrize("path", [
    "/orders/%00", "/orders/%1F", "/orders/%7F", "/orders/%C2%85",
    "/products/%00", "/people/%00", "/programmes/%00",
])
def test_control_characters_in_detail_ids_are_rejected_before_writes(client, owner_conn, path):
    object_id = uuid.uuid4()
    headers = header_for(ALLOWED_TENANT, object_id)
    missing = client.get("/unknown-address", headers=headers)
    reply = client.get(path, headers=headers, follow_redirects=False)
    assert (reply.status_code, reply.content) == (404, missing.content)
    assert audit_rows_for(owner_conn, object_id) == []
    with as_ops(owner_conn):
        assert owner_conn.execute("SELECT 1 FROM app_users WHERE object_id = %s", [object_id]).fetchone() is None


@pytest.mark.parametrize("suffix", ["%00", "%09", "%7F"])
def test_control_characters_after_a_real_order_id_are_rejected(client, new_caller, owner_conn, customers, suffix):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["B"])
    order_id = order_by_reference(owner_conn, CHANGED_ORDER)["order_id"]
    missing = client.get("/unknown-address", headers=headers)
    reply = client.get(f"/orders/{order_id}{suffix}", headers=headers, follow_redirects=False)
    assert (reply.status_code, reply.content) == (404, missing.content)
    assert not [row for row in audit_rows_for(owner_conn, object_id) if row["event"] == "detail not found"]


@pytest.mark.parametrize("path, form", [
    ("/admin/access", {"user_id": "bad\x00id"}),
    ("/admin/assign", {"user_id": "valid text", "customer_id": "bad\x7fid"}),
])
def test_staff_forms_reject_control_characters_before_writes(client, owner_conn, path, form):
    object_id = uuid.uuid4()
    headers = {**header_for(ALLOWED_TENANT, object_id), **SAME_SITE}
    missing = client.get("/unknown-address", headers=headers)
    reply = client.post(path, data=form, headers=headers, follow_redirects=False)
    assert (reply.status_code, reply.content) == (404, missing.content)
    assert audit_rows_for(owner_conn, object_id) == []
    with as_ops(owner_conn):
        assert owner_conn.execute("SELECT 1 FROM app_users WHERE object_id = %s", [object_id]).fetchone() is None


def test_staff_audit_page_classifies_another_customers_record(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    make_staff(owner_conn, object_id)
    other = order_by_reference(owner_conn, CHANGED_ORDER)["order_id"]
    assert client.get(f"/orders/{other}", headers=headers).status_code == 404
    audit = audit_rows_for(owner_conn, object_id)[-1]
    row = next(row for row in client.get("/admin/audit-rows", headers=headers).json()
               if row["key"] == str(audit["audit_id"]))
    assert row["classification"] == "Another customer's record"
    assert row["details"][0] == {"label": "Page", "value": "/orders/{order_id}", "is_id": False}
    assert {"label": "Record ID", "value": str(other), "is_id": True} in row["details"]


def test_staff_audit_hides_typed_text_and_does_not_classify_a_product_as_an_order(
        client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    make_staff(owner_conn, object_id)
    with as_ops(owner_conn):
        product = owner_conn.execute("SELECT product_id FROM products WHERE customer_id = %s LIMIT 1",
                                     [customers["A"]]).fetchone()["product_id"]
    for supplied in (str(product), "typed-note"):
        assert client.get(f"/orders/{supplied}", headers=headers).status_code == 404
    audit = {str(row["audit_id"]): row["target_id"] for row in audit_rows_for(owner_conn, object_id)
             if row["event"] == "detail not found"}
    reply = client.get("/admin/audit-rows", headers=headers)
    displayed = [row for row in reply.json() if row["key"] in audit]
    assert len(displayed) == 2
    assert all(row["classification"] == "Unknown ID" for row in displayed)
    assert "typed-note" not in reply.text
    assert "typed-note" not in client.get("/admin", headers=headers).text


def test_live_audit_rows_answer_304_when_nothing_changed(client, new_caller, owner_conn):
    headers, object_id = new_caller()
    make_staff(owner_conn, object_id)
    first = client.get("/admin/audit-rows", headers=headers)
    assert first.status_code == 200 and first.headers["etag"]
    assert isinstance(first.json(), list)
    again = client.get("/admin/audit-rows", headers={**headers, "If-None-Match": first.headers["etag"]})
    assert again.status_code == 304


# ---------------------------------------------------------------------------
# Staff actions
# ---------------------------------------------------------------------------

def test_staff_assigns_a_pending_user_then_removes_them(client, new_caller, owner_conn, customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    pending, pending_object = new_caller()
    assert "not yet assigned" in client.get("/", headers=pending).text
    assert str(pending_object)[-4:] in client.get("/admin", headers=staff).text

    user_id = user_id_of(owner_conn, pending_object)
    form = {"user_id": str(user_id), "customer_id": str(customers["A"])}
    reply = client.post("/admin/assign", data=form, headers={**staff, **SAME_SITE}, follow_redirects=False)
    assert (reply.status_code, reply.headers["location"]) == (303, "/admin")
    overview = client.get("/", headers=pending)
    assert overview.status_code == 200 and "Larkspur" in overview.text

    # Saving the row with no customer ticked takes the access away; saving it again changes and logs nothing.
    reply = client.post("/admin/access", data={"user_id": str(user_id)}, headers={**staff, **SAME_SITE},
                        follow_redirects=False)
    assert reply.status_code == 303
    assert "not yet assigned" in client.get("/", headers=pending).text
    reply = client.post("/admin/access", data={"user_id": str(user_id)}, headers={**staff, **SAME_SITE},
                        follow_redirects=False)
    assert reply.status_code == 303
    outcomes = [(r["outcome"], r["customer_id"]) for r in audit_rows_for(owner_conn, staff_object)
                if r["event"] == "staff assign"]
    assert outcomes == [("membership assigned", customers["A"]), ("membership removed", customers["A"])]


def test_non_staff_probe_writes_an_audit_row(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    unknown = client.get("/unknown-address", headers=headers)
    reply = client.get("/admin", headers=headers, follow_redirects=False)
    assert (reply.status_code, reply.content) == (404, unknown.content)
    rows = [r for r in audit_rows_for(owner_conn, object_id) if r["route"] == "/admin"]
    assert [(r["outcome"], r["customer_id"]) for r in rows] == [("staff access refused", customers["A"])]


@pytest.mark.parametrize("origin, fetch_site", [
    ("https://testserver", None),
    ("http://testserver:81", None),
    ("http://testserver:broken", None),
    ("http://testserver", "cross-site"),
    ("http://testserver", "same-site"),
    ("https://testserver", "same-origin"),
    ("http://testserver/", None),
])
def test_staff_posts_require_a_matching_origin(client, new_caller, owner_conn, origin, fetch_site):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    headers = {**staff, "Origin": origin}
    if fetch_site:
        headers["Sec-Fetch-Site"] = fetch_site
    reply = client.post("/admin/access", data={"user_id": str(uuid.uuid4())},
                        headers=headers, follow_redirects=False)
    assert reply.status_code == 403
    rows = [r for r in audit_rows_for(owner_conn, staff_object) if r["route"] == "/admin/access"]
    assert [r["outcome"] for r in rows] == ["cross-site form refused"]


def test_staff_origin_normalises_the_default_port(client, new_caller, owner_conn):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    # A real person whose access stays as it is: an unknown one gets the not-found page, which is not the point here.
    reply = client.post("/admin/access", data={"user_id": str(user_id_of(owner_conn, staff_object))},
                        headers={**staff, "Origin": "http://TESTSERVER:80"}, follow_redirects=False)
    assert reply.status_code == 303


def test_cross_site_staff_posts_are_refused_and_change_nothing(client, new_caller, owner_conn):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    for extra in ({}, {"Origin": "https://elsewhere.example.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                  {"Sec-Fetch-Site": "same-site", "Origin": "https://elsewhere.example.invalid"}):
        reply = client.post("/admin/simulate-change", headers={**staff, **extra}, follow_redirects=False)
        assert reply.status_code == 403, extra
    rows = [r for r in audit_rows_for(owner_conn, staff_object) if r["route"] == "/admin/simulate-change"]
    assert [r["outcome"] for r in rows] == ["cross-site form refused"] * 4
    with as_ops(owner_conn):
        assert owner_conn.execute("SELECT upstream_snapshot FROM sync_status").fetchone()["upstream_snapshot"] == 1
    same_origin = client.get("/admin", headers={**staff, "Sec-Fetch-Site": "same-origin"})
    assert same_origin.status_code == 200


def test_simulate_then_sync_changes_the_order_and_stamp_and_reset_puts_them_back(
        client, new_caller, owner_conn, customers, urls):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    member, member_object = new_caller()
    make_member(owner_conn, member_object, customers["B"])
    order_id = order_by_reference(owner_conn, CHANGED_ORDER)["order_id"]
    with as_ops(owner_conn):
        owner_conn.execute("UPDATE sync_status SET synced_at = now() - interval '1 hour'")
    course = "/me"  # My account says when the portal last synced, as the customer sees it
    assert "confirmed" in client.get(f"/orders/{order_id}", headers=member).text.lower()
    assert "60 minutes ago" in client.get(course, headers=member).text
    try:
        for action in ("/admin/simulate-change", "/admin/sync"):
            reply = client.post(action, headers={**staff, "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
            assert reply.status_code == 303, action
        assert "delivered" in client.get(f"/orders/{order_id}", headers=member).text.lower()
        assert order_by_reference(owner_conn, CHANGED_ORDER)["status"] == "delivered"
        assert "just now" in client.get(course, headers=member).text
        events = [r["event"] for r in audit_rows_for(owner_conn, staff_object) if r["event"] != "unassigned visit"]
        assert events == ["simulate change", "sync"]
    finally:
        cli.reset(urls["owner"])
    assert order_by_reference(owner_conn, CHANGED_ORDER)["status"] == "confirmed"
    assert "confirmed" in client.get(f"/orders/{order_id}", headers=member).text.lower()  # membership survived the reset


# ---------------------------------------------------------------------------
# Caching, settings, health and the timer
# ---------------------------------------------------------------------------

def test_signed_in_pages_carry_private_no_store(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    make_staff(owner_conn, object_id)
    for path in CUSTOMER_PAGES + ("/admin", "/admin/audit-rows", "/no-such-page"):
        assert client.get(path, headers=headers).headers.get("cache-control") == "private, no-store", path


def test_next_session_and_contact_override_come_from_settings(client, new_caller, owner_conn, customers, monkeypatch):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    assert "next session" not in client.get("/", headers=headers).text.lower()
    monkeypatch.setenv("PORTAL_NEXT_SESSION", "Tuesday 1 December, 10:00, room 4")
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Sam Example|Programme lead|sam@example.invalid|020 7946 0999")
    page = without_wrap_marks(client.get("/", headers=headers).text)  # the address may wrap before its @
    assert "Tuesday 1 December, 10:00, room 4" in page
    assert "Sam Example" in page and "sam@example.invalid" in page
    assert "Sam Example" in client.get("/contact", headers=headers).text


def test_healthz_is_ok_with_the_exact_body(client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "abc1234")
    for path in ("/healthz", "/healthz/"):
        reply = client.get(path, follow_redirects=False)
        assert reply.status_code == 200
        body = reply.json()
        assert list(body) == ["status", "sync_age_s", "version"]
        assert body["status"] == "ok" and body["version"] == "abc1234" and isinstance(body["sync_age_s"], int)
        assert reply.text.startswith('{"status":"ok",')


def test_healthz_reports_the_running_codes_build_file_over_app_version(client, monkeypatch):
    # On Azure the zip's build-commit.txt names the commit; the APP_VERSION setting must not be able to override it.
    monkeypatch.setenv("APP_VERSION", "abc1234")
    monkeypatch.setattr(health, "BUILD_COMMIT", "0123456789abcdef0123456789abcdef01234567")
    body = client.get("/healthz").json()
    assert list(body) == ["status", "sync_age_s", "version"] and body["version"] == "0123456"


def _owner_config():
    # Synthetic values only; the hash is random bytes, as nothing here signs in.
    def b64(size):
        return base64.b64encode(os.urandom(size)).decode()
    return {"username": "ünï-owner", "salt": b64(16), "password_hash": b64(32), "session_key": b64(32),
            "tenant_id": str(uuid.uuid4()), "object_id": str(uuid.uuid4())}


def _digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def _loaded(monkeypatch, raw, marker):
    monkeypatch.setenv("PORTAL_OWNER_AUTH", raw)
    if marker is None:
        monkeypatch.delenv("PORTAL_OWNER_AUTH_REVISION", raising=False)
    else:
        monkeypatch.setenv("PORTAL_OWNER_AUTH_REVISION", marker)


def test_healthz_confirms_the_loaded_password_configuration_by_nonce(client, monkeypatch):
    config = _owner_config()
    digest = _digest(config)
    reordered = json.dumps(dict(reversed(list(config.items()))))
    pretty = json.dumps(config, indent=2, ensure_ascii=False)
    for raw in (json.dumps(config), reordered, pretty):
        _loaded(monkeypatch, raw, "nonce-1:" + digest)
        reply = client.get("/healthz")
        assert reply.status_code == 200
        assert list(reply.json()) == ["status", "sync_age_s", "version", "password_config_revision"]
        assert reply.json()["password_config_revision"] == "nonce-1"
        assert digest not in reply.text
    # The longest nonce is allowed.
    _loaded(monkeypatch, json.dumps(config), "a" * 64 + ":" + digest)
    assert client.get("/healthz").json()["password_config_revision"] == "a" * 64


def test_healthz_gives_no_revision_for_stale_invalid_or_legacy_markers(client, monkeypatch):
    config = _owner_config()
    stale = dict(config, username="another-owner")
    digest = _digest(config)
    cases = [
        (json.dumps(stale), "n1:" + digest),                       # stale content loaded
        (json.dumps(config), "n1:" + _digest(stale)),               # expected digest differs
        (json.dumps(config), digest),                               # legacy bare value
        (json.dumps(config), "n1"),                                 # no digest
        (json.dumps(config), "n1:" + digest.upper()),               # digest must be lowercase
        (json.dumps(config), "n1:" + digest + "0"),
        (json.dumps(config), "n1:" + digest + "\n"),
        (json.dumps(config), "a" * 65 + ":" + digest),              # nonce too long
        (json.dumps(config), ":" + digest),                         # nonce empty
        (json.dumps(config), "n_1:" + digest),                      # nonce character outside the set
        (json.dumps(config), "nö1:" + digest),                      # non-ASCII nonce
        (json.dumps(config), "n1:" + digest.replace(digest[0], "٣", 1)),  # non-ASCII digit
        (json.dumps(dict(config, extra="x")), "n1:" + _digest(dict(config, extra="x"))),  # matching but invalid config
        ('{"username": "\\ud800"', "n1:" + digest),                  # malformed JSON
        ("", "n1:" + digest),
        (json.dumps(config), ""),
    ]
    for raw, marker in cases:
        _loaded(monkeypatch, raw, marker)
        reply = client.get("/healthz")
        assert reply.status_code == 200, marker
        assert list(reply.json()) == ["status", "sync_age_s", "version"], marker
    _loaded(monkeypatch, json.dumps(config), None)
    assert list(client.get("/healthz").json()) == ["status", "sync_age_s", "version"]


def test_healthz_never_computes_the_proof_without_the_marker(client, monkeypatch):
    _loaded(monkeypatch, json.dumps(_owner_config()), None)
    monkeypatch.setattr(health.owner_auth, "config", lambda: pytest.fail("config read without a marker"))
    assert client.get("/healthz").status_code == 200


def test_healthz_unhealthy_answer_carries_no_revision(client, owner_conn, monkeypatch):
    config = _owner_config()
    _loaded(monkeypatch, json.dumps(config), "n1:" + _digest(config))
    with as_ops(owner_conn):
        owner_conn.execute("UPDATE sync_status SET synced_at = now() - interval '3 hours'")
    try:
        reply = client.get("/healthz")
        assert (reply.status_code, reply.text) == (503, '{"status":"degraded"}')
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE sync_status SET synced_at = now()")


def test_the_build_file_is_read_strictly(tmp_path):
    sha = "fedcba9876543210fedcba9876543210fedcba98"
    path = tmp_path / "build-commit.txt"
    assert health.read_build_commit(path) is None
    path.write_text(sha + "\n")
    assert health.read_build_commit(path) == sha
    # A damaged file reports "unknown", never a fallback to the setting.
    for damaged in ("", "abc1234\n", sha.upper(), sha + "x", "\xff"):
        path.write_text(damaged, encoding="latin-1")
        assert health.read_build_commit(path) == "unknown", damaged


def test_healthz_is_503_degraded_when_the_database_does_not_exist(client, monkeypatch):
    bad = os.environ["DATABASE_URL"].replace("dbname=", "dbname=no_such_database_")
    db.close_pool()
    monkeypatch.setenv("DATABASE_URL", bad)
    try:
        for path in ("/healthz", "/healthz/"):
            reply = client.get(path, follow_redirects=False)
            assert reply.status_code == 503
            assert reply.text == '{"status":"degraded"}'
    finally:
        db.close_pool()


def test_healthz_is_503_when_the_last_sync_is_over_two_hours_old(client, owner_conn):
    with as_ops(owner_conn):
        owner_conn.execute("UPDATE sync_status SET synced_at = now() - interval '3 hours'")
    try:
        reply = client.get("/healthz")
        assert (reply.status_code, reply.text) == (503, '{"status":"degraded"}')
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE sync_status SET synced_at = now()")


def test_sync_timer_does_not_start_under_the_tests(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", ALLOWED_TENANT)
    with TestClient(create_app()):
        assert not [t for t in threading.enumerate() if t.name == "sync-timer"]


def test_local_shim_serves_the_real_portal_when_env_is_local(monkeypatch):
    object_id = uuid.uuid4()
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", ALLOWED_TENANT)
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", f"newcomer={ALLOWED_TENANT}:{object_id}:Kit")
    local = TestClient(create_app(), raise_server_exceptions=False)
    reply = local.get("/")
    assert reply.status_code == 200 and "not yet assigned" in reply.text
    assert "/local/switch/" not in reply.text
    switched = local.get("/local/switch/newcomer", follow_redirects=False)
    assert switched.status_code == 303 and switched.headers["location"] == "/"
    assert switched.cookies.get(identity.LOCAL_COOKIE) == "newcomer"


def test_direct_sign_out_page_describes_what_to_do_after_signing_out(client, new_caller):
    headers, _ = new_caller()
    reply = client.get("/signed-out", headers=headers)
    assert reply.status_code == 200
    assert "Signed out" in reply.text and "close the browser" in reply.text
    assert "Your session has ended" not in reply.text
