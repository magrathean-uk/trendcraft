# What it is for: acceptance check 3: every route the app has, read from the app itself at run time, is either public or proves through HTTP that one customer cannot see another's data.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a new page or a changed query could show one customer another customer's rows, or reveal staff routes, and nothing would notice.
#
# How it works:
#   - Before the tests, every row of every customer gets a unique "canary" word added through the owner connection.
#   - List pages: customer A's page must contain A's own canary for that page and none of any other customer's.
#   - ID pages: A asking for B's ID, a random ID and a malformed ID get the same status and the same bytes.
#   - Staff routes: a customer gets exactly the not-found page; staff get through.
#   - A route in none of the lists below fails the suite.
import base64
import json
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from app import cli, data, db, identity
from app.main import create_app, experiment_mode_is_on
from checks.build_check import customer_tables
from tests.conftest import as_ops, connect

ALLOWED_TENANT = str(uuid.uuid4())
REFUSED_TENANT = str(uuid.uuid4())

# Routes anyone may open without signing in. Nothing on them depends on a customer.
PUBLIC_ROUTES = {"/healthz", "/healthz/", "/privacy", "/how-it-works", "/signed-out", "/favicon.ico", "/static"}

# Public only while the setting that adds them is on (both are off under the tests).
PUBLIC_ROUTES_WHEN_ON = {"/experiment/principal": experiment_mode_is_on, "/local/switch/{label}": identity.shim_is_enabled}

# Customer list pages, each with the tables whose own canary must appear on it.
LIST_ROUTES = {
    "/": ("customers", "account_managers"),
    "/orders": ("orders",),
    "/products": ("products",),
    "/people": ("people",),
    "/reports": ("programmes",),
    "/contact": ("account_managers",),
    "/me": ("customers",),
}

# Customer pages that take an ID, with the table the ID comes from.
ID_ROUTES = {"/orders/{order_id}": "orders"}

# Staff routes: everyone who is not staff gets the not-found page.
STAFF_ROUTES = {"/admin", "/admin/audit-rows", "/admin/assign", "/admin/remove", "/admin/simulate-change", "/admin/sync"}

# The column that carries the canary in each customer table. Numbers for order lines, which have no text.
CANARY_COLUMNS = {
    "customers": ("customer_id", "name"),
    "account_managers": ("manager_id", "full_name"),
    "people": ("person_id", "full_name"),
    "products": ("product_id", "name"),
    "orders": ("order_id", "purchase_order"),
    "programmes": ("programme_id", "name"),
    "order_lines": ("line_id", "quantity"),
}
# The screens show enrolment aggregates. Compare those with independent customer totals below
# and let the database suite check individual enrolments. Report programme names have their own canaries.
TABLES_WITHOUT_CANARY = {"enrolments"}


def live_routes():
    """One (method, path) pair for each method on each registered route."""
    for route in create_app().routes:
        for method in sorted(route.methods) if not isinstance(route, Mount) else ("GET",):
            yield method, route.path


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


def other_customers_canaries(canaries, customer_id):
    return [c for owner, tables in canaries.items() if owner != customer_id for words in tables.values() for c in words]


@pytest.fixture(scope="module")
def not_found_page(client, callers):
    """The reference not-found page: an address that does not exist, asked for by customer A."""
    reply = client.get("/no-such-page", headers=callers["A"])
    assert reply.status_code == 404
    return reply.content


# ---------------------------------------------------------------------------
# The lists themselves stay honest
# ---------------------------------------------------------------------------

def test_every_customer_table_carries_a_canary_or_is_explained(owner_conn):
    tables = {name for _, name in customer_tables(owner_conn)}
    expected = {f"public.{name}" for name in set(CANARY_COLUMNS) | TABLES_WITHOUT_CANARY}
    assert tables == expected


def test_every_listed_route_still_exists():
    """A stale entry would make the lists look more complete than they are."""
    paths = {path for _method, path in live_routes()}
    listed = (PUBLIC_ROUTES - {"/static"}) | set(LIST_ROUTES) | set(ID_ROUTES) | STAFF_ROUTES
    assert listed - paths == set()


def test_experiment_routes_are_absent_unless_the_setting_is_on():
    assert not experiment_mode_is_on()
    assert not [path for _method, path in live_routes() if path.startswith("/experiment")]


# ---------------------------------------------------------------------------
# One case per live route
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method,path", live_routes(), ids=lambda value: str(value))
def test_route_is_public_or_isolated(method, path, client, callers, canaries, customers, not_found_page):
    if path in PUBLIC_ROUTES or (path in PUBLIC_ROUTES_WHEN_ON and PUBLIC_ROUTES_WHEN_ON[path]()):
        check_public_route(client, method, path)
    elif path in LIST_ROUTES:
        assert method == "GET", f"{method} {path} has no customer route test"
        check_list_route(client, path, callers, canaries, customers)
    elif path in ID_ROUTES:
        assert method == "GET", f"{method} {path} has no customer route test"
        check_id_route(client, path, callers, canaries, customers, not_found_page)
    elif path in STAFF_ROUTES:
        check_staff_route(client, method, path, callers, not_found_page, customers)
    else:
        pytest.fail(f"{method} {path} is neither public nor covered by an isolation case")


def check_public_route(client, method, path):
    """Opens with no sign-in header at all."""
    if path == "/static":
        return
    reply = client.request(method, path, follow_redirects=False)
    assert reply.status_code < 400, f"{path} needs sign-in or fails: {reply.status_code}"


def check_list_route(client, path, callers, canaries, customers):
    for letter in ("A", "B"):
        reply = client.get(path, headers=callers[letter])
        assert reply.status_code == 200, f"{path} as {letter}: {reply.status_code}"
        assert reply.headers["cache-control"] == "private, no-store"
        own = canaries[customers[letter]]
        for table in LIST_ROUTES[path]:
            assert any(word in reply.text for word in own[table]), f"{path} as {letter} shows none of its own {table}"
        leaked = [word for word in other_customers_canaries(canaries, customers[letter]) if word in reply.text]
        assert leaked == [], f"{path} as {letter} shows another customer's rows: {leaked}"


def check_id_route(client, path, callers, canaries, customers, not_found_page):
    table = ID_ROUTES[path]
    key = CANARY_COLUMNS[table][0]
    own_id = first_id(table, key, customers["A"])
    other_id = first_id(table, key, customers["B"])
    parameter = path[path.index("{"):path.index("}") + 1]

    own = client.get(path.replace(parameter, str(own_id)), headers=callers["A"])
    assert own.status_code == 200
    assert any(word in own.text for word in canaries[customers["A"]][table])
    if table == "orders":
        lines = own.text.split('aria-labelledby="lines-heading"', 1)
        assert len(lines) == 2, "the order has no rendered lines"
        assert any(word in lines[1].split("</section>", 1)[0] for word in canaries[customers["A"]]["order_lines"])
    leaked = [word for word in other_customers_canaries(canaries, customers["A"]) if word in own.text]
    assert leaked == []

    others = {
        "another customer's ID": str(other_id),
        "another customer's ID in capitals": str(other_id).upper(),
        "a random ID": str(uuid.uuid4()),
        "a malformed ID": "not-an-id",
    }
    for label, value in others.items():
        reply = client.get(path.replace(parameter, value), headers=callers["A"])
        assert reply.status_code == 404, f"{label}: {reply.status_code}"
        assert reply.content == not_found_page, f"{label} gives a different page from a missing one"


def first_id(table, key, customer_id):
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        return conn.execute(f"SELECT {key} FROM {table} WHERE customer_id = %s ORDER BY {key} LIMIT 1",
                            [customer_id]).fetchone()[key]


def membership_form(path, callers, customers):
    if path not in ("/admin/assign", "/admin/remove"):
        return {}
    target = callers["unassigned" if path.endswith("/assign") else "B"]
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        user = conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [object_id_in(target)]).fetchone()
    return {"user_id": str(user["user_id"]), "customer_id": str(customers["B"])}


def membership_for(form):
    if not form:
        return None
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        return conn.execute("SELECT * FROM membership WHERE user_id = %s", [form["user_id"]]).fetchone()


def check_staff_route(client, method, path, callers, not_found_page, customers):
    same_site = {"Origin": "http://testserver"}
    form = membership_form(path, callers, customers)
    before = membership_for(form)
    if path == "/admin/remove":
        assert before and before["customer_id"] == customers["B"], "the removal must target a real membership"
    if path == "/admin/assign":
        assert before is None, "the assignment must target an unassigned user"
    for who in ("A", "B", "unassigned"):
        reply = client.request(method, path, headers={**callers[who], **same_site}, data=form, follow_redirects=False)
        assert membership_for(form) == before, f"{method} {path} as {who} changed a membership"
        assert reply.status_code == 404, f"{method} {path} as {who}: {reply.status_code}"
        assert reply.content == not_found_page, f"{method} {path} as {who} differs from the not-found page"
    # Staff get through. A form without an Origin stops at the cross-site check.
    staff = client.request(method, path, headers=callers["staff"], follow_redirects=False)
    assert staff.status_code == (200 if method == "GET" else 403), f"{method} {path} as staff: {staff.status_code}"
    assert staff.content != not_found_page


@pytest.mark.parametrize("method,path", [(m, p) for m, p in live_routes() if p in STAFF_ROUTES])
def test_staff_slash_variants_are_unknown(method, path, client, callers, not_found_page):
    for headers in callers.values():
        for suffix in ("/", "//"):
            reply = client.request(method, path + suffix, headers=headers, follow_redirects=False)
            assert (reply.status_code, reply.content) == (404, not_found_page)
            assert reply.headers["cache-control"] == "private, no-store"
            assert "location" not in reply.headers


def test_static_file_slash_variants_are_unknown(client, not_found_page):
    path = "/static/tokens.css"
    assert client.get(path).status_code == 200
    for suffix in ("/", "//"):
        reply = client.get(path + suffix, follow_redirects=False)
        assert (reply.status_code, reply.content) == (404, not_found_page)
        assert "location" not in reply.headers


# ---------------------------------------------------------------------------
# Counts: the overview's numbers cover only the customer's own rows
# ---------------------------------------------------------------------------

def test_overview_counts_only_the_customers_own_rows(member_of, customers, owner_conn):
    for letter in ("A", "B"):
        tenant_id, object_id, _user_id = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            shown = data.read_overview_metrics(conn)
        with as_ops(owner_conn):
            own = owner_conn.execute(
                """SELECT (SELECT count(*) FROM orders WHERE customer_id = %(c)s) AS orders,
                          (SELECT count(*) FROM orders WHERE customer_id = %(c)s
                               AND status IN ('confirmed', 'delivered', 'invoiced')) AS open_orders,
                          (SELECT count(*) FROM people WHERE customer_id = %(c)s AND kind = 'learner') AS learners,
                          (SELECT count(*) FROM programmes WHERE customer_id = %(c)s) AS programmes,
                          (SELECT round(100.0 * count(*) FILTER (WHERE status = 'completed') / nullif(count(*), 0))
                               FROM enrolments WHERE customer_id = %(c)s) AS completion_pct,
                          (SELECT round(avg(attendance_pct)) FROM enrolments WHERE customer_id = %(c)s) AS attendance_pct""",
                {"c": customers[letter]}).fetchone()
        assert own["orders"] > 0
        assert shown == own


def test_reports_count_only_the_customers_enrolled_learners(member_of, customers, owner_conn):
    for letter in ("A", "B"):
        tenant_id, object_id, _ = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            shown = data.read_reports_page(conn)["learners"]
        with as_ops(owner_conn):
            own = owner_conn.execute(
                "SELECT count(DISTINCT person_id) AS n FROM enrolments WHERE customer_id = %s",
                [customers[letter]]).fetchone()["n"]
        assert own > 0
        assert shown == own
