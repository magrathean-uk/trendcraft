# Exercises the optional owner sign-in through the same HTTP boundary as the portal.
# Pytest runs it alongside the request-flow tests.
# Without it a fallback could bypass access checks or leave a session usable after sign-out.
import base64
import hashlib
import json
import secrets
import uuid

import pytest
from fastapi.testclient import TestClient

from app import identity, main, owner_auth


@pytest.fixture
def owner_setup(monkeypatch):
    monkeypatch.setattr(owner_auth, "_attempts", {})
    password = secrets.token_urlsafe(24)
    salt = secrets.token_bytes(16)
    config = {
        "username": "owner-test",
        "salt": base64.b64encode(salt).decode(),
        "password_hash": base64.b64encode(hashlib.scrypt(
            password.encode(), salt=salt, n=32768, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024
        )).decode(),
        "session_key": base64.b64encode(secrets.token_bytes(32)).decode(),
        "tenant_id": str(uuid.uuid4()),
        "object_id": str(uuid.uuid4()),
    }
    monkeypatch.setenv("PORTAL_OWNER_AUTH", json.dumps(config))
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", config["tenant_id"])
    monkeypatch.delenv("PORTAL_LOCAL_IDENTITY", raising=False)
    client = TestClient(main.create_app(), base_url="https://testserver")
    return client, config, password


def test_owner_sign_in_is_opt_in_and_same_origin(owner_setup, monkeypatch):
    client, config, password = owner_setup
    assert 'href="/owner/sign-in">Admin sign in</a>' in client.get("/").text
    assert client.get("/owner/sign-in").status_code == 200
    reply = client.post("/owner/sign-in", data={"username": config["username"], "password": password},
                        headers={"Origin": "https://outside.example"}, follow_redirects=False)
    assert reply.status_code == 403
    assert "__Host-portal-owner" not in reply.cookies
    monkeypatch.delenv("PORTAL_OWNER_AUTH")
    assert 'href="/owner/sign-in"' not in client.get("/").text
    assert client.get("/owner/sign-in").status_code == 404


@pytest.mark.parametrize("invalid", ["", "{}", '{"username":"x","username":"y"}', "not-json"])
def test_invalid_configuration_keeps_owner_sign_in_disabled(monkeypatch, invalid):
    monkeypatch.setenv("PORTAL_OWNER_AUTH", invalid)
    monkeypatch.delenv("PORTAL_LOCAL_IDENTITY", raising=False)
    client = TestClient(main.create_app(), base_url="https://testserver")
    assert 'href="/owner/sign-in"' not in client.get("/").text
    assert client.get("/owner/sign-in").status_code == 404


def test_authentication_response_header_only_marks_missing_identity(owner_setup):
    client, _, _ = owner_setup
    missing = client.get("/orders")
    assert missing.status_code == 401
    assert missing.headers["X-Portal-Authentication"] == "sign-in-required"
    malformed = client.get("/orders", headers={identity.PRINCIPAL_HEADER: "garbled"})
    assert malformed.status_code == 403
    assert "X-Portal-Authentication" not in malformed.headers


def sign_in(client, config, password):
    return client.post("/owner/sign-in", data={"username": config["username"], "password": password},
                       headers={"Origin": "https://testserver"}, follow_redirects=False)


def test_login_issues_secure_cookie_and_logout_removes_it(owner_setup):
    client, config, password = owner_setup
    wrong = sign_in(client, config, "wrong")
    assert wrong.status_code == 401
    assert "__Host-portal-owner" not in wrong.cookies
    signed_in = sign_in(client, config, password)
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/"
    cookie = signed_in.headers["set-cookie"]
    for attribute in ("__Host-portal-owner=", "HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=10800"):
        assert attribute.lower() in cookie.lower()
    assert signed_in.headers["cache-control"] == "private, no-store"
    signed_out = client.get("/signed-out")
    assert "Max-Age=0" in signed_out.headers["set-cookie"]
    assert client.get("/orders").headers["x-portal-authentication"] == "sign-in-required"


def test_tampered_expired_and_reconfigured_cookies_are_rejected(owner_setup, monkeypatch):
    from app import owner_auth
    client, config, password = owner_setup
    assert sign_in(client, config, password).status_code == 303
    token = client.cookies.get(owner_auth.COOKIE)
    client.cookies.set(owner_auth.COOKIE, token[:-1] + ("0" if token[-1] != "0" else "1"), domain="testserver.local", path="/")
    assert client.get("/orders").status_code == 401
    client.cookies.set(owner_auth.COOKIE, token, domain="testserver.local", path="/")
    actual_time = owner_auth.time.time()
    monkeypatch.setattr(owner_auth.time, "time", lambda: actual_time + owner_auth.LIFETIME + 1)
    assert client.get("/orders").status_code == 401
    monkeypatch.setattr(owner_auth.time, "time", lambda: actual_time)
    config["object_id"] = str(uuid.uuid4())
    monkeypatch.setenv("PORTAL_OWNER_AUTH", json.dumps(config))
    assert client.get("/orders").status_code == 401


@pytest.mark.parametrize("body,content_type", [
    (b"username=owner&password=%zz", "application/x-www-form-urlencoded"),
    (b"username=owner&username=again&password=secret", "application/x-www-form-urlencoded"),
    (b"x" * 4097, "application/x-www-form-urlencoded"),
    (b'{"username":"owner","password":"secret"}', "application/json"),
])
def test_malformed_and_oversized_login_forms_fail_closed(owner_setup, body, content_type):
    client, _, _ = owner_setup
    response = client.post("/owner/sign-in", content=body,
                           headers={"Origin": "https://testserver", "Content-Type": content_type},
                           follow_redirects=False)
    assert response.status_code == 400
    assert "__Host-portal-owner" not in response.cookies


def test_owner_login_keeps_membership_and_staff_checks(owner_setup, owner_conn, customers):
    from tests.conftest import as_ops
    from app import db
    client, config, password = owner_setup
    assert sign_in(client, config, password).status_code == 303
    waiting = client.get("/")
    assert waiting.status_code == 200
    assert "not yet assigned" in waiting.text
    assert client.get("/admin").status_code == 404
    with as_ops(owner_conn):
        user_id = owner_conn.execute("SELECT user_id FROM app_users WHERE tenant_id = %s AND object_id = %s",
                                     (config["tenant_id"], config["object_id"])).fetchone()["user_id"]
        db.assign_user_to_customer(owner_conn, user_id, customers["A"])
    assert client.get("/orders").status_code == 200
    assert client.get("/admin").status_code == 404
    with as_ops(owner_conn):
        owner_conn.execute("UPDATE app_users SET is_staff = true WHERE user_id = %s", (user_id,))
    assert client.get("/admin").status_code == 200
    owner_photo = client.get("/me/photo")
    assert owner_photo.status_code == 404 and owner_photo.headers["cache-control"] == "private, no-store"
    # An existing platform session must not override an explicit owner sign-in or supply its Graph photo.
    other_session = {identity.PRINCIPAL_HEADER: "garbage!!", "X-MS-TOKEN-AAD-ACCESS-TOKEN": "ignored"}
    assert client.get("/admin", headers=other_session).status_code == 200
    assert client.get("/me/photo", headers=other_session).status_code == 404
    assert 'href="/signed-out"' in client.get("/", headers=other_session).text


def test_limiter_refuses_repeated_password_attempts(owner_setup):
    client, config, password = owner_setup
    for _ in range(5):
        assert sign_in(client, config, "wrong").status_code == 401
    assert sign_in(client, config, password).status_code == 401


def test_azure_rate_limit_uses_client_ip_and_ignores_forwarded_addresses(owner_setup, monkeypatch):
    _, config, password = owner_setup
    monkeypatch.setenv("WEBSITE_SITE_NAME", "test-app")
    for attempt in range(5):
        client = TestClient(main.create_app(), base_url="https://testserver", client=(f"192.0.2.{attempt + 1}", 4000))
        reply = client.post(
            "/owner/sign-in",
            data={"username": config["username"], "password": "wrong"},
            headers={"Origin": "https://testserver", "Client-IP": f"203.0.113.42:{41000 + attempt}",
                     "X-Forwarded-For": f"198.51.100.{attempt + 1}"},
            follow_redirects=False,
        )
        assert reply.status_code == 401
    client = TestClient(main.create_app(), base_url="https://testserver", client=("192.0.2.20", 4001))
    reply = client.post(
        "/owner/sign-in",
        data={"username": config["username"], "password": password},
        headers={"Origin": "https://testserver", "Client-IP": "203.0.113.42", "X-Forwarded-For": "198.51.100.20"},
        follow_redirects=False,
    )
    assert reply.status_code == 401
    assert "__Host-portal-owner" not in reply.cookies


def test_azure_ipv6_with_changing_ports_uses_one_bucket(owner_setup, monkeypatch):
    _, config, password = owner_setup
    monkeypatch.setenv("WEBSITE_SITE_NAME", "test-app")
    client = TestClient(main.create_app(), base_url="https://testserver")
    for port in range(41000, 41005):
        reply = client.post("/owner/sign-in", data={"username": config["username"], "password": "wrong"},
                            headers={"Origin": "https://testserver", "Client-IP": f"[2001:db8::123]:{port}"},
                            follow_redirects=False)
        assert reply.status_code == 401
    reply = client.post("/owner/sign-in", data={"username": config["username"], "password": password},
                        headers={"Origin": "https://testserver", "Client-IP": "2001:0db8::123"},
                        follow_redirects=False)
    assert reply.status_code == 401


def test_azure_invalid_or_ambiguous_client_ip_uses_one_bucket(owner_setup, monkeypatch):
    _, config, password = owner_setup
    monkeypatch.setenv("WEBSITE_SITE_NAME", "test-app")
    client = TestClient(main.create_app(), base_url="https://testserver")
    for address in ("garbage", "203.0.113.1:99999", "203.0.113.1, 198.51.100.1",
                    "[2001:db8::1]:0", "203.0.113.1%scope"):
        reply = client.post("/owner/sign-in", data={"username": config["username"], "password": "wrong"},
                            headers={"Origin": "https://testserver", "Client-IP": address}, follow_redirects=False)
        assert reply.status_code == 401
    reply = client.post("/owner/sign-in", data={"username": config["username"], "password": password},
                        headers=[("Origin", "https://testserver"), ("Client-IP", "203.0.113.2"),
                                 ("Client-IP", "203.0.113.3")], follow_redirects=False)
    assert reply.status_code == 401


def test_rate_limit_refuses_a_new_address_when_full_and_keeps_unexpired_failures(owner_setup, monkeypatch):
    _, config, password = owner_setup
    monkeypatch.setenv("WEBSITE_SITE_NAME", "test-app")
    monkeypatch.setattr(owner_auth, "MAX_CLIENTS", 2)
    client = TestClient(main.create_app(), base_url="https://testserver")
    for address in ("203.0.113.1", "203.0.113.2", "203.0.113.2", "203.0.113.2", "203.0.113.2", "203.0.113.2"):
        reply = client.post("/owner/sign-in", data={"username": config["username"], "password": "wrong"},
                            headers={"Origin": "https://testserver", "Client-IP": address}, follow_redirects=False)
        assert reply.status_code == 401
    reply = client.post("/owner/sign-in", data={"username": config["username"], "password": password},
                        headers={"Origin": "https://testserver", "Client-IP": "203.0.113.3"},
                        follow_redirects=False)
    assert reply.status_code == 401
    assert set(owner_auth._attempts) == {"203.0.113.1", "203.0.113.2"}
    assert len(owner_auth._attempts["203.0.113.2"]) == 5


def test_local_rate_limit_uses_connection_address_not_forwarded_headers(owner_setup, monkeypatch):
    client, config, password = owner_setup
    monkeypatch.delenv("WEBSITE_SITE_NAME", raising=False)
    for attempt in range(5):
        reply = client.post("/owner/sign-in", data={"username": config["username"], "password": "wrong"},
                            headers={"Origin": "https://testserver", "X-Forwarded-For": f"192.0.2.{attempt + 1}",
                                     "Client-IP": f"203.0.113.{attempt + 1}"}, follow_redirects=False)
        assert reply.status_code == 401
    assert sign_in(client, config, password).status_code == 401


# ---------- successful sign-ins ----------


def test_successful_sign_ins_do_not_count_against_the_limit(owner_setup):
    client, config, password = owner_setup
    for _ in range(owner_auth.ATTEMPT_LIMIT + 2):
        assert sign_in(client, config, password).status_code == 303
    assert not owner_auth._attempts.get("testclient")
    for _ in range(owner_auth.ATTEMPT_LIMIT):
        assert sign_in(client, config, "wrong").status_code == 401
    assert sign_in(client, config, password).status_code == 401


def test_a_successful_sign_in_removes_only_its_own_reservation(monkeypatch):
    monkeypatch.setattr(owner_auth, "_attempts", {})
    first = owner_auth.allow_attempt("203.0.113.9")
    second = owner_auth.allow_attempt("203.0.113.9")
    assert first and second and first != second
    owner_auth.forgive_attempt("203.0.113.9", first)
    assert [reservation for _, reservation in owner_auth._attempts["203.0.113.9"]] == [second]
    owner_auth.forgive_attempt("203.0.113.9", first)
    assert len(owner_auth._attempts["203.0.113.9"]) == 1
