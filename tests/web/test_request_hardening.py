# What it is for: proves the request path's response rules: security headers, static caching, robots.txt and the 503 page.
# What uses it: pytest, through ./check.sh, on every commit.
# What would break without it: a header, a cache rule or the 503 page could quietly disappear before the demo.
import uuid

import psycopg_pool
import pytest
from fastapi.testclient import TestClient

from app import db, main, paths
from app.main import create_app
from app.web import render
from app.web import middleware
from tests.web.test_request_flow import ALLOWED_TENANT, header_for


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", ALLOWED_TENANT)
    for name in ("PORTAL_NEXT_SESSION", "PORTAL_CONTACT_OVERRIDE", "PORTAL_LOCAL_IDENTITY"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app(), raise_server_exceptions=False)


def a_person():
    return header_for(ALLOWED_TENANT, uuid.uuid4())


# ---------- security headers ----------


def test_every_kind_of_response_carries_the_security_headers(client):
    web = create_app()

    def explode():
        raise ValueError("boom")

    web.add_api_route("/boom", explode, methods=["GET"])
    crashing = TestClient(web, raise_server_exceptions=False)
    too_large = client.post("/switch", content=b"x" * (middleware.FORM_BODY_LIMIT + 1),
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    replies = [client.get("/faq"), client.get("/nowhere"), client.get("/orders"), client.get("/robots.txt"),
               client.get("/static/app.css"), crashing.get("/boom"), too_large]
    assert [r.status_code for r in replies] == [200, 404, 401, 200, 200, 500, 413]
    for reply in replies:
        for name, value in middleware.SECURITY_HEADERS.items():
            assert reply.headers.get_list(name) == [value], (reply.url, name)
    policy = middleware.SECURITY_HEADERS["Content-Security-Policy"]
    assert "script-src 'self';" in policy and "frame-ancestors 'none'" in policy
    assert "img-src 'self';" in policy and "data:" not in policy
    assert "object-src 'none'" in policy and "base-uri 'none'" in policy
    assert "'unsafe-inline'" not in policy.split("style-src")[0], "scripts must stay free of inline exceptions"


def test_the_templates_have_no_inline_script_or_event_handler_for_the_policy_to_block():
    import re
    for path in paths.APP_DIR.joinpath("templates").glob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*\ssrc=)", text), path.name
        assert not re.search(r"\son[a-z]+\s*=|javascript:", text), path.name


# ---------- no compression, and static caching ----------


def test_the_app_does_not_compress_its_own_responses(client):
    for path in ("/faq", render.static_url("app.css")):
        reply = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert "content-encoding" not in reply.headers and "vary" not in reply.headers


def test_static_files_are_cached_for_a_year_only_under_their_current_fingerprint(client):
    current = client.get(render.static_url("app.js"))
    assert current.headers["cache-control"] == "public, max-age=31536000, immutable"
    stale = client.get("/static/app.js?v=0000000000000000")
    assert stale.headers["cache-control"] == "public, max-age=3600"
    bare = client.get("/static/app.js")
    assert bare.headers["cache-control"] == "public, max-age=3600"
    again = client.get(render.static_url("app.js"), headers={"If-None-Match": current.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"].endswith("immutable")
    assert client.get("/static/nothing.css").headers.get("cache-control") != "public, max-age=31536000, immutable"


# ---------- robots.txt ----------


def test_robots_txt_disallows_everything(client):
    reply = client.get("/robots.txt")
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/plain")
    assert reply.text == "User-agent: *\nDisallow: /\n"


# ---------- the 503 page ----------


@pytest.mark.parametrize("problem", [psycopg_pool.PoolTimeout("no connection"), psycopg_pool.PoolClosed("closed")])
def test_an_unreachable_database_gets_the_503_page_with_retry_after(client, monkeypatch, problem):
    def unreachable(*args, **kwargs):
        raise problem

    monkeypatch.setattr(db, "customer_request", unreachable)
    reply = client.get("/orders", headers=a_person())
    assert reply.status_code == 503
    assert reply.headers["retry-after"] == "5"
    assert "Page unavailable" in reply.text


def test_other_crashes_stay_500_without_retry_after(client, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("a bug")

    monkeypatch.setattr(db, "customer_request", broken)
    reply = client.get("/orders", headers=a_person())
    assert reply.status_code == 500 and "retry-after" not in reply.headers
