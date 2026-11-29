# Tests for GET /me/photo: the caller's own Microsoft photo, fetched by the server from Graph with the session's token.
# Run by pytest (and by check.sh). Graph is replaced by a stub connection, so nothing here goes over the network.
# Without it a token, an error body, another address or a non-image could reach the browser unnoticed.
import base64
import http.client
import json
import logging
import pathlib
import sys

import pytest
from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from app import profile_photo  # noqa: E402
from app.main import create_app  # noqa: E402

# Invented IDs and an invented token. They belong to nobody.
TENANT_A = "a41d7e90-2c68-4f35-b8d1-5e0c93f27a64"
OBJECT_A = "e7c05b2a-91d3-4f68-a2b4-0d6f83c1594e"
OBJECT_B = "5f2a9d04-c1e7-4b63-9d85-3e0b7a46f1c2"
TOKEN = "invented-access-token.for-tests-only.not-signed"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60 + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40 + profile_photo.PNG_END


def principal(object_id=OBJECT_A):
    claims = [{"typ": "tid", "val": TENANT_A}, {"typ": "oid", "val": object_id}, {"typ": "name", "val": "Alex Doe"}]
    return base64.b64encode(json.dumps({"auth_typ": "aad", "claims": claims}).encode()).decode()


def signed_in(token=TOKEN, **extra):
    headers = {"X-MS-CLIENT-PRINCIPAL": principal()}
    if token is not None:
        headers[profile_photo.TOKEN_HEADER] = token
    headers.update(extra)
    return headers


class FakeResponse:
    def __init__(self, status, body=b"", headers=None):
        self.status = status
        self._body = body
        self._headers = headers or {}

    def getheader(self, name, default=None):
        return self._headers.get(name, default)

    def read(self, amount=None):
        return self._body if amount is None else self._body[:amount]


class GraphStub:
    """Stands in for http.client.HTTPSConnection and records every call made through it."""

    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def __call__(self, host, port=None, timeout=None, context=None):
        stub = self

        class Connection:
            def request(self, method, path, headers=None):
                stub.calls.append({"host": host, "port": port, "timeout": timeout, "method": method,
                                   "path": path, "headers": dict(headers or {}), "context": context})
                if stub.error is not None:
                    raise stub.error

            def getresponse(self):
                return stub.response

            def close(self):
                pass

        return Connection()


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in ("ENV", "PORTAL_ALLOWED_TENANTS", "PORTAL_LOCAL_IDENTITY", "PORTAL_LOCAL_PHOTOS", "WEBSITE_SITE_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", TENANT_A)


def graph(monkeypatch, response=None, error=None):
    stub = GraphStub(response, error)
    monkeypatch.setattr(profile_photo.http.client, "HTTPSConnection", stub)
    return stub


def client():
    return TestClient(create_app(), raise_server_exceptions=False)


def assert_empty_miss(reply):
    assert reply.status_code == 404
    assert reply.content == b""
    assert reply.headers["cache-control"] == "private, no-store"


# ---------- success ----------


@pytest.mark.parametrize("body, upstream, served", [
    (JPEG, "image/jpeg", "image/jpeg"),
    (JPEG, "image/jpg", "image/jpeg"),
    (PNG, "image/png", "image/png"),
])
def test_photo_is_served_from_our_origin_with_safe_headers(monkeypatch, body, upstream, served):
    stub = graph(monkeypatch, FakeResponse(200, body, {"Content-Type": upstream, "X-Upstream-Secret": "graph-only",
                                                       "Set-Cookie": "graph=1"}))
    tag = profile_photo.photo_session_tag(signed_in(), {})
    reply = client().get(f"/me/photo?s={tag}", headers=signed_in())
    assert reply.status_code == 200
    assert reply.content == body
    assert reply.headers["content-type"] == served
    # The successful response varies on the cookies in private HTTP caches.
    assert reply.headers["cache-control"] == "private, max-age=3600"
    assert reply.headers["vary"] == "Cookie"
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "x-upstream-secret" not in reply.headers and "set-cookie" not in reply.headers
    [call] = stub.calls
    assert (call["host"], call["method"], call["path"]) == ("graph.microsoft.com", "GET", "/v1.0/me/photos/96x96/$value")
    assert call["headers"]["Authorization"] == "Bearer " + TOKEN
    assert 0 < call["timeout"] <= 5 and call["context"] is not None


def test_nothing_from_the_request_changes_where_the_call_goes(monkeypatch):
    stub = graph(monkeypatch, FakeResponse(200, JPEG, {"Content-Type": "image/jpeg"}))
    headers = signed_in(Host="evil.example", **{"X-Forwarded-Host": "evil.example", "X-Original-URL": "/users/x"})
    reply = client().get("/me/photo?user=" + OBJECT_B + "&size=648x648&host=evil.example&tenant=" + TENANT_A,
                         headers=headers, cookies={"graph_host": "evil.example", "size": "648x648"})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "private, no-store"
    [call] = stub.calls
    assert (call["host"], call["port"], call["path"]) == ("graph.microsoft.com", None, "/v1.0/me/photos/96x96/$value")


def test_another_session_cannot_use_the_old_photo_address(monkeypatch):
    stub = graph(monkeypatch, FakeResponse(200, JPEG, {"Content-Type": "image/jpeg"}))
    tag = profile_photo.photo_session_tag(signed_in(), {})
    other_session = signed_in("another-test-session-token")
    assert profile_photo.photo_session_tag(other_session, {}) != tag
    assert_empty_miss(client().get(f"/me/photo?s={tag}", headers=other_session))
    assert_empty_miss(client().get("/me/photo?s=%C3%A9", headers=signed_in()))
    assert stub.calls == []


# ---------- every miss is an empty 404 and keeps the token out of the reply and the log ----------


@pytest.mark.parametrize("response", [
    FakeResponse(404, b'{"error":{"code":"ImageNotFound"}}', {"Content-Type": "application/json"}),
    FakeResponse(401, b'{"error":{"code":"InvalidAuthenticationToken","message":"' + TOKEN.encode() + b'"}}'),
    FakeResponse(500, b"<html>trace</html>", {"Content-Type": "text/html"}),
    FakeResponse(302, b"", {"Location": "https://evil.example/photo.jpg"}),
    FakeResponse(200, JPEG + b"\x00" * profile_photo.MAX_PHOTO_BYTES, {"Content-Type": "image/jpeg"}),
    FakeResponse(200, JPEG, {"Content-Type": "image/jpeg", "Content-Length": str(profile_photo.MAX_PHOTO_BYTES + 1)}),
    FakeResponse(200, b"<html><script>alert(1)</script></html>", {"Content-Type": "image/jpeg"}),
    FakeResponse(200, JPEG, {"Content-Type": "text/html"}),
    FakeResponse(200, PNG, {"Content-Type": "image/jpeg"}),
    FakeResponse(200, b"<svg xmlns='http://www.w3.org/2000/svg'/>", {"Content-Type": "image/svg+xml"}),
    FakeResponse(200, b"", {"Content-Type": "image/jpeg"}),
    FakeResponse(200, profile_photo.PNG_MAGIC, {"Content-Type": "image/png", "Content-Length": "1000"}),
    FakeResponse(200, PNG, {"Content-Type": "image/png", "Content-Length": str(len(PNG) + 1)}),
    FakeResponse(200, PNG, {"Content-Type": "image/png", "Content-Length": "unknown"}),
    FakeResponse(200, PNG[:-12], {"Content-Type": "image/png"}),
    FakeResponse(200, profile_photo.PNG_MAGIC + profile_photo.PNG_END, {"Content-Type": "image/png"}),
    FakeResponse(200, JPEG[:-2], {"Content-Type": "image/jpeg"}),
    FakeResponse(200, JPEG[:-1], {"Content-Type": "image/jpeg", "Content-Length": str(len(JPEG))}),
], ids=["missing", "401", "500", "redirect", "oversized", "declared-oversized", "html-as-image", "wrong-type",
        "type-mismatch", "svg", "empty", "png-signature-only", "png-shorter-than-declared", "invalid-length", "png-without-end",
        "png-with-no-chunks", "jpeg-without-end", "jpeg-shorter-than-declared"])
def test_graph_misses_answer_an_empty_404(monkeypatch, caplog, response):
    stub = graph(monkeypatch, response)
    tag = profile_photo.photo_session_tag(signed_in(), {})
    with caplog.at_level(logging.DEBUG):
        reply = client().get(f"/me/photo?s={tag}", headers=signed_in())
    assert_empty_miss(reply)
    assert len(stub.calls) == 1, "a redirect or error is never followed by a second call"
    assert TOKEN not in reply.text and TOKEN not in str(reply.headers)
    assert all(TOKEN not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("error", [TimeoutError("timed out " + TOKEN), ConnectionRefusedError(),
                                   http.client.RemoteDisconnected("gone")])
def test_a_timeout_or_broken_connection_answers_an_empty_404(monkeypatch, caplog, error):
    graph(monkeypatch, error=error)
    with caplog.at_level(logging.DEBUG):
        reply = client().get("/me/photo", headers=signed_in())
    assert_empty_miss(reply)
    assert all(TOKEN not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("token, extra", [
    (None, {}),
    ("", {}),
    ("not a token\r\nX-Injected: 1", {}),
    (TOKEN, {profile_photo.EXPIRES_HEADER: "2020-01-01T00:00:00.0000000Z"}),
], ids=["absent", "empty", "malformed", "expired"])  # an opaque token without dots is usable: see the test below
def test_without_a_usable_token_graph_is_never_called(monkeypatch, token, extra):
    stub = graph(monkeypatch, FakeResponse(200, JPEG, {"Content-Type": "image/jpeg"}))
    reply = client().get("/me/photo", headers=signed_in(token, **extra))
    assert_empty_miss(reply)
    assert stub.calls == []


def test_an_unauthenticated_caller_gets_the_sign_in_problem_page_and_no_call(monkeypatch):
    stub = graph(monkeypatch, FakeResponse(200, JPEG, {"Content-Type": "image/jpeg"}))
    reply = client().get("/me/photo", headers={profile_photo.TOKEN_HEADER: TOKEN})
    assert reply.status_code == client().get("/me", headers={profile_photo.TOKEN_HEADER: TOKEN}).status_code
    assert reply.status_code != 200 and not reply.content.startswith(profile_photo.JPEG_MAGIC)
    assert reply.headers["cache-control"] == "private, no-store"
    assert stub.calls == []


# ---------- the flag that makes a page ask for the photo ----------


def test_only_a_valid_credential_gets_an_opaque_photo_address():
    assert profile_photo.photo_session_tag({}, {}) is None
    assert profile_photo.photo_session_tag({profile_photo.TOKEN_HEADER: ""}, {}) is None
    tag = profile_photo.photo_session_tag(signed_in(), {})
    assert tag and TOKEN not in tag and TENANT_A not in tag and OBJECT_A not in tag
    assert profile_photo.photo_session_tag(signed_in(), {}) == tag


# ---------- the local stand-in ----------


def local_settings(monkeypatch, tmp_path):
    image = tmp_path / "alex.jpg"
    image.write_bytes(JPEG)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", f"alex={TENANT_A}:{OBJECT_A}:Alex;sam={TENANT_A}:{OBJECT_B}:Sam")
    monkeypatch.setenv("PORTAL_LOCAL_PHOTOS", f"alex={image}")


def test_local_stand_in_serves_each_local_user_their_own_photo_and_never_calls_graph(monkeypatch, tmp_path):
    local_settings(monkeypatch, tmp_path)
    stub = graph(monkeypatch, FakeResponse(200, PNG, {"Content-Type": "image/png"}))
    web = client()
    reply = web.get("/me/photo", cookies={"portal_local_user": "alex"}, headers={profile_photo.TOKEN_HEADER: TOKEN})
    assert reply.status_code == 200 and reply.content == JPEG
    assert_empty_miss(web.get("/me/photo", cookies={"portal_local_user": "sam"}, headers={profile_photo.TOKEN_HEADER: TOKEN}))
    assert profile_photo.photo_session_tag({}, {"portal_local_user": "alex"}) is not None
    assert profile_photo.photo_session_tag({profile_photo.TOKEN_HEADER: TOKEN}, {"portal_local_user": "sam"}) is None
    assert stub.calls == []


def test_local_stand_in_stops_the_app_starting_on_app_service(monkeypatch, tmp_path):
    # Only the photo setting is present, so the identity shim's own guard cannot be what stops the start.
    local_settings(monkeypatch, tmp_path)
    monkeypatch.delenv("PORTAL_LOCAL_IDENTITY")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("WEBSITE_SITE_NAME", "portal-test")
    with pytest.raises(RuntimeError, match="PORTAL_LOCAL_PHOTOS is set on App Service"):
        create_app()


@pytest.mark.parametrize("env", ["test", "production", ""])
def test_local_stand_in_stops_the_app_starting_outside_env_local(monkeypatch, tmp_path, env):
    local_settings(monkeypatch, tmp_path)
    monkeypatch.setenv("ENV", env)
    with pytest.raises(RuntimeError):
        create_app()
    assert profile_photo.local_photos() == {}


def test_a_token_that_is_not_a_jwt_is_still_sent_to_graph(monkeypatch):
    stub = graph(monkeypatch, FakeResponse(200, JPEG, {"Content-Type": "image/jpeg"}))
    opaque = "EwBIA8l6BAAUopaqueTokenWithNoDots+/abc=="
    reply = client().get("/me/photo", headers=signed_in(opaque))
    assert reply.status_code == 200
    [call] = stub.calls
    assert call["headers"]["Authorization"] == "Bearer " + opaque
