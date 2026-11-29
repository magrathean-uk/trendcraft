# What it is for: the shared set-up for the page tests that call the real app over HTTP: the allowed tenant, a test client, headers for a member of each customer, staff and an unassigned user, and a unique canary word on every row.
# What uses it: pytest loads it before every test in tests/web; the test files import its callers, canaries and helpers.
# What would break without it: each page test would build its own callers and client, and the isolation tests could not tell one customer's rows from another's.

import base64
import json
import os
import uuid

import pytest
from fastapi.testclient import TestClient

from app import cli, identity
from app.main import create_app
from tests.conftest import as_ops, connect


# Fixed rather than random: the test files import this module a second time under its package name, and both copies must name the same tenant.
ALLOWED_TENANT = str(uuid.uuid5(uuid.NAMESPACE_URL, "web-tests/allowed-tenant"))
REFUSED_TENANT = str(uuid.uuid5(uuid.NAMESPACE_URL, "web-tests/refused-tenant"))


# The column that carries the canary in each customer table. Numbers for order lines, which have no text.
CANARY_COLUMNS = {
    "customers": ("customer_id", "name"),
    "account_managers": ("manager_id", "full_name"),
    "people": ("person_id", "full_name"),
    "products": ("product_id", "name"),
    "orders": ("order_id", "reference"),
    "programmes": ("programme_id", "name"),
    "order_lines": ("line_id", "quantity"),
}


def header_for(tenant_id, object_id, first_name):
    claims = [{"typ": "tid", "val": str(tenant_id)}, {"typ": "oid", "val": str(object_id)},
              {"typ": "given_name", "val": first_name}]
    principal = {"auth_typ": "aad", "name_typ": "name", "role_typ": "roles", "claims": claims}
    return {identity.PRINCIPAL_HEADER: base64.b64encode(json.dumps(principal).encode()).decode()}


# ---------------------------------------------------------------------------
# Fixtures: the callers, the canaries and the client
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def allowed_tenants():
    previous = os.environ.get("PORTAL_ALLOWED_TENANTS")
    os.environ["PORTAL_ALLOWED_TENANTS"] = ALLOWED_TENANT
    yield
    if previous is None:
        os.environ.pop("PORTAL_ALLOWED_TENANTS", None)
    else:
        os.environ["PORTAL_ALLOWED_TENANTS"] = previous


@pytest.fixture(scope="module")
def client(allowed_tenants):
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.fixture(scope="module")
def callers(client, customers, urls):
    """Headers for: a member of A, a member of B, an unassigned user, staff with no membership."""
    made = {name: header_for(ALLOWED_TENANT, uuid.uuid4(), "Tester") for name in ("A", "B", "unassigned", "staff")}
    for headers in made.values():
        assert client.get("/me", headers=headers).status_code == 200  # first visit records the user
    with connect(urls["owner"]) as conn, as_ops(conn):
        for letter in ("A", "B"):
            object_id = object_id_in(made[letter])
            conn.execute("""INSERT INTO membership (user_id, customer_id)
                            SELECT user_id, %s FROM app_users WHERE object_id = %s""", [customers[letter], object_id])
        conn.execute("UPDATE app_users SET is_staff = true WHERE object_id = %s", [object_id_in(made["staff"])])
    return made


def object_id_in(headers):
    principal = json.loads(base64.b64decode(headers[identity.PRINCIPAL_HEADER]))
    return next(claim["val"] for claim in principal["claims"] if claim["typ"] == "oid")


@pytest.fixture(scope="module")
def canaries(urls):
    """Add a unique canary to every row of every customer table, per customer and table.
    Returns {customer_id: {table: [canary, ...]}}. Snapshot 1 is restored afterwards."""
    found = {}
    with connect(urls["owner"]) as conn, as_ops(conn):
        for table, (key, column) in CANARY_COLUMNS.items():
            for number, row in enumerate(conn.execute(f"SELECT {key}, customer_id FROM {table}").fetchall()):
                if column == "quantity":
                    quantity = 870000 + number
                    canary = f"{quantity:,}"
                    conn.execute(f"UPDATE {table} SET quantity = %s WHERE {key} = %s", [quantity, row[key]])
                else:
                    canary = "cnry" + uuid.uuid4().hex[:12]
                    conn.execute(f"UPDATE {table} SET {column} = {column} || ' ' || %s WHERE {key} = %s",
                                 [canary, row[key]])
                found.setdefault(row["customer_id"], {}).setdefault(table, []).append(canary)
    yield found
    cli.reset(urls["owner"])


@pytest.fixture(scope="module")
def not_found_page(client, callers):
    """The reference not-found page: an address that does not exist, asked for by customer A."""
    reply = client.get("/no-such-page", headers=callers["A"])
    assert reply.status_code == 404
    return reply.content


@pytest.fixture(scope="module")
def not_found_for(client):
    """The reference not-found page for whoever sends these headers: an address that does not exist. A signed-in
    person keeps their own shell on it, so each person's not-found answers are compared with their own reference."""
    found = {}

    def reference(headers):
        key = tuple(sorted(headers.items()))
        if key not in found:
            reply = client.get("/no-such-page", headers=headers)
            assert reply.status_code == 404
            found[key] = reply.content
        return found[key]
    return reference


def first_id(table, key, customer_id):
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        return conn.execute(f"SELECT {key} FROM {table} WHERE customer_id = %s ORDER BY {key} LIMIT 1",
                            [customer_id]).fetchone()[key]
