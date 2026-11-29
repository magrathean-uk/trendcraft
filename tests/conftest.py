# What it is for: gives every test run its own throwaway database, built with fresh role passwords, migrated and loaded with snapshot 1.
# What uses it: pytest loads it automatically before any test; every suite (database, route, design) shares the database it creates.
# What would break without it: tests would need a hand-made database and fixed passwords, and could touch real data.

import os
import secrets
import sys
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from app import cli, db

DEFAULT_ADMIN_URL = "postgresql:///postgres"
ACTIVE_CUSTOMER_A = "Larkspur & Vane LLP"
ACTIVE_CUSTOMER_B = "Ferncastle Accountants"

_test_database = {}


def patch_render_page(monkeypatch, replacement):
    """Swap render_page for the page-drawing modules: each one imported the name, so each one is patched."""
    for name, module in list(sys.modules.items()):
        if (name == "app.main" or name.startswith("app.web.")) and name != "app.web.render" and hasattr(module, "render_page"):
            monkeypatch.setattr(module, "render_page", replacement)


def pytest_configure(config):
    """Before any test module is imported: create the database and point the
    app's settings at it, so modules that read settings on import see it."""
    if config.option.collectonly:
        return
    admin_url = os.environ.get("ADMIN_DATABASE_URL") or DEFAULT_ADMIN_URL
    name = f"portal_test_{secrets.token_hex(4)}"
    app_url = make_conninfo(admin_url, user="portal_app", password=secrets.token_urlsafe(24), dbname=name)
    owner_url = make_conninfo(admin_url, user="portal_owner", password=secrets.token_urlsafe(24), dbname=name)
    os.environ.update(ADMIN_DATABASE_URL=admin_url, DATABASE_URL=app_url, OWNER_DATABASE_URL=owner_url)
    os.environ.setdefault("ENV", "test")
    cli.bootstrap(admin_url, app_url, owner_url)
    cli.migrate(owner_url)
    cli.reset(owner_url)
    _test_database.update(name=name, admin=admin_url, app=app_url, owner=owner_url,
                          superuser=make_conninfo(admin_url, dbname=name))


def pytest_unconfigure(config):
    """After the run: close the pool and drop the throwaway database."""
    db.close_pool()
    if not _test_database:
        return
    with psycopg.connect(_test_database["admin"], autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
            sql.Identifier(_test_database["name"])))


@pytest.fixture(scope="session")
def urls():
    """Connection URLs for this run: admin (maintenance database), superuser
    (the test database as the admin login), app and owner."""
    return dict(_test_database)


def connect(url):
    return psycopg.connect(url, autocommit=True, row_factory=dict_row)


@pytest.fixture
def app_conn(urls):
    """A brand-new portal_app connection (no setting has ever been made on it)."""
    with connect(urls["app"]) as conn:
        yield conn


@pytest.fixture
def owner_conn(urls):
    with connect(urls["owner"]) as conn:
        yield conn


@pytest.fixture
def admin_conn(urls):
    """A superuser connection to the test database, for the rolled-back write tests."""
    with connect(urls["superuser"]) as conn:
        yield conn


@contextmanager
def as_ops(conn):
    """One transaction on the given owner or app connection acting as portal_ops."""
    with conn.transaction():
        conn.execute("SET LOCAL ROLE portal_ops")
        yield conn


@pytest.fixture(scope="session")
def customers(urls):
    """Customer IDs by letter: A and B are the two active firms, C the dormant one."""
    with connect(urls["owner"]) as conn, as_ops(conn):
        by_name = {r["name"]: r["customer_id"] for r in conn.execute("SELECT name, customer_id FROM customers")}
        dormant = conn.execute("SELECT customer_id FROM customers WHERE status = 'dormant'").fetchone()["customer_id"]
    return {"A": by_name[ACTIVE_CUSTOMER_A], "B": by_name[ACTIVE_CUSTOMER_B], "C": dormant}


def make_identity():
    """A random tenant and object ID pair, generated per test. No real IDs."""
    return uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def member_of(urls):
    """Factory: a new user who is a member of the given customer (or of none).
    Returns (tenant_id, object_id, user_id)."""
    def make(customer_id=None, *, object_id=None):
        tenant_id = uuid.uuid4()
        object_id = object_id if object_id is not None else uuid.uuid4()
        with db.customer_request(tenant_id, object_id) as (_conn, user):
            pass
        if customer_id is not None:
            with connect(urls["owner"]) as conn, as_ops(conn):
                db.assign_user_to_customer(conn, user.user_id, customer_id)
        return tenant_id, object_id, user.user_id
    return make
