# What it is for: proves the database limits: web transactions bounded and a slow query answered with 503.
# What uses it: pytest, through ./check.sh, on every commit.
# What would break without it: a stalled database could hang a page again until the platform's own error page.
import uuid

from fastapi.testclient import TestClient

from app import db, main
from app.main import create_app
from app.web import middleware
from tests.web.test_request_flow import ALLOWED_TENANT


# ---------- database limits ----------


def test_the_pool_connects_with_a_timeout_and_keepalives():
    assert db.CONNECTION_SETTINGS["connect_timeout"] == 5
    assert db.CONNECTION_SETTINGS["keepalives"] == 1
    assert db.CONNECTION_SETTINGS["tcp_user_timeout"] == 15000
    with db.get_pool().connection() as conn:
        assert conn.info.get_parameters().get("connect_timeout") == "5"


def test_web_transactions_are_bounded_and_the_limits_end_with_them():
    pool = db.get_pool()
    with db.customer_request(ALLOWED_TENANT, uuid.uuid4()) as (conn, _user):
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "15s"
        assert conn.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "5s"
    with pool.connection() as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "0"
        assert conn.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "0"


def test_the_sync_transaction_keeps_no_web_limit_and_staff_pages_get_it():
    with db.ops_transaction() as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "0"
    with db.ops_transaction(web_request=True) as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "15s"


def test_a_slow_query_gets_the_503_page_with_retry_after(monkeypatch):
    monkeypatch.setattr(db, "WEB_STATEMENT_TIMEOUT_MS", 200)
    web = create_app()

    def slow():
        with db.customer_request(ALLOWED_TENANT, uuid.uuid4()) as (conn, _user):
            conn.execute("SELECT pg_sleep(3)")

    web.add_api_route("/slow", slow, methods=["GET"])
    reply = TestClient(web, raise_server_exceptions=False).get("/slow")
    assert reply.status_code == 503
    assert reply.headers["retry-after"] == "5"
    assert reply.headers["cache-control"] == "private, no-store"
    assert "Page unavailable" in reply.text and "QueryCanceled" not in reply.text
    assert reply.headers["content-security-policy"] == middleware.SECURITY_HEADERS["Content-Security-Policy"]
