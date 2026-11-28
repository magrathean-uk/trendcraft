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
import datetime
import json
import os
import re
import uuid
from html import escape, unescape
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from app import cli, data, db, identity
from app.dates import short_date
from app.main import create_app, lead_programme, orders_values, overview_figures, overview_programmes, reports_values
from checks.build_check import customer_tables
from tests.conftest import as_ops, connect

ALLOWED_TENANT = str(uuid.uuid4())
REFUSED_TENANT = str(uuid.uuid4())


def test_paid_spend_receipt_returns_to_the_source(client, callers, customers, owner_conn):
    headers = callers["A"]
    register = client.get("/orders", headers=headers)
    source = re.search(
        r'id="(paid-spend-([a-f0-9-]{36}|other)-([a-f0-9-]{36}))" href="([^"]+)"',
        register.text,
    )
    assert source
    target, course_id, order_id, href = source.groups()
    receipt = client.get(unescape(href), headers=headers)
    expected = f"/orders?paid_source={target}#{target}"
    assert f'href="{expected}"' in receipt.text
    assert f'class="back-link press" href="/orders#order-{order_id}"' in receipt.text
    assert f'class="text-link press catalogue-paid-return" href="{expected}"' in receipt.text
    assert ">Back to paid spend</a>" in receipt.text
    restored = client.get(f"/orders?paid_source={target}", headers=headers)
    assert f'id="{target}"' in restored.text
    missing = client.get(f"/orders/{order_id}?paid_course={uuid.uuid4()}", headers=headers)
    assert f'href="/orders#order-{order_id}"' in missing.text
    malformed = client.get(f"/orders/{order_id}?paid_course=unexpected", headers=headers)
    assert f'href="/orders#order-{order_id}"' in malformed.text
    overview = client.get(f"/orders/{order_id}?from=overview&paid_course={course_id}", headers=headers)
    assert 'class="back-link press" href="/"' in overview.text
    foreign_order = first_id("orders", "order_id", customers["B"])
    foreign = client.get(f"/orders/{foreign_order}?paid_course={course_id}", headers=headers)
    absent = client.get(f"/orders/{uuid.uuid4()}?paid_course={course_id}", headers=headers)
    assert foreign.status_code == absent.status_code == 404
    assert foreign.content == absent.content

    with as_ops(owner_conn):
        duplicate_order = owner_conn.execute(
            """INSERT INTO orders (customer_id, reference, ordered_on, status, purchase_order)
               VALUES (%s, %s, %s, 'paid', 'PO-DUPLICATE') RETURNING order_id""",
            [customers["A"], f"SO-{uuid.uuid4()}", datetime.date(2026, 1, 1)],
        ).fetchone()["order_id"]
        owner_conn.execute(
            """INSERT INTO order_lines (customer_id, order_id, product_id, quantity, unit_price_pence)
               VALUES (%s, %s, %s, 1, 100)""",
            [customers["A"], duplicate_order, course_id],
        )
    try:
        grouped = client.get(f"/orders?paid_source={target}", headers=headers)
        assert re.search(
            r'<details class="learning-role catalogue-paid-spend-sources" open>.*?'
            + re.escape(f'id="{target}"'),
            grouped.text,
            re.S,
        )
        assert f'href="{expected}"' in client.get(unescape(href), headers=headers).text
        ordinary = client.get("/orders", headers=headers)
        assert '<details class="learning-role catalogue-paid-spend-sources" open>' not in ordinary.text
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("DELETE FROM order_lines WHERE order_id = %s", [duplicate_order])
            owner_conn.execute("DELETE FROM orders WHERE order_id = %s", [duplicate_order])


def test_paid_spend_groups_recorded_lines_and_excludes_unpaid_orders():
    def order(status, lines):
        return {
            "order_id": uuid.uuid4(),
            "reference": "SO-EXAMPLE",
            "ordered_on": datetime.date(2026, 1, 1),
            "status": status,
            "total_pence": sum((line.get("quantity") or 0) * (line.get("unit_price_pence") or 0) for line in lines),
            "purchase_lines": lines,
        }

    def line(product_id, name, quantity, price):
        return {"product_id": product_id, "name": name, "quantity": quantity, "unit_price_pence": price}

    paid = order("paid", [
        line("tax", "Corporate Tax", 9, 41000),
        line("deal", "Deal Structuring", 1, 156000),
        line("excel", "Advanced Excel", 1, 134000),
    ])
    duplicate = order("paid", [line("tax", "Corporate Tax", 2, 25)])
    paid_line_id = uuid.uuid4()
    duplicate_line_id = uuid.uuid4()
    paid["purchase_lines"][0]["line_id"] = paid_line_id
    duplicate["purchase_lines"][0]["line_id"] = duplicate_line_id
    unpaid = order("confirmed", [line("tax", "Corporate Tax", 100, 41000)])
    zero = order("paid", [line("free", "No charge", 1, 0)])
    values = orders_values([paid, duplicate, unpaid, zero])
    assert values["paid_spend_total"] == "6,590.50"
    assert [(item["name"], item["amount"]) for item in values["paid_spend"]] == [
        ("Corporate Tax", "3,690.50"), ("Deal Structuring", "1,560"), ("Advanced Excel", "1,340")
    ]
    tax_sources = values["paid_spend"][0]["sources"]
    assert [source["amount"] for source in tax_sources] == ["3,690", "0.50"]
    assert [source["href"] for source in tax_sources] == [
        f"/orders/{paid['order_id']}?paid_course=tax#line-{paid_line_id}",
        f"/orders/{duplicate['order_id']}?paid_course=tax#line-{duplicate_line_id}"
    ]
    two_lines = order("paid", [line("tax", "Corporate Tax", 1, 100), line("tax", "Corporate Tax", 2, 100)])
    for purchase_line in two_lines["purchase_lines"]:
        purchase_line["line_id"] = uuid.uuid4()
    assert orders_values([two_lines])["paid_spend"][0]["sources"][0]["href"] == f"/orders/{two_lines['order_id']}?paid_course=tax"
    two_lines["purchase_lines"] = two_lines["purchase_lines"][:1]
    two_lines["total_pence"] = 100
    two_lines["purchase_lines"][0]["line_id"] = "not-a-uuid"
    assert orders_values([two_lines])["paid_spend"][0]["sources"][0]["href"] == f"/orders/{two_lines['order_id']}?paid_course=tax"
    assert all(source["label"] == "SO-EXAMPLE" for source in tax_sources)
    assert all(source["date"] == "1\u00a0Jan\u00a02026" for source in tax_sources)
    assert all(source["target"] == f"paid-spend-tax-{order_id}" for source, order_id in
               zip(tax_sources, (paid["order_id"], duplicate["order_id"])))
    assert orders_values([unpaid, zero])["paid_spend"] == []
    unnamed = order("paid", [line("unnamed", "", 1, 250)])
    unnamed["ordered_on"] = None
    unnamed["purchase_order"] = "  "
    assert orders_values([unnamed])["paid_spend"][0]["name"] == "Unnamed course"
    unnamed_source = orders_values([unnamed])["paid_spend"][0]["sources"][0]
    assert unnamed_source["label"] == "SO-EXAMPLE" and unnamed_source["date"] == "–"
    assert unnamed_source["href"] == f"/orders/{unnamed['order_id']}?paid_course=unnamed"
    incomplete = order("paid", [line(None, "Missing course", 1, 100)])
    assert orders_values([paid, incomplete])["paid_spend"] == []

    many = order("paid", [line(str(i), f"Course {i}", 1, i) for i in range(1, 7)])
    for purchase_line in many["purchase_lines"]:
        purchase_line["line_id"] = uuid.uuid4()
    assert [(item["name"], item["amount"]) for item in orders_values([many])["paid_spend"]] == [
        ("Course 6", "0.06"), ("Course 5", "0.05"), ("Course 4", "0.04"), ("Other courses", "0.06")
    ]
    other_source = orders_values([many])["paid_spend"][-1]["sources"]
    assert len(other_source) == 1
    assert other_source[0]["amount"] == "0.06"
    assert other_source[0]["href"] == f"/orders/{many['order_id']}?paid_course=other"
    assert other_source[0]["target"] == f"paid-spend-other-{many['order_id']}"

    leaders = order("paid", [line(str(i), f"Leader {i}", 1, 1000 + i) for i in range(3)])
    newer = order("paid", [line("small", "Small", 1, 10)])
    older = order("paid", [line("larger", "Larger", 1, 20)])
    newer["reference"] = "SO-NEW"
    older["reference"] = "SO-OLD"
    other_source = orders_values([leaders, newer, older])["paid_spend"][-1]["sources"]
    assert [source["reference"] for source in other_source] == ["SO-NEW", "SO-OLD"]

# Routes anyone may open without signing in. Nothing on them depends on a customer.
PUBLIC_ROUTES = {"/healthz", "/healthz/", "/privacy", "/faq", "/how-it-works", "/signed-out", "/favicon.ico", "/robots.txt", "/static"}

# Public only while the setting that adds it is on (off under the tests).
PUBLIC_ROUTES_WHEN_ON = {"/local/switch/{label}": identity.shim_is_enabled}

# Customer list pages, each with the tables whose own canary must appear on it.
LIST_ROUTES = {
    "/": ("customers", "account_managers"),
    "/orders": ("orders", "products"),
    "/products": ("products",),
    "/people": ("people",),
    "/reports": ("programmes",),
    "/contact": ("account_managers",),
    "/me": ("customers",),
}

# Customer pages that take an ID, with the table the ID comes from.
ID_ROUTES = {
    "/orders/{order_id}": "orders",
    "/orders/{order_id}/document.pdf": "orders",
    "/products/{product_id}": "products",
    "/people/{person_id}": "people",
    "/programmes/{programme_id}": "programmes",
}

# Staff routes: everyone who is not staff gets the not-found page.
STAFF_ROUTES = {"/admin", "/admin/audit-rows", "/admin/assign", "/admin/access",
                "/admin/simulate-change", "/admin/sync"}

# Customer forms that name a customer: naming one the caller holds no membership for must change nothing and get
# exactly the not-found page.
SWITCH_ROUTES = {"/switch"}

# The caller's own data from outside the database (the Microsoft photo): no customer data, no parameter, sign-in needed.
SELF_ROUTES = {"/me/photo"}
PHOTO_ROUTES = {"/people/{person_id}/photo"}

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
    listed = (PUBLIC_ROUTES - {"/static"}) | set(LIST_ROUTES) | set(ID_ROUTES) | STAFF_ROUTES | SWITCH_ROUTES
    assert listed - paths == set()


# ---------------------------------------------------------------------------
# One case per live route
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("query", "back_href", "back_label", "active_href"),
    [
        ("", "/orders", "Orders", "/orders"),
        ("?from=overview", "/", "Overview", "/"),
        ("?from=unknown", "/orders", "Orders", "/orders"),
    ],
    ids=("orders-list", "overview", "unknown-source"),
)
def test_order_detail_back_destination_matches_exact_overview_context(
        query, back_href, back_label, active_href, client, callers):
    overview = client.get("/", headers=callers["A"])
    assert overview.status_code == 200
    overview_hrefs = re.findall(r'href="(/orders/[^\"]+\?from=overview)"', overview.text)
    assert overview_hrefs, "Overview order links must carry their return context"
    order_href, separator, _context = overview_hrefs[0].partition("?")
    assert separator

    orders = client.get("/orders", headers=callers["A"])
    assert orders.status_code == 200
    order_target = "order-" + order_href.rsplit("/", 1)[-1]
    assert f'href="{order_href}" id="{order_target}"' in orders.text
    assert f'href="{order_href}?from=overview"' not in orders.text

    detail = client.get(order_href + query, headers=callers["A"])
    assert detail.status_code == 200
    back_link = detail.text.split('<a class="back-link press"', 1)[1].split("</a>", 1)[0]
    expected_back = f"{back_href}#{order_target}" if back_href == "/orders" else back_href
    assert f'href="{expected_back}"' in back_link
    assert f"<span>{back_label}</span>" in back_link
    for nav_class in ("nav-item", "tab"):
        for href in ("/", "/orders"):
            marker = f'class="{nav_class} press" href="{href}" aria-current="page"'
            assert (marker in detail.text) == (href == active_href)


def test_who_am_i_lights_the_allowed_source_and_no_tab_otherwise(client, callers):
    cases = [("", None), ("?from=overview", "/"), ("?from=orders", "/orders"), ("?from=products", "/products"),
             ("?from=people", "/people"), ("?from=reports", "/reports"), ("?from=admin", None), ("?from=unknown", None)]
    nav_hrefs = ("/", "/orders", "/products", "/people", "/reports")
    for query, active_href in cases:
        reply = client.get("/me" + query, headers=callers["A"])
        assert reply.status_code == 200
        # My account is reached from the account menu; the tab it came from stays lit, and the help links carry it.
        # Reached any other way, it belongs to no section, so no tab is lit and the help links carry none.
        if active_href is None:
            assert '/privacy?from=account"' in reply.text
        else:
            section = active_href.strip("/") or "overview"
            assert f'/privacy?from=account&amp;section={section}"' in reply.text
        for nav_class in ("nav-item", "tab"):
            for href in nav_hrefs:
                marker = f'class="{nav_class} press" href="{href}" aria-current="page"'
                assert (marker in reply.text) == (href == active_href)


@pytest.mark.parametrize("method,path", live_routes(), ids=lambda value: str(value))
def test_route_is_public_or_isolated(method, path, client, callers, canaries, customers, not_found_page,
                                     not_found_for):
    if path == "/owner/sign-in":
        assert client.request(method, path, follow_redirects=False).status_code == 404
    elif path in PUBLIC_ROUTES or (path in PUBLIC_ROUTES_WHEN_ON and PUBLIC_ROUTES_WHEN_ON[path]()):
        check_public_route(client, method, path)
    elif path in LIST_ROUTES:
        assert method == "GET", f"{method} {path} has no customer route test"
        check_list_route(client, path, callers, canaries, customers)
    elif path in ID_ROUTES:
        assert method == "GET", f"{method} {path} has no customer route test"
        check_id_route(client, path, callers, canaries, customers, not_found_page)
    elif path in PHOTO_ROUTES:
        assert method == "GET"
        check_person_photo_route(client, callers, customers)
    elif path in STAFF_ROUTES:
        check_staff_route(client, method, path, callers, not_found_for, customers)
    elif path in SWITCH_ROUTES:
        assert method == "POST", f"{method} {path} has no switch route test"
        check_switch_route(client, path, callers, canaries, customers, not_found_for)
    elif path in SELF_ROUTES:
        assert method == "GET", f"{method} {path} has no self route test"
        check_self_route(client, path, callers)
    else:
        pytest.fail(f"{method} {path} is neither public nor covered by an isolation case")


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
    if path.endswith("/document.pdf"):
        assert own.headers["content-type"] == "application/pdf"
        assert own.headers["cache-control"] == "private, no-store"
        assert own.headers["content-disposition"].startswith("attachment;")
        assert own.content.startswith(b"%PDF-")
        for value in (str(other_id), str(other_id).upper(), str(uuid.uuid4()), "not-an-id"):
            reply = client.get(path.replace(parameter, value), headers=callers["A"])
            assert (reply.status_code, reply.content) == (404, not_found_page)
        assert client.get(path.replace(parameter, str(own_id))).status_code >= 400
        return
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


def check_person_photo_route(client, callers, customers):
    own_id = first_id("people", "person_id", customers["A"])
    other_id = first_id("people", "person_id", customers["B"])
    png = b"\x89PNG\r\n\x1a\n" + b"test-image"
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        conn.execute(
            "UPDATE people SET directory_tenant_id = %s, directory_object_id = %s, "
            "directory_display_name = %s, directory_photo = %s, directory_photo_type = %s WHERE person_id = %s",
            [uuid.uuid4(), uuid.uuid4(), "Directory Person", png, "image/png", own_id],
        )
    response = client.get(f"/people/{own_id}/photo", headers=callers["A"])
    assert response.status_code == 200 and response.content == png
    assert response.headers["cache-control"] == "private, no-store"
    hidden = client.get(f"/people/{own_id}/photo", headers=callers["B"])
    missing = client.get(f"/people/{uuid.uuid4()}/photo", headers=callers["B"])
    assert (hidden.status_code, hidden.content) == (missing.status_code, missing.content) == (404, b"")
    assert client.get(f"/people/{other_id}/photo", headers=callers["A"]).content == b""
    assert "Directory Person" in client.get("/people", headers=callers["A"]).text
    assert "Directory Person" not in client.get("/people", headers=callers["B"]).text
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        conn.execute("UPDATE people SET directory_tenant_id = NULL, directory_object_id = NULL, "
                     "directory_display_name = NULL, directory_photo = NULL, directory_photo_type = NULL "
                     "WHERE person_id = %s", [own_id])


def check_self_route(client, path, callers):
    """Signed out: the same answer as My account. Signed in without a Graph token (as here): an empty, uncached 404
    that holds nothing of any customer's."""
    assert client.get(path).status_code == client.get("/me").status_code >= 400
    for letter in ("A", "B"):
        reply = client.get(path, headers=callers[letter])
        assert reply.status_code == 404 and reply.content == b"", f"{path} as {letter}: {reply.status_code}"
        assert reply.headers["cache-control"] == "private, no-store"


def check_switch_route(client, path, callers, canaries, customers, not_found_for):
    """Each member names the other customer, a random ID and a malformed one: the not-found page every time, and
    their next page still shows only their own customer's canaries."""
    same_site = {"Origin": "http://testserver"}
    for me, other in (("A", "B"), ("B", "A")):
        for value in (str(customers[other]), str(uuid.uuid4()), "not-an-id"):
            reply = client.post(path, data={"customer_id": value, "return_to": "/orders"},
                                headers={**callers[me], **same_site}, follow_redirects=False)
            assert (reply.status_code, reply.content) == (404, not_found_for(callers[me])), f"{me} switching to {value}"
        page = client.get("/orders", headers=callers[me]).text
        assert any(c in page for c in canaries[customers[me]]["orders"]), f"{me} lost its own orders"
        assert not any(c in page for c in canaries[customers[other]]["orders"]), f"{me} sees {other}'s orders"


def membership_form(path, callers, customers):
    if path not in ("/admin/assign", "/admin/access"):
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


def check_staff_route(client, method, path, callers, not_found_for, customers):
    same_site = {"Origin": "http://testserver"}
    form = membership_form(path, callers, customers)
    before = membership_for(form)
    if path == "/admin/assign":
        assert before is None, "the assignment must target an unassigned user"
    for who in ("A", "B", "unassigned"):
        reply = client.request(method, path, headers={**callers[who], **same_site}, data=form, follow_redirects=False)
        assert membership_for(form) == before, f"{method} {path} as {who} changed a membership"
        assert reply.status_code == 404, f"{method} {path} as {who}: {reply.status_code}"
        assert reply.content == not_found_for(callers[who]), f"{method} {path} as {who} differs from the not-found page"
    # Staff get through. A form without an Origin stops at the cross-site check.
    staff = client.request(method, path, headers=callers["staff"], follow_redirects=False)
    assert staff.status_code == (200 if method == "GET" else 403), f"{method} {path} as staff: {staff.status_code}"
    assert staff.content != not_found_for(callers["staff"])


@pytest.mark.parametrize("method,path", [(m, p) for m, p in live_routes() if p in STAFF_ROUTES])
def test_staff_slash_variants_are_unknown(method, path, client, callers, not_found_for):
    for headers in callers.values():
        for suffix in ("/", "//"):
            reply = client.request(method, path + suffix, headers=headers, follow_redirects=False)
            assert (reply.status_code, reply.content) == (404, not_found_for(headers))
            assert reply.headers["cache-control"] == "private, no-store"
            assert "location" not in reply.headers


def test_static_file_slash_variants_are_unknown(client, not_found_for):
    path = "/static/tokens.css"
    assert client.get(path).status_code == 200
    for suffix in ("/", "//"):
        reply = client.get(path + suffix, follow_redirects=False)
        assert (reply.status_code, reply.content) == (404, not_found_for({}))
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


def test_overview_programmes_exclude_inactive_and_handle_zero_enrolments(monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)
    programmes = [
        {"name": "Finished", "reference": "PG-DONE", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 11, 25), "enrolled": 1, "completed": 1, "in_progress": 0, "attendance_pct": 100},
        {"name": "Future", "reference": "PG-FUTURE", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 11, 27),
         "ends_on": datetime.date(2026, 12, 1), "enrolled": 1, "completed": 0, "in_progress": 1, "attendance_pct": None},
    ]
    assert overview_programmes(programmes) == []

    programmes.extend([
        {"name": "Zero enrolments", "reference": "PG-ZERO", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 11, 27), "enrolled": 0, "completed": 0, "in_progress": 0, "attendance_pct": None},
        {"name": "Accounting Fundamentals", "reference": "PG-ACCOUNTS", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 12, 18), "enrolled": 14, "completed": 7, "in_progress": 7, "withdrawn": 0, "attendance_pct": 83},
        {"name": "Winter cohort", "reference": "PG-WINTER", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 11, 1),
         "ends_on": datetime.date(2027, 1, 3), "enrolled": 10, "completed": 4, "in_progress": 1, "attendance_pct": None},
    ])
    running = overview_programmes(programmes)
    assert [programme["reference"] for programme in running] == ["PG-ZERO", "PG-ACCOUNTS", "PG-WINTER"]
    assert running[0]["completion_text"] == "No learners enrolled"
    assert running[0]["follow_up_text"] is None
    assert running[0]["attendance"] is None
    assert running[0]["register"] is None
    assert running[1]["completion_text"] == "7 of 14"
    assert running[1]["follow_up_text"] == "7 learners in progress"
    assert running[1]["register"] == (7, 7, 0)
    assert reports_values([{**programmes[3], "average_score": None}], 14)["programmes"][0]["register"] == (7, 7, 0)
    assert running[2]["follow_up_text"] == "1 learner in progress"
    assert running[2]["register"] is None


def test_overview_and_reports_follow_up_the_same_programme(monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)
    common = {"starts_on": datetime.date(2026, 1, 12), "ends_on": datetime.date(2026, 12, 18), "withdrawn": 0,
              "attendance_pct": 80, "average_score": None}
    programmes = [
        {**common, "name": "Valuation Essentials", "reference": "PG-A", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 9, 5), "enrolled": 15, "completed": 12, "in_progress": 3},
        {**common, "name": "Accounting Fundamentals", "reference": "PG-B", "programme_id": uuid.uuid4(),
         "enrolled": 14, "completed": 7, "in_progress": 7},
        {**common, "name": "Nobody in progress", "reference": "PG-C", "programme_id": uuid.uuid4(),
         "ends_on": datetime.date(2026, 12, 1), "enrolled": 2, "completed": 2, "in_progress": 0},
    ]
    # One order on both pages: ending soonest first, then by name, whatever order the programmes were read in.
    expected = ["Nobody in progress", "Accounting Fundamentals", "Valuation Essentials"]
    running = overview_programmes(programmes)
    assert [programme["name"] for programme in running] == expected
    report = reports_values(programmes, 31)
    assert [programme["name"] for programme in report["programmes"]] == expected
    assert lead_programme(running)["name"] == report["primary_report"]["name"] == "Accounting Fundamentals"

    # The figures count across every running programme, so they never repeat one programme's section.
    figures = {figure["label"]: figure for figure in overview_figures(running, 84)}
    assert (figures["In progress"]["value"], figures["In progress"]["unit"]) == ("10", "learners")
    assert (figures["Completed"]["value"], figures["Completed"]["unit"]) == ("21", "of 31")
    assert figures["Average attendance"]["value"] == "84%"
    assert figures["Days left"]["value"] == str(running[0]["handover"]["remaining_days"])
    assert all(not figure.get("note") for figure in overview_figures([], None)[:2])


def test_reports_omit_course_photography(client, callers):
    page = client.get("/reports", headers=callers["A"])
    assert page.status_code == 200
    assert "<img" not in page.text
    assert "Accounting Fundamentals 2026" in page.text


def test_recent_overview_orders_show_the_three_latest_orders_with_their_course_names(member_of, customers):
    tenant_id, object_id, _user_id = member_of(customers["A"])
    with db.customer_request(tenant_id, object_id) as (conn, _user):
        orders = data.read_orders(conn)
        recent = data.read_recent_orders(conn)
        assert len(recent) == 3
        assert [order["order_id"] for order in recent] == [order["order_id"] for order in orders[:3]]
        for order in orders:
            lines = data.read_order(conn, order["order_id"])["lines"]
            assert order["product_names"] == sorted({line["product_name"] for line in lines})
            assert order["product_ids"] == [line["product_id"] for line in lines]
            assert sorted((line["name"], line["quantity"]) for line in order["purchase_lines"]) == sorted(
                (line["product_name"], line["quantity"]) for line in lines)


def test_order_register_shows_course_names_without_thumbnails(client, callers):
    page = client.get("/orders", headers=callers["A"])
    assert page.status_code == 200
    row = next(row for row in re.findall(r'<a class="row catalogue-order-row\b.*?</a>', page.text, re.S)
               if "SO-73EQ97" in row)
    names = re.findall(r'<span class="catalogue-purchase-name">([^<]+)</span>', row)
    assert len(names) == 2
    assert "<img" not in row
    assert re.fullmatch(r"Accounting Fundamentals(?: cnry[0-9a-f]{12})?", names[0])
    assert re.fullmatch(r"Corporate Finance for Lawyers(?: cnry[0-9a-f]{12})?", names[1])


def test_order_register_keeps_booked_quantities_when_catalogue_format_changes(client, callers, urls):
    def order_line(page):
        assert page.status_code == 200
        # The counts are the figures'; the head line does not repeat them.
        assert '<p class="head-meta">&nbsp;</p>' in page.text
        row = next(row for row in re.findall(r'<a class="row catalogue-order-row\b.*?</a>', page.text, re.S)
                   if "SO-73EQ97" in row)
        assert "Accounting Fundamentals" in row
        assert "PO-89635" in row
        return row

    original_row = order_line(client.get("/orders", headers=callers["A"]))
    original_quantity = re.search(r'<span class="catalogue-purchase-quantity">([\d,]+ units?)</span>', original_row)
    assert original_quantity is not None
    with connect(urls["owner"]) as conn, as_ops(conn):
        original = conn.execute("SELECT customer_id, format FROM products WHERE reference = %s",
                                ["PR-KVMYPE"]).fetchone()
        conn.execute("UPDATE products SET format = %s WHERE customer_id = %s AND reference = %s",
                     ["E-learning, PER-SEAT", original["customer_id"], "PR-KVMYPE"])
    try:
        updated_row = order_line(client.get("/orders", headers=callers["A"]))
        assert "E-learning, PER-SEAT" in updated_row
        assert original_quantity.group(0) in updated_row
    finally:
        with connect(urls["owner"]) as conn, as_ops(conn):
            conn.execute("UPDATE products SET format = %s WHERE customer_id = %s AND reference = %s",
                         [original["format"], original["customer_id"], "PR-KVMYPE"])


def test_brindlemoor_order_register_shows_course_names_without_thumbnails(client, urls):
    headers = header_for(ALLOWED_TENANT, uuid.uuid4(), "Tester")
    assert client.get("/me", headers=headers).status_code == 200
    with connect(urls["owner"]) as conn, as_ops(conn):
        conn.execute("""INSERT INTO membership (user_id, customer_id)
                        SELECT user_id, %s FROM app_users WHERE object_id = %s""",
                     ["f9dcac25-0858-4338-accb-362bdc3e8f68", object_id_in(headers)])
    page = client.get("/orders", headers=headers)
    assert page.status_code == 200
    row = next(row for row in re.findall(r'<a class="row catalogue-order-row\b.*?</a>', page.text, re.S)
               if "SO-VMU4YR" in row)
    assert "Two-day course, per seat" in row
    assert "Blended, four weeks" in row
    assert len(re.findall(r"[\d,]+ units?", row)) == 2
    assert "PO-97059" in row
    names = re.findall(r'<span class="catalogue-purchase-name">([^<]+)</span>', row)
    assert len(names) == 2
    assert "<img" not in row
    assert re.fullmatch(r"Advanced Excel for Advisers(?: cnry[0-9a-f]{12})?", names[0])
    assert re.fullmatch(r"Corporate Tax Modelling(?: cnry[0-9a-f]{12})?", names[1])


def test_order_help_uses_scoped_contact_and_honours_override(client, callers, monkeypatch):
    page = client.get("/orders", headers=callers["A"])
    assert 'id="order-help-contact"' in page.text
    assert 'href="/contact"' in page.text
    assert 'brindlemoor-orders-hannah.webp' not in page.text
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Alternative Contact|Support|help@example.invalid|")
    page = client.get("/orders", headers=callers["A"])
    assert "<span class=\"sheet-row-title\">Alternative Contact</span>" in page.text
    assert 'brindlemoor-orders-hannah.webp' not in page.text
    monkeypatch.delenv("PORTAL_CONTACT_OVERRIDE")
    monkeypatch.setattr(data, "read_point_of_contact", lambda conn: None)
    page = client.get("/orders", headers=callers["A"])
    assert 'id="order-help-contact"' not in page.text


def test_order_page_states_each_fact_once_and_lists_the_programmes_on_its_courses(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        order = owner_conn.execute("SELECT order_id FROM orders WHERE customer_id = %s AND reference LIKE 'SO-73EQ97%%'",
                                   [customers["A"]]).fetchone()["order_id"]
        programmes = {str(row["programme_id"]) for row in owner_conn.execute(
            """SELECT g.programme_id FROM programmes g JOIN order_lines l USING (customer_id, product_id)
               WHERE l.order_id = %s""", [order]).fetchall()}
    page = client.get(f"/orders/{order}", headers=callers["A"]).text
    labels = re.findall(r'<dt class="figure-label">.*?<span>([^<]+)</span></dt>', page)
    assert labels == ["Order total", "Ordered", "Status", "Booked units"]
    assert "Across 2 courses" in page
    assert ">Programmes on these courses<" in page
    linked = re.findall(r'href="/programmes/([0-9a-f-]+)\?from=products&amp;order=' + str(order) + '&amp;line=[0-9a-f-]+"', page)
    assert programmes and set(linked) == programmes
    # Back from a programme walks through its course on this order.
    programme = client.get(unescape(re.search(r'href="(/programmes/[^"]+)"', page).group(1)), headers=callers["A"]).text
    back = programme.split('<a class="back-link press"', 1)[1].split("</a>", 1)[0]
    assert f"order={order}" in back and "/products/" in back


def test_products_leave_the_counts_to_the_figures(client, callers):
    page = client.get("/products", headers=callers["A"]).text
    assert '<p class="head-meta">&nbsp;</p>' in page
    labels = re.findall(r'<dt class="figure-label">.*?<span>([^<]+)</span></dt>', page)
    assert labels == ["Courses", "Booked units", "Programmes", "List prices"]
    for heading in ("catalogue-heading", "booked-units"):
        assert re.search(rf'<h2 class="sheet-title" id="{heading}">[^<]+</h2>', page), heading
    assert " in total<" not in page
    # Booked units are the side column's alone; each row's format is its own second line, not a Formats list.
    assert 'id="formats-heading"' not in page
    catalogue = page.split('id="catalogue-heading"', 1)[1].split('<aside', 1)[0]
    assert "Booked units" not in catalogue and "product-units" not in catalogue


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


def test_review_navigation_stays_in_the_in_progress_roster(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        roster = owner_conn.execute(
            """SELECT e.programme_id, p.person_id FROM programmes g
               JOIN enrolments e USING (customer_id, programme_id)
               JOIN people p USING (customer_id, person_id)
               WHERE g.customer_id = %s AND g.reference = 'PG-VNMAQR' AND e.status = 'in progress'
               ORDER BY p.full_name, p.reference""", [customers["A"]]).fetchall()
    assert len(roster) == 7
    programme = roster[0]["programme_id"]
    headers = callers["A"]
    context = f"?programme={programme}&from=overview"

    for index, neighbour in ((0, 1), (len(roster) - 1, len(roster) - 2)):
        person = roster[index]["person_id"]
        response = client.get(f"/people/{person}{context}", headers=headers)
        assert response.status_code == 200
        review = response.text.split('class="learning-review-sequence"', 1)[1].split("</nav>", 1)[0]
        assert f"{index + 1} of {len(roster)}" in review
        assert re.findall(r'href="([^"]+)"', review) == [
            escape(f"/people/{roster[neighbour]['person_id']}{context}"),
            f"/programmes/{programme}?from=overview#learner-{person}",
        ]

    directory = client.get(f"/people/{roster[0]['person_id']}", headers=headers)
    assert 'class="learning-review-sequence"' not in directory.text


def test_selected_learner_context_uses_the_scoped_reports_attendance(member_of, customers):
    for letter in ("A", "B"):
        tenant_id, object_id, _ = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            reports = {
                row["programme_id"]: row["attendance_pct"]
                for row in data.read_programme_reports(conn)
            }
            learner = conn.execute(
                "SELECT person_id FROM enrolments WHERE attendance_pct IS NOT NULL ORDER BY person_id LIMIT 1"
            ).fetchone()
            enrolments = data.read_person(conn, learner["person_id"])["enrolments"]
            assert enrolments
            for enrolment in enrolments:
                assert enrolment["programme_attendance_pct"] == reports[enrolment["programme_id"]]


@pytest.mark.parametrize("source", ["people", "unknown", "admin", None])
def test_public_help_keeps_only_known_customer_tabs_as_return_destinations(client, source):
    query = f"?from={source}" if source else ""
    for path in ("/privacy", "/faq", "/how-it-works"):
        reply = client.get(path + query)
        assert reply.status_code == 200
        if source == "people":
            assert 'class="back-link press" href="/people"' in reply.text
        else:
            # Without a known tab to return to, the way back is the sign-in page, not the product name again.
            assert re.search(r'class="back-link press" href="/">.*?<span>Sign in</span>', reply.text)
        assert '<a class="band-brand press" href="/">' in reply.text
        assert 'aria-label="Main"' not in reply.text


@pytest.mark.parametrize("section", ["people", "admin", "overview", "unknown", None])
def test_public_help_returns_to_account_with_safe_context(client, section):
    query = "?from=account" + (f"&section={section}" if section else "")
    suffix = f"?from={section}" if section in ("people", "admin", "overview") else ""
    for path in ("/privacy", "/faq", "/how-it-works"):
        reply = client.get(path + query)
        assert reply.status_code == 200
        assert f'class="back-link press" href="/me{suffix}"' in reply.text
        assert ">My account</span>" in reply.text
        other_help = "/faq" if path == "/privacy" else "/privacy"
        clean_query = "?from=account" + (f"&amp;section={section}" if suffix else "")
        assert f'href="{other_help}{clean_query}"' in reply.text


def test_unknown_page_ignores_help_navigation_context(client):
    direct = client.get("/missing")
    with_context = client.get("/missing?from=people")
    assert direct.status_code == with_context.status_code == 404
    assert direct.content == with_context.content

def roster_group_of(html, element_id):
    """The group row title (a status or a role) of the roster group holding the element with this id."""
    for section in re.findall(r'<section class="roster-group".*?</section>', html, re.S):
        if f'id="{element_id}"' in section:
            return re.search(r'<span class="roster-group-label">([^<]+)</span>', section)[1]
    return None


def test_roster_by_role_returns_to_the_selected_learner(client, callers, customers, owner_conn):
    headers = callers["A"]
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT g.programme_id, p.person_id, p.job_title, p.full_name
               FROM programmes g JOIN enrolments e USING (programme_id, customer_id)
               JOIN people p USING (person_id, customer_id)
               WHERE g.customer_id = %s AND p.job_title = 'Paralegal'
               ORDER BY p.full_name LIMIT 1""", [customers["A"]]).fetchone()
        other = owner_conn.execute(
            """SELECT p.person_id FROM enrolments e JOIN people p USING (person_id, customer_id)
               WHERE e.programme_id = %s AND p.job_title = 'Finance Assistant'
               ORDER BY p.full_name LIMIT 1""", [programme["programme_id"]]).fetchone()
    path = f"/programmes/{programme['programme_id']}"
    page = client.get(path + "?view=roles", headers=headers)
    assert page.status_code == 200
    assert "Paralegal" in page.text
    assert "Legal Analyst" in page.text
    assert "Finance Assistant" in page.text
    assert page.text.count('learning-roster-row press') == 14
    assert "3 in progress" in page.text
    assert "3 completed" in page.text
    assert roster_group_of(page.text, f"learner-{programme['person_id']}") == "Paralegal"
    person = str(programme["person_id"])
    profile = client.get(f"/people/{person}?programme={programme['programme_id']}&roster_view=roles", headers=headers)
    assert "Paralegal · Learner 1 of 3 in progress" in profile.text
    returned = f"{path}?view=roles&amp;selected={person}#learner-{person}"
    assert f'href="{returned}"' in profile.text
    provider = client.get(f"/contact?from=people&person={person}&programme={programme['programme_id']}&roster_view=roles", headers=headers)
    assert f'roster_view=roles' in provider.text
    back = client.get(f"{path}?view=roles&selected={person}", headers=headers)
    assert roster_group_of(back.text, f"learner-{person}") == "Paralegal"
    other_back = client.get(f"{path}?view=roles&selected={other['person_id']}", headers=headers)
    assert roster_group_of(other_back.text, f"learner-{other['person_id']}") == "Finance Assistant"


def test_customer_can_follow_learning_records(client, callers, customers, owner_conn, monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)
    headers = callers["A"]
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT programme_id, product_id, name, reference FROM programmes
               WHERE customer_id = %s AND ends_on >= '2026-11-26' ORDER BY ends_on LIMIT 1""",
            [customers["A"]]).fetchone()
        enrolled = owner_conn.execute(
            """SELECT person_id, status, attendance_pct, score FROM enrolments WHERE programme_id = %s
               ORDER BY score NULLS FIRST, person_id LIMIT 1""", [programme["programme_id"]]).fetchone()
        contact = owner_conn.execute(
            """SELECT person_id, full_name, reference, email FROM people
               WHERE customer_id = %s AND kind = 'contact' ORDER BY full_name LIMIT 1""",
            [customers["A"]]).fetchone()

    path = f"/programmes/{programme['programme_id']}"
    person_href = f"/people/{enrolled['person_id']}"
    course_href = f"/products/{programme['product_id']}"
    reports_index = client.get("/reports", headers=headers)
    assert f'href="{path}"' in reports_index.text
    review_href = f"{path}#roster-in-progress"
    name = escape(programme["name"])
    assert reports_index.text.count(f'href="{review_href}"') == 1
    assert f'href="{review_href}" aria-label="Review 7 learners in progress in {name}"' in reports_index.text
    overview = client.get("/", headers=headers)
    assert f'href="{path}?from=overview"' in overview.text
    for page in (reports_index, overview):
        assert re.search(r'<time\b[^>]*\sdatetime="2026-01-12"[^>]*>12\u00a0Jan\u00a02026</time>', page.text)
        assert re.search(r'<time\b[^>]*\sdatetime="2026-12-18"[^>]*>18\u00a0Dec\u00a02026</time>', page.text)
        assert "22 days left" in page.text
    # The completions chart lives on Reports only; Overview links there through its attendance figure.
    assert 'aria-labelledby="overview-completions"' not in overview.text
    calendar = re.search(r'<figure[^>]*aria-labelledby="report-completions">.*?</figure>', reports_index.text, re.S)[0]
    assert calendar.count('class="activity-month"') == 12
    assert "June 2026: 15" in calendar
    assert "October 2026: 1" in calendar
    assert "November 2026: 0" in calendar
    assert f'href="{path}?from=overview#attendance"' in overview.text
    assert f'href="{path}?view=roles#roles"' in reports_index.text
    # Both pages follow up the same programme by role and name it in the heading.
    for page in (reports_index, overview):
        assert f'In progress by role <span class="sheet-scope">{name}</span>' in page.text
    assert 'Paralegal</span>' in reports_index.text
    assert '<strong>3</strong><span class="visually-hidden"> in progress</span>' in reports_index.text
    assert 'Finance Assistant</span>' in reports_index.text
    assert '<strong>2</strong><span class="visually-hidden"> in progress</span>' in reports_index.text
    assert reports_index.text.count('report-worklist-person press record-return-target"') == 7
    assert f'href="{path}?from=overview&amp;view=roles#roles"' in overview.text
    assert '<strong>3</strong> of 3' in overview.text
    assert '<strong>2</strong> of 2' in overview.text
    role_links = re.findall(rf'href="({path}\?from=overview&amp;view=roles&amp;role=[a-f0-9]{{16}}#role-[a-f0-9]{{16}})"', overview.text)
    assert len(role_links) == 4
    role_path, role_heading = role_links[1].replace("&amp;", "&").split("#")
    selected_role = client.get(role_path, headers=headers).text
    assert roster_group_of(selected_role, role_heading) == "Finance Assistant"
    manager_path, manager_heading = role_links[3].replace("&amp;", "&").split("#")
    manager_roster = client.get(manager_path, headers=headers)
    assert manager_roster.status_code == 200
    assert roster_group_of(manager_roster.text, manager_heading) == "Finance Manager"
    manager_role = next(section for section in re.findall(r'<section class="roster-group".*?</section>', manager_roster.text, re.S)
                      if f'id="{manager_heading}"' in section)
    assert 'Jack Jennings' in manager_role

    read_overview = data.read_overview_page

    def same_day_overview(conn, period=None):
        page = read_overview(conn, period)
        for row in page["programmes"]:
            if row["programme_id"] == programme["programme_id"]:
                row["starts_on"] = row["ends_on"] = datetime.date(2026, 11, 26)
        return page

    with monkeypatch.context() as same_day:
        same_day.setattr(data, "read_overview_page", same_day_overview)
        reply = client.get("/", headers=headers)
        assert reply.status_code == 200
        assert all(f'href="{link}"' in reply.text for link in role_links)

    report = client.get(path + "?from=overview", headers=headers)
    assert report.status_code == 200
    assert 'class="back-link press" href="/"' in report.text
    assert f'href="{course_href}"' in report.text
    # The head states the programme's course, dates, reference and status once; no details card repeats them.
    head = report.text.split('<p class="head-meta">', 1)[1].split("</p>", 1)[0]
    assert f'href="{course_href}"' in head and "12\u00a0Jan\u00a02026" in head and "18\u00a0Dec\u00a02026" in head
    assert programme["reference"] in head and 'class="status status-' in head
    assert report.text.count("12\u00a0Jan\u00a02026") == 1 and "Programme details" not in report.text
    profile_href = f"{person_href}?programme={programme['programme_id']}&from=overview"
    assert f'href="{profile_href.replace("&", "&amp;")}"' in report.text

    profile = client.get(profile_href, headers=headers)
    assert profile.status_code == 200
    target = f"learner-{enrolled['person_id']}"
    assert f'id="{target}"' in report.text
    assert f'class="back-link press" href="{path}?from=overview#{target}"' in profile.text
    assert f'<span>{escape(programme["name"])}</span></a>' in profile.text
    programme_link_title = f'<span class="vt-title" data-vt-title>{name}</span></a>'
    assert f'href="{path}?from=overview#{target}">{programme_link_title}' in profile.text
    products_profile = client.get(f"{person_href}?programme={programme['programme_id']}&from=products", headers=headers)
    assert f'href="{path}?from=products#{target}">{programme_link_title}' in products_profile.text
    directory_profile = client.get(person_href, headers=headers)
    assert f'class="register-row enrolment-row press" href="{path}"' in directory_profile.text
    assert f'{enrolled["attendance_pct"]}%' in profile.text
    assert enrolled["score"] is None
    assert '<span class="visually-hidden">Score not recorded</span>' in profile.text
    assert report.text.index('id="roster-in-progress"') < report.text.index('id="roster-completed"')
    assert re.search(r'id="roster-in-progress" tabindex="-1">\s*<span class="roster-group-name"><span class="roster-group-label">In progress</span> <span class="sheet-count tabular">7</span>', report.text)
    assert re.search(r'id="roster-completed" tabindex="-1">\s*<span class="roster-group-name"><span class="roster-group-label">Completed</span> <span class="sheet-count tabular">7</span>', report.text)
    assert "Score not recorded" in report.text
    assert report.text.count('<span class="num">Score</span>') == 1
    assert 'record-status' not in report.text
    reports_programme = client.get(path, headers=headers)
    report_target = quote("programme-" + programme["reference"], safe="")
    assert f'class="back-link press" href="/reports#{report_target}"' in reports_programme.text
    assert 'class="tab press" href="/reports" aria-current="page"' in reports_programme.text
    reports_profile = client.get(f"{person_href}?programme={programme['programme_id']}", headers=headers)
    assert f'class="back-link press" href="{path}#{target}"' in reports_profile.text
    assert 'class="tab press" href="/reports" aria-current="page"' in reports_profile.text
    foreign_programme = first_id("programmes", "programme_id", customers["B"])
    spoofed = client.get(person_href, params={"programme": foreign_programme}, headers=headers)
    assert 'class="back-link press" href="/people#person-' in spoofed.text
    assert f'/programmes/{foreign_programme}' not in spoofed.text

    contact_href = f"/people/{contact['person_id']}"
    directory = client.get("/people", headers=headers)
    assert f'href="{contact_href}"' in directory.text
    assert f'href="{person_href}"' in directory.text
    assert "Organisation contacts" in directory.text
    assert contact["email"] not in directory.text
    assert contact["reference"] not in directory.text

    contact_page = client.get(contact_href, headers=headers)
    assert contact_page.status_code == 200
    assert contact["full_name"] in contact_page.text
    assert f'href="mailto:{contact["email"]}"' in contact_page.text
    # The address is whole: one unbroken span, never split at the @ or a dot.
    assert f'<span class="email">{escape(contact["email"])}</span></a>' in contact_page.text
    assert "<span>Organisation</span>" in contact_page.text and "Employer" not in contact_page.text
    # The fictional Reports excerpt can name the metric. The contact has no learner record section.
    assert 'id="enrolments-heading"' not in contact_page.text
    # A contact is not in training: the head stands alone, with no learner figures and no generic record links.
    assert '<header class="head head-alone"' in contact_page.text
    assert 'class="figures"' not in contact_page.text and "Not recorded" not in contact_page.text
    assert "Organisation records" not in contact_page.text
    # The role is the head's line and is not repeated in the details.
    assert "<span>Role</span>" not in contact_page.text
    assert "<span>Role</span>" not in profile.text
    # A learner's attendance and scores are the Enrolments register's alone.
    assert "Attendance by programme" not in profile.text and "Assessment results" not in profile.text


def test_people_search_filters_names_and_roles(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        learners = owner_conn.execute(
            """SELECT person_id, full_name, job_title FROM people
               WHERE customer_id = %s AND kind = 'learner' ORDER BY full_name""", [customers["A"]]).fetchall()
    person, other = learners[:2]
    href = f"/people/{person['person_id']}"
    headers = callers["A"]
    query = f"{person['full_name'].upper()}  {person['job_title']}"
    suffix = "?" + urlencode({"q": query})
    response = client.get("/people", params={"q": f"  {query}  "}, headers=headers)
    assert response.status_code == 200
    assert f'href="{href}{suffix}"' in response.text
    assert f'href="/people/{other["person_id"]}?' not in response.text
    # A group the search empties is left out rather than shown with an empty line.
    assert "No organisation contacts match your search." not in response.text
    assert 'id="people-contacts"' not in response.text
    assert 'href="/people">Clear</a>' in response.text
    # Clear comes before Search, so Search keeps its place when Clear appears.
    form = response.text.split('class="people-search"', 1)[1].split("</form>", 1)[0]
    assert form.index("data-people-clear") < form.index("people-search-submit")
    # Learners by role counts what the search found, and its links keep the search.
    roles = response.text.split("data-people-roles", 1)[1]
    assert roles.count('class="sheet-list-link') == 1
    assert f'aria-label="{escape(person["job_title"])}, 1 learner"' in roles
    assert urlencode({"q": query.strip()}).replace("&", "&amp;") in roles
    profile = client.get(href + suffix, headers=headers)
    assert f'class="back-link press" href="/people{suffix}#person-' in profile.text
    returned = client.get("/people" + suffix, headers=headers)
    assert f'name="q" value="{escape(query)}"' in returned.text
    none = client.get("/people", params={"q": "no match for this string"}, headers=headers)
    assert "No matching people." in none.text
    assert f'href="{href}' not in none.text


@pytest.mark.parametrize("customer", ("A", "B"))
def test_people_register_counts_programmes_and_groups_a_long_list_by_role(client, callers, customers, owner_conn, customer):
    with as_ops(owner_conn):
        learners = owner_conn.execute(
            """SELECT p.person_id, p.job_title, count(e.enrolment_id) AS programmes FROM people p
               LEFT JOIN enrolments e ON e.customer_id = p.customer_id AND e.person_id = p.person_id
               WHERE p.customer_id = %s AND p.kind = 'learner' GROUP BY p.person_id""", [customers[customer]]).fetchall()
    headers = callers[customer]
    page = client.get("/people", headers=headers).text
    assert '<span class="num people-programmes">Programmes</span><span class="people-latest">Latest</span>' in page
    for learner in learners:
        row = re.search(rf'id="person-{learner["person_id"]}">(.*?)</a>', page, re.S).group(1)
        assert f'<span class="visually-hidden">Programmes </span>{learner["programmes"]}</span>' in row
    assert page.count('<span class="num people-programmes people-none" aria-hidden="true">–</span>') >= 1
    # Latest is a plain word or a date: no status mark in this column.
    for cell in re.findall(r'<span class="people-latest">(.*?)</span>\s*<svg', page, re.S):
        assert 'class="status' not in cell, cell
    roles = sorted({learner["job_title"] for learner in learners}, key=str.casefold)
    # Without a search the group rows carry no counts: the figures and Learners by role give them.
    groups = re.findall(r'<h3 class="register-group people-group-title"[^>]*>([^<]+)</h3>', page)
    assert 'class="sheet-count' not in page.split("data-people-results", 1)[1].split("data-people-roles", 1)[0]
    if len(learners) > 20:
        assert groups == ["Organisation contacts", *roles]
        searched = client.get("/people", params={"q": roles[0]}, headers=headers).text
        assert re.findall(r'<h3 class="register-group people-group-title"[^>]*>([^<]+) <span', searched) == [roles[0]]
        # Inside a role group the group row names the role, so the rows keep it for assistive technology only and
        # the register has no Role column; a contact's role stays visible.
        learner = next(learner for learner in learners if learner["job_title"])
        row = re.search(rf'id="person-{learner["person_id"]}">(.*?)</a>', page, re.S).group(1)
        assert f'<span class="visually-hidden">Role {escape(learner["job_title"])}</span>' in row
        assert 'class="people-role' not in row
        assert 'class="register register-people register-people-grouped"' in page
        assert '<span>Name</span><span class="num people-programmes">' in page
    else:
        assert groups == ["Organisation contacts", "Learners"]
    learners_only = client.get("/people?view=learners", headers=headers).text
    assert "people-group-title" not in learners_only
    assert "register-people-grouped" not in learners_only and "<span>Name</span><span>Role</span>" in learners_only


@pytest.mark.parametrize("customer", ("A", "B"))
def test_people_tabs_filter_and_keep_the_search_and_view(client, callers, customers, owner_conn, customer):
    with as_ops(owner_conn):
        people = owner_conn.execute(
            "SELECT person_id, full_name, kind FROM people WHERE customer_id = %s ORDER BY person_id",
            [customers[customer]]).fetchall()
    headers = callers[customer]
    learner = next(person for person in people if person["kind"] == "learner")
    contacts = {person["person_id"] for person in people if person["kind"] == "contact"}
    directory = client.get("/people?view=contacts", headers=headers)
    assert 'href="/people?view=contacts" aria-current="page"' in directory.text
    # The figures carry the totals; the tabs count people only while a search narrows them.
    for label in ("All people", "Contacts", "Learners"):
        assert f'<span>{label}</span></a>' in directory.text
    assert "learning-people-count" not in directory.text
    assert not re.search(r"<h[23][^>]*>Organisation contacts <", directory.text)
    assert set(re.findall(r'href="/people/([^?]+)\?view=contacts"', directory.text)) == {str(id_) for id_ in contacts}

    query = learner["full_name"]
    context = urlencode({"q": query, "view": "learners"})
    profile = f"/people/{learner['person_id']}?{context}"
    result = client.get(f"/people?{context}", headers=headers)
    assert 'name="view" value="learners"' in result.text
    assert f'href="{escape(profile)}"' in result.text
    assert 'href="/people?view=learners">Clear</a>' in result.text
    assert '<span>Contacts</span> <span class="learning-people-count tabular">0</span>' in result.text
    assert not re.search(r"<h[23][^>]*>Learners <", result.text)
    detail = client.get(profile, headers=headers)
    assert f'class="back-link press" href="/people?{escape(context)}#person-' in detail.text
    assert "<span>Learners</span></a>" in detail.text
    no_match = client.get("/people", params={"q": "no learner has this name", "view": "learners"}, headers=headers)
    assert "No matching learners." in no_match.text
    assert 'href="/people?view=learners">Clear</a>' in no_match.text
    bogus = client.get("/people", params={"view": "//example.invalid"}, headers=headers)
    assert 'href="/people" aria-current="page"' in bogus.text
    assert "//example.invalid" not in bogus.text


def test_people_role_filter_matches_the_complete_recorded_role(client, callers):
    headers = callers["B"]
    result = client.get("/people", params={"view": "learners", "role": "Graduate Trainee"}, headers=headers)
    assert result.status_code == 200
    assert "4 learners" in result.text
    results = result.text.split("data-people-results", 1)[1].split("data-people-roles", 1)[0]
    assert "Audit Manager" not in results
    assert 'name="role" value="Graduate Trainee"' in result.text
    # A search's tab counts are the same with and without the role filter.
    searched = client.get("/people", params={"view": "learners", "role": "Graduate Trainee", "q": "e"}, headers=headers)
    unfiltered = client.get("/people", params={"view": "learners", "q": "e"}, headers=headers)
    for label in ("All people", "Contacts", "Learners"):
        count = rf'<span>{label}</span> <span class="learning-people-count tabular">([^<]+)</span>'
        assert re.search(count, searched.text).group(1) == re.search(count, unfiltered.text).group(1)
    assert 'href="/people?view=learners" aria-current="page"' in result.text

    profile_path = re.search(r'href="(/people/[0-9a-f-]+\?[^"]+role=Graduate\+Trainee)"', result.text)
    assert profile_path
    profile = client.get(unescape(profile_path.group(1)), headers=headers)
    assert 'role=Graduate+Trainee' in profile.text

    exact = client.get("/people", params={"view": "learners", "role": "Trainee"}, headers=headers)
    assert "No matching learners." in exact.text
    partial = client.get("/people", params={"view": "learners", "q": "Trainee"}, headers=headers)
    assert "Graduate Trainee" in partial.text


def test_contextual_provider_draft_uses_selected_learner_record(client, callers, urls, monkeypatch):
    from app import sync

    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|provider@example.invalid|")
    person = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    programme = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    route = f"/contact?from=people&person={person}&programme={programme}"

    def draft(*, changed_names=False, has_sync=True):
        page = client.get(route, headers=callers["A"])
        assert page.status_code == 200
        match = re.search(r'<a[^>]+href="([^"]+)"[^>]*>\s*(?:<span>)?Open email draft', page.text)
        assert match, "A contextual learner record should offer an email draft"
        link = urlsplit(unescape(match.group(1)))
        assert link.scheme == "mailto" and link.path == "provider@example.invalid"
        values = parse_qs(link.query)
        assert values["subject"] == ["Question about PG-VNMAQR"]
        assert len(values["body"]) == 1
        body = values["body"][0]
        assert "\r\n" in body and "\n" not in body.replace("\r\n", "")
        if changed_names:
            assert "Programme: Tax & Audit? 50%" in body
            assert "Learner: Jack & Jamie? 50%" in body
        else:
            assert "Accounting Fundamentals 2026" in body
            assert "Jack Jennings" in body
        assert "PG-VNMAQR" in body
        assert ("Records last updated" in body) is has_sync
        assert "Score" not in body and "Moodle" not in body
        return body

    try:
        before = draft()
        assert "In progress" in before and "Not recorded" in before
        with connect(urls["owner"]) as owner, as_ops(owner):
            owner.execute("UPDATE sync_status SET upstream_snapshot = 2")
            assert sync.reconcile(owner)["snapshot"] == 2
        after = draft()
        assert "Completed" in after and "Not recorded" not in after
        # A plain-text email: the long form of a date and ordinary spaces, as in the sentence about the last sync.
        assert re.search(r"Recorded completion date: \d{1,2} [A-Z][a-z]{3,8} 20\d\d\r\n", after)
        assert "\u00a0" not in after
        assert before != after
        with connect(urls["owner"]) as owner, as_ops(owner):
            owner.execute("UPDATE people SET full_name = %s WHERE person_id = %s", ["Jack & Jamie? 50%", person])
            owner.execute("UPDATE programmes SET name = %s WHERE programme_id = %s", ["Tax & Audit? 50%", programme])
            owner.execute("UPDATE sync_status SET synced_at = NULL")
        draft(changed_names=True, has_sync=False)
    finally:
        cli.reset(urls["owner"])

    for target in ("/contact", f"/contact?from=people&person={person}&programme=invalid"):
        assert "Open email draft" not in client.get(target, headers=callers["A"]).text
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|bad email|")
    assert "Open email draft" not in client.get(route, headers=callers["A"]).text


def test_training_provider_returns_to_the_people_view_that_opened_it(client, callers, customers, owner_conn, monkeypatch):
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|provider@example.invalid|")
    with as_ops(owner_conn):
        enrolled = owner_conn.execute(
            """SELECT e.person_id, e.programme_id, e.status, e.completed_on, g.starts_on, g.ends_on,
                      p.full_name, g.name AS programme_name,
                      g.reference AS programme_reference FROM enrolments e
               JOIN people p USING (person_id, customer_id)
               JOIN programmes g USING (programme_id, customer_id)
               WHERE e.customer_id = %s ORDER BY e.enrolment_id LIMIT 1""", [customers["A"]]).fetchone()
        foreign_id = owner_conn.execute(
            "SELECT person_id FROM people WHERE customer_id = %s AND kind = 'learner' LIMIT 1",
            [customers["B"]]).fetchone()["person_id"]
        foreign_programme = owner_conn.execute(
            "SELECT programme_id FROM programmes WHERE customer_id = %s LIMIT 1",
            [customers["B"]]).fetchone()["programme_id"]
    headers = callers["A"]
    profile = f"/people/{enrolled['person_id']}"
    programme_id = enrolled["programme_id"]
    directory_context = urlencode({"q": "Résumé &from=/orders #people", "view": "learners"})
    paths = [
        (f"/people?{directory_context}", f"/contact?from=people&{directory_context}",
         "Learners", "/people", "Contact training provider"),
        (f"{profile}?{directory_context}", f"/contact?from=people&person={enrolled['person_id']}&{directory_context}",
         enrolled["full_name"], "/people", "Contact training provider"),
        (f"{profile}?programme={programme_id}&from=overview",
         f"/contact?from=people&person={enrolled['person_id']}&programme={programme_id}&programme_from=overview",
         enrolled["full_name"], "/", "Training Provider"),
    ]
    for origin, target, label, active_href, link_text in paths:
        start = client.get(origin, headers=headers)
        if origin.startswith("/people/"):
            assert f'id="provider-contact" class="sheet-list-link sheet-contact press record-return-target" href="{escape(target)}"' in start.text
        else:
            assert "Contact training provider" not in start.text
        provider = client.get(target, headers=headers)
        assert "Training Provider" in provider.text
        assert f'class="tab press" href="{active_href}" aria-current="page"' in provider.text
        back = f"{origin}#provider-contact" if origin.startswith("/people/") else origin
        assert f'class="back-link press" href="{escape(back)}"' in provider.text
        assert f'<span>{escape(label)}</span></a>' in provider.text

    contextual = client.get(paths[2][1], headers=headers)
    selected = client.get(paths[2][0], headers=headers)
    assert 'aria-label="Programme record"' in selected.text
    assert escape(enrolled["programme_reference"]) in selected.text
    assert short_date(enrolled["starts_on"]) in selected.text
    assert short_date(enrolled["ends_on"]) in selected.text
    email = "mailto:provider@example.invalid"
    subject = "Question%20about%20" + quote(enrolled["programme_reference"], safe="")
    assert f'href="{email}?subject={subject}"' in contextual.text
    assert escape(enrolled["programme_reference"]) in contextual.text
    assert escape(enrolled["programme_name"]) in contextual.text
    assert 'aria-label="Your question"' in contextual.text
    assert 'aria-label="Programme record"' in contextual.text
    assert short_date(enrolled["starts_on"]) in contextual.text
    assert short_date(enrolled["ends_on"]) in contextual.text
    assert f'Learner: {escape(enrolled["full_name"])}' in contextual.text
    completed_on = enrolled["completed_on"]
    completion = "Not recorded"
    if completed_on is not None:
        completion = (rf'<time\b[^>]*\bdatetime="{completed_on.isoformat()}">'
                      rf'{short_date(completed_on)}</time>')
    status = re.escape(enrolled["status"].capitalize())
    for response in (selected, contextual):
        assert re.search(rf'<span>Learner status</span></dt><dd\b[^>]*>{status}</dd>', response.text)
        assert re.search(rf"<span>Recorded completion date</span></dt><dd>{completion}</dd>", response.text)
    assert "Records last updated" not in selected.text
    assert "Records last updated" in contextual.text
    assert "Open email draft" in contextual.text
    assert 'aria-label="Your question"' not in client.get(paths[1][1], headers=headers).text
    invalid_programme = client.get(paths[1][1] + "&programme=invalid", headers=headers)
    assert f'href="{email}"' in invalid_programme.text
    assert 'aria-label="Your question"' not in invalid_programme.text
    foreign_context = client.get(paths[1][1] + f"&programme={foreign_programme}", headers=headers)
    assert f'href="{email}"' in foreign_context.text
    assert 'aria-label="Your question"' not in foreign_context.text
    assert "Recorded completion date" not in foreign_context.text
    assert "Records last updated" not in foreign_context.text
    unknown_context = client.get(paths[1][1] + "&programme=00000000-0000-0000-0000-000000000000", headers=headers)
    assert f'href="{email}"' in unknown_context.text
    assert 'aria-label="Your question"' not in unknown_context.text

    for bogus in (str(foreign_id), "//example.invalid"):
        refused_context = client.get("/contact", params={"from": "people", "person": bogus}, headers=headers)
        assert f'href="{email}"' in refused_context.text
        assert 'class="back-link press" href="/people"' in refused_context.text
        assert bogus not in refused_context.text
        assert 'aria-label="Your question"' not in refused_context.text
    overview_contact = client.get("/contact", headers=headers)
    assert 'class="back-link press" href="/"' in overview_contact.text
    assert 'class="tab press" href="/" aria-current="page"' in overview_contact.text
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|bad email|")
    unavailable = client.get(paths[2][1], headers=headers)
    assert unavailable.status_code == 200
    assert "No contact details yet" in unavailable.text
    assert "mailto:" not in unavailable.text


def test_course_programme_counts_include_empty_programmes_and_are_customer_scoped(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        products = owner_conn.execute(
            """SELECT customer_id, product_id FROM products
               WHERE customer_id IN (%s, %s) ORDER BY customer_id, product_id""",
            [customers["A"], customers["B"]]).fetchall()
        product_a = next(row["product_id"] for row in products if row["customer_id"] == customers["A"])
        product_b = next(row["product_id"] for row in products if row["customer_id"] == customers["B"])
        empty = owner_conn.execute(
            """INSERT INTO programmes (customer_id, product_id, reference, name, starts_on, ends_on)
               VALUES (%s, %s, 'PG-EMPTY-TEST', 'Empty programme', '2026-01-01', '2026-12-31')
               RETURNING programme_id""", [customers["A"], product_a]).fetchone()["programme_id"]
    try:
        response = client.get(f"/products/{product_a}", headers=callers["A"])
        assert response.status_code == 200
        row = re.search(rf'<a\b[^>]*id="course-programme-{empty}"[^>]*>(.*?)</a>', response.text, re.S)
        assert row and "No learners enrolled" in row[1]
        assert "in progress" not in row[1]
        assert "withdrawn" not in row[1]
        # The side column names the provider's contact with the same section as Overview and Orders.
        assert '<h2 class="sheet-title" id="course-contact-title">Point of contact</h2>' in response.text
        assert "A question about this course?" not in response.text
        orders = client.get("/orders", headers=callers["A"]).text
        contact_section = re.compile(r'<a(?: id="[^"]+")? class="sheet-list-link sheet-contact press[^"]*" href="/contact">(.*?)</p>', re.S)
        assert contact_section.search(response.text)[1] == contact_section.search(orders)[1]
        assert client.get(f"/products/{product_a}", headers=callers["B"]).status_code == 404
        assert client.get(f"/products/{product_b}", headers=callers["A"]).status_code == 404
        other = client.get(f"/products/{product_b}", headers=callers["B"])
        assert other.status_code == 200
        assert "Empty programme" not in other.text
        with as_ops(owner_conn):
            no_programmes = next(
                row["product_id"] for row in products
                if row["customer_id"] == customers["B"] and owner_conn.execute(
                    "SELECT 1 FROM programmes WHERE product_id = %s", [row["product_id"]]).fetchone() is None
            )
        empty_course = client.get(f"/products/{no_programmes}", headers=callers["B"])
        assert empty_course.status_code == 200
        assert "No programmes use this course." in empty_course.text
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("DELETE FROM programmes WHERE programme_id = %s", [empty])


def test_customer_can_follow_course_and_order_records(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        product_id = owner_conn.execute(
            "SELECT product_id FROM programmes WHERE customer_id = %s ORDER BY starts_on LIMIT 1",
            [customers["A"]]).fetchone()["product_id"]
        orders = {str(row["order_id"]): row for row in owner_conn.execute(
            """SELECT l.line_id, o.order_id, o.reference FROM order_lines l JOIN orders o USING (customer_id, order_id)
               WHERE l.product_id = %s ORDER BY l.line_id DESC""", [product_id])}
        programmes = {str(row["programme_id"]) for row in owner_conn.execute(
            "SELECT programme_id FROM programmes WHERE product_id = %s", [product_id])}

    headers = callers["A"]
    product_href = f"/products/{product_id}"
    assert f'href="{product_href}"' in client.get("/products", headers=headers).text
    course = client.get(product_href, headers=headers)
    assert course.status_code == 200
    with as_ops(owner_conn):
        counts = owner_conn.execute(
            """SELECT count(*) AS enrolled,
                      count(*) FILTER (WHERE status = 'completed') AS completed,
                      count(*) FILTER (WHERE status = 'in progress') AS in_progress,
                      count(*) FILTER (WHERE status = 'withdrawn') AS withdrawn
               FROM enrolments WHERE programme_id = %s""", [min(programmes)]).fetchone()
    match = re.search(rf'<a\b[^>]*id="course-programme-{min(programmes)}"[^>]*>(.*?)</a>', course.text, re.S)
    assert match
    row = match[1]
    assert f'{counts["completed"]:,} of {counts["enrolled"]:,}' in row
    for label, key in (("in progress", "in_progress"), ("withdrawn", "withdrawn")):
        assert (f"{counts[key]:,} {label}" in row) == (counts[key] > 0)
    assert "Records last updated" in course.text
    assert 'id="booking-heading"' not in course.text
    assert set(re.findall(r'href="/orders/([a-f0-9-]+)"', course.text)) == orders.keys()
    assert set(re.findall(r'href="/programmes/([a-f0-9-]+)\?from=products"', course.text)) == programmes
    assert f'class="back-link press" href="/products#product-{product_id}"' in course.text

    programme = client.get(f"/programmes/{min(programmes)}?from=products", headers=headers)
    assert f'class="back-link press" href="{product_href}#course-programme-{min(programmes)}"' in programme.text
    assert 'class="tab press" href="/products" aria-current="page"' in programme.text
    assert "course_entry=" not in client.get(f"/programmes/{min(programmes)}?course_entry=primary", headers=headers).text
    order_id = min(orders)
    order_href = f"/orders/{order_id}"
    assert f'href="{order_href}"' in client.get("/orders", headers=headers).text
    line = orders[order_id]
    for from_overview in ("", "overview"):
        overview_context = {"from": from_overview} if from_overview else {}
        receipt_href = order_href + ("?" + urlencode(overview_context) if overview_context else "")
        receipt = client.get(receipt_href, headers=headers)
        context = urlencode({"order": order_id, **overview_context, "line": line["line_id"]})
        contextual_course = f"{product_href}?{context}"
        target = f"line-{line['line_id']}"
        assert f'href="{escape(contextual_course)}" id="{target}"' in receipt.text
        from_receipt = client.get(contextual_course, headers=headers)
        assert f'class="back-link press" href="{receipt_href}#{target}"' in from_receipt.text
        assert f'<span>{escape(line["reference"])}</span></a>' in from_receipt.text
        booking = from_receipt.text.split('<section class="sheet-section course-booking', 1)[1].split('</section>', 1)[0]
        assert ('id="course-related-programme"' in booking) == (len(programmes) == 1)
        section = "/" if from_overview else "/orders"
        assert f'class="tab press" href="{section}" aria-current="page"' in from_receipt.text

        lineage = {"from": "products", "order": order_id}
        if from_overview:
            lineage["order_from"] = from_overview
        lineage["line"] = line["line_id"]
        programme_href = f"/programmes/{min(programmes)}?{urlencode(lineage)}"
        assert f'href="{escape(programme_href)}"' in from_receipt.text
        via_course = client.get(programme_href, headers=headers)
        row_target = f"course-programme-{min(programmes)}"
        assert f'id="{row_target}"' in from_receipt.text
        assert f'class="back-link press" href="{escape(contextual_course)}#{row_target}"' in via_course.text
        primary = client.get(programme_href + "&course_entry=primary", headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in primary.text
        # Keep the chosen course control through role, learner and provider returns.
        def follow_href(html, pattern):
            match = re.search(pattern, html)
            assert match
            return unescape(match[1])

        role_href = follow_href(primary.text, r'href="([^"]+)"[^>]*>By role</a>')
        assert "course_entry=primary" in role_href
        role = client.get(role_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in role.text
        status_href = follow_href(role.text, r'href="([^"]+)"[^>]*>By status</a>')
        status = client.get(status_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in status.text
        learner_href = follow_href(primary.text, r'href="(/people/[a-f0-9-]+\?programme=[^"]+)" id="learner-')
        assert "course_entry=primary" in learner_href
        learner = client.get(learner_href, headers=headers)
        return_href = follow_href(learner.text, r'class="back-link press" href="([^"]+)"')
        returned = client.get(return_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in returned.text
        provider_href = follow_href(learner.text, r'href="(/contact\?from=people[^"]+)"')
        assert "course_entry=primary" in provider_href
        provider = client.get(provider_href, headers=headers)
        provider_return = follow_href(provider.text, r'class="back-link press" href="([^"]+)"')
        assert "course_entry=primary" in provider_return
        assert client.get(provider_return, headers=headers).status_code == 200
        for link in re.findall(r'href="([^"]+)"[^>]*>(?:<svg[^>]*><use[^>]*/></svg><span>)?(?:Check for updates|Next learner)', learner.text):
            assert "course_entry=primary" in unescape(link)

        invalid = client.get(programme_href + "&course_entry=arbitrary", headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#{row_target}"' in invalid.text
        assert "course_entry=" not in invalid.text
        assert "course_entry=" not in via_course.text
        assert f'class="tab press" href="{section}" aria-current="page"' in via_course.text
        profile_link = re.search(r'href="(/people/[a-f0-9-]+\?programme=[^"]+)" id="(learner-[a-f0-9-]+)"', via_course.text)
        assert profile_link
        profile = client.get(profile_link[1].replace("&amp;", "&"), headers=headers)
        assert f'class="back-link press" href="{escape(programme_href)}#{profile_link[2]}"' in profile.text

    legacy = client.get(f"{product_href}?order={order_id}", headers=headers)
    assert f'class="back-link press" href="{order_href}#line-' in legacy.text
    foreign_order = first_id("orders", "order_id", customers["B"])
    spoofed = client.get(f"{product_href}?order={foreign_order}", headers=headers)
    assert f'class="back-link press" href="/products#product-{product_id}"' in spoofed.text
    assert 'id="booking-heading"' not in spoofed.text
    assert f'/orders/{foreign_order}' not in spoofed.text


def test_course_returns_to_the_exact_line_when_the_receipt_repeats_it(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        first = owner_conn.execute(
            """SELECT line_id, order_id, product_id FROM order_lines
               WHERE customer_id = %s ORDER BY line_id LIMIT 1""", [customers["B"]]).fetchone()
        second = owner_conn.execute(
            """INSERT INTO order_lines (customer_id, order_id, product_id, quantity, unit_price_pence)
               VALUES (%s, %s, %s, 2, 100) RETURNING line_id""",
            [customers["B"], first["order_id"], first["product_id"]]).fetchone()["line_id"]
    try:
        receipt = f"/orders/{first['order_id']}"
        course = f"/products/{first['product_id']}"
        headers = callers["B"]
        rendered = client.get(receipt, headers=headers)
        for line_id in (first["line_id"], second):
            url = f"{course}?order={first['order_id']}&line={line_id}"
            anchor = f"line-{line_id}"
            assert f'href="{escape(url)}" id="{anchor}"' in rendered.text
            detail = client.get(url, headers=headers)
            assert f'class="back-link press" href="{receipt}#{anchor}"' in detail.text
            header = detail.text.split('<header class="head" data-page-header>', 1)[1].split('</header>', 1)[0]
            assert header.count(f'href="{receipt}#{anchor}"') == 1
            if line_id == second:
                booking = detail.text.split('<section class="sheet-section course-booking', 1)[1].split('</section>', 1)[0]
                assert '<span>Units</span></dt><dd>2</dd>' in booking
                assert '<span>Unit price</span></dt><dd><span class="amount-sign">£</span>1</dd>' in booking
                assert '<span>Amount</span></dt><dd><span class="amount-sign">£</span>2</dd>' in booking
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("DELETE FROM order_lines WHERE line_id = %s", [second])


def test_learner_metrics_show_zero_as_a_value(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        enrolled = owner_conn.execute(
            """SELECT enrolment_id, person_id, programme_id, score, attendance_pct
               FROM enrolments WHERE customer_id = %s ORDER BY enrolment_id LIMIT 1""", [customers["A"]]).fetchone()
        owner_conn.execute("UPDATE enrolments SET score = 0, attendance_pct = 0 WHERE enrolment_id = %s",
                           [enrolled["enrolment_id"]])
    try:
        profile = client.get(f"/people/{enrolled['person_id']}", headers=callers["A"])
        assert profile.status_code == 200
        assert '<span class="roster-figure">0%</span>' in profile.text
        assert '<span class="visually-hidden enrolment-label">Score </span>0%' in profile.text
        context_profile = client.get(
            f"/people/{enrolled['person_id']}?programme={enrolled['programme_id']}", headers=callers["A"]
        )
        assert context_profile.status_code == 200
        selected = context_profile.text.split('class="learning-selected-enrolment"', 1)[1].split("</li>", 1)[0]
        assert '<span class="roster-figure">0%</span>' in selected
        assert 'class="meter-fill" style="--meter: 0.0"' in selected
        roster = client.get(f"/programmes/{enrolled['programme_id']}", headers=callers["A"])
        assert roster.status_code == 200
        assert '<span class="roster-figure">0%</span>' in roster.text
        assert "Score </span>0%" in roster.text
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE enrolments SET score = %s, attendance_pct = %s WHERE enrolment_id = %s",
                               [enrolled["score"], enrolled["attendance_pct"], enrolled["enrolment_id"]])


def test_learning_sync_and_status_context(client, callers, customers, owner_conn, monkeypatch):
    import app.main as main

    with as_ops(owner_conn):
        rows = owner_conn.execute(
            """SELECT e.person_id, e.programme_id, e.status, e.completed_on
               FROM enrolments e WHERE e.customer_id = %s
               ORDER BY e.status, e.person_id""", [customers["A"]]).fetchall()
    in_progress = next(row for row in rows if row["status"] == "in progress")
    completed = next(row for row in rows if row["status"] == "completed")
    contexts = []
    original_render = main.render_page
    original_stamp = data.read_sync_stamp
    stamp_reads = []

    def capture_render(request, template, **values):
        contexts.append(values)
        return original_render(request, template, **values)

    def capture_stamp(conn):
        stamp_reads.append(True)
        return original_stamp(conn)

    monkeypatch.setattr(main, "render_page", capture_render)
    monkeypatch.setattr(data, "read_sync_stamp", capture_stamp)
    headers = callers["A"]
    assert client.get("/reports", headers=headers).status_code == 200
    assert set(contexts[-1]["learning_sync"]) == {"iso", "time_text", "age_text"}
    assert client.get(f"/programmes/{completed['programme_id']}", headers=headers).status_code == 200
    context = contexts[-1]
    assert context["learning_sync"]
    learners = [learner for group in context["programme"]["roster_groups"] for learner in group["learners"]]
    learner = next(row for row in learners if row["target"] == f"learner-{completed['person_id']}")
    expected = completed["completed_on"]
    assert learner["completion"] == ({"iso": expected.isoformat(), "date_text": main.short_date(expected)} if expected else None)
    person = f"/people/{in_progress['person_id']}"
    programme = in_progress["programme_id"]
    assert client.get(f"{person}?programme={programme}&from=overview", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"]
    assert contexts[-1]["learner_status_href"] == f"{person}?programme={programme}&from=overview"
    count = len(stamp_reads)
    assert client.get(person, headers=headers).status_code == 200
    assert len(stamp_reads) == count
    assert contexts[-1]["learning_sync"] is None and contexts[-1]["learner_status_href"] is None
    foreign = first_id("programmes", "programme_id", customers["B"])
    assert client.get(f"{person}?programme={foreign}", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"] is None and contexts[-1]["learner_status_href"] is None
    assert client.get(f"/people/{completed['person_id']}?programme={completed['programme_id']}", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"] and contexts[-1]["learner_status_href"] is None


def test_learning_read_retries_when_sync_commits_mid_request(client, callers, urls, monkeypatch):
    import app.main as main
    from app import sync

    person = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    programme = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    original_read = data.read_programme
    original_render = main.render_page
    contexts = []
    applied = []

    def sync_before_roster(conn, programme_id):
        if not applied:
            with connect(urls["owner"]) as owner, as_ops(owner):
                owner.execute("UPDATE sync_status SET upstream_snapshot = 2")
                result = sync.reconcile(owner)
                assert result["snapshot"] == 2
            applied.append(True)
        return original_read(conn, programme_id)

    def capture_render(request, template, **values):
        contexts.append(values)
        return original_render(request, template, **values)

    monkeypatch.setattr(data, "read_programme", sync_before_roster)
    monkeypatch.setattr(main, "render_page", capture_render)
    try:
        response = client.get(f"/people/{person}?programme={programme}", headers=callers["A"])
        assert response.status_code == 200 and applied
        with connect(urls["owner"]) as owner, as_ops(owner):
            stamp = owner.execute("SELECT applied_snapshot, synced_at FROM sync_status").fetchone()
        assert stamp["applied_snapshot"] == 2
        context = contexts[-1]
        selected = next(row for row in context["person"]["enrolments"] if row["selected"])
        assert selected["status"] == "Completed"
        assert context["review"] is None and context["learner_status_href"] is None
        assert context["learning_sync"]["iso"] == stamp["synced_at"].isoformat(timespec="seconds")
        assert response.headers["cache-control"] == "private, no-store"
    finally:
        cli.reset(urls["owner"])


@pytest.mark.parametrize("path", ["/reports", "/"])
def test_learning_read_returns_no_store_503_after_three_changing_generations(client, callers, monkeypatch, path):
    original = data.read_sync_stamp
    reads = []

    def changing_stamp(conn):
        stamp = original(conn)
        reads.append(True)
        return {**stamp, "applied_snapshot": len(reads)}

    monkeypatch.setattr(data, "read_sync_stamp", changing_stamp)
    response = client.get(path, headers=callers["A"])
    assert len(reads) == 6
    assert response.status_code == 503
    assert response.headers["cache-control"] == "private, no-store"
    assert "Page unavailable" in response.text


def test_page_head_has_no_sync_stamp_and_an_overdue_sync_is_one_plain_line(client, callers, monkeypatch):
    import app.main as main
    fresh = client.get("/orders", headers=callers["A"]).text
    assert "head-stamp" not in fresh and "Records may be out of date" not in fresh and "Connected" not in fresh
    original = data.read_sync_stamp
    monkeypatch.setattr(data, "read_sync_stamp",
                        lambda conn: {**original(conn), "age_seconds": main.SYNC_OVERDUE_SECONDS + 60})
    stale = client.get("/orders", headers=callers["A"]).text
    assert stale.count("Records may be out of date.") == 1
    assert stale.index('class="sync-overdue') > stale.index("</header>"), "the overdue line is in the page head"


def test_reports_latest_completion_is_scoped_and_uses_recorded_dates(client, callers, customers, owner_conn, urls, monkeypatch):
    import app.main as main

    with as_ops(owner_conn):
        programmes = owner_conn.execute(
            """SELECT programme_id FROM enrolments WHERE customer_id = %s
               GROUP BY programme_id HAVING count(*) FILTER (WHERE status = 'completed') >= 2
               ORDER BY programme_id LIMIT 2""", [customers["A"]]).fetchall()
        assert len(programmes) == 2
        target, no_dates = (row["programme_id"] for row in programmes)
        today = datetime.datetime.now(main.UK_TIME).date()
        owner_conn.execute("UPDATE programmes SET starts_on = %s, ends_on = %s WHERE customer_id = %s AND programme_id IN (%s, %s)",
                           [today, today, customers["A"], target, no_dates])
        tied = owner_conn.execute(
            """SELECT person_id FROM enrolments WHERE customer_id = %s AND programme_id = %s
               AND status = 'completed' ORDER BY person_id LIMIT 2""", [customers["A"], target]).fetchall()
        owner_conn.execute("UPDATE enrolments SET completed_on = NULL WHERE customer_id = %s AND programme_id IN (%s, %s)",
                           [customers["A"], target, no_dates])
        owner_conn.execute("UPDATE enrolments SET completed_on = '2030-01-02' WHERE customer_id = %s AND programme_id = %s AND person_id = ANY(%s)",
                           [customers["A"], target, [row["person_id"] for row in tied]])
        owner_conn.execute("UPDATE enrolments SET completed_on = '2031-01-01' WHERE customer_id = %s AND programme_id = %s AND status = 'in progress'",
                           [customers["A"], target])
        expected_name = owner_conn.execute("SELECT full_name FROM people WHERE customer_id = %s AND person_id = %s",
                                           [customers["A"], tied[0]["person_id"]]).fetchone()["full_name"]
        expected_b = owner_conn.execute(
            """SELECT DISTINCT ON (e.programme_id) e.programme_id, e.person_id, e.completed_on, p.full_name
               FROM enrolments e JOIN people p USING (customer_id, person_id)
               WHERE e.customer_id = %s AND e.status = 'completed' AND e.completed_on IS NOT NULL
               ORDER BY e.programme_id, e.completed_on DESC, e.person_id""", [customers["B"]]).fetchall()
    contexts = []
    render = main.render_page

    def capture(request, template, **values):
        contexts.append(values)
        return render(request, template, **values)

    monkeypatch.setattr(main, "render_page", capture)
    try:
        assert client.get("/reports", headers=callers["A"]).status_code == 200
        programmes_a = {row["href"]: row for row in contexts[-1]["programmes"]}
        latest = programmes_a[f"/programmes/{target}"]["latest_completion"]
        assert latest == {"name": expected_name, "iso": "2030-01-02", "date_text": main.short_date(datetime.date(2030, 1, 2)),
                          "href": f"/programmes/{target}#learner-{tied[0]['person_id']}"}
        assert programmes_a[f"/programmes/{no_dates}"]["latest_completion"] is None
        assert client.get("/", headers=callers["A"]).status_code == 200
        overview_a = {row["href"]: row for row in contexts[-1]["running_programmes"]}
        assert overview_a[f"/programmes/{target}?from=overview"]["latest_completion"] == {
            **latest, "href": f"/programmes/{target}?from=overview#learner-{tied[0]['person_id']}"}
        assert overview_a[f"/programmes/{no_dates}?from=overview"]["latest_completion"] is None
        assert client.get("/", headers=callers["B"]).status_code == 200
        assert f"/programmes/{target}?from=overview" not in {row["href"] for row in contexts[-1]["running_programmes"]}
        assert client.get("/reports", headers=callers["B"]).status_code == 200
        programmes_b = {row["href"]: row for row in contexts[-1]["programmes"]}
        assert f"/programmes/{target}" not in programmes_b
        assert expected_b
        for row in expected_b:
            latest_b = programmes_b[f"/programmes/{row['programme_id']}"]["latest_completion"]
            assert latest_b == {"name": row["full_name"], "iso": row["completed_on"].isoformat(),
                                "date_text": main.short_date(row["completed_on"]),
                                "href": f"/programmes/{row['programme_id']}#learner-{row['person_id']}"}
    finally:
        cli.reset(urls["owner"])


def frozen_at(monkeypatch, day):
    """Makes the app's clock read noon on this day."""
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(day.year, day.month, day.day, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)


def refresh_target(html, path):
    """What Reports' "Check for updates" finds for one programme in a fresh copy of the page: the one element whose
    data-report-programme is the path, as (opening tag, the element's markup)."""
    tags = [m for m in re.finditer(r'<(li|section)\b[^>]*\bdata-report-programme="([^"]+)"[^>]*>', html) if m[2] == path]
    assert len(tags) == 1, f"{len(tags)} elements carry data-report-programme for {path}"
    end = html.index(f"</{tags[0][1]}>", tags[0].end())
    return tags[0][0], html[tags[0].start():end]


def test_reports_can_check_a_programme_that_has_just_finished(client, callers, customers, owner_conn, monkeypatch):
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT g.programme_id, g.ends_on FROM programmes g JOIN enrolments e USING (programme_id, customer_id)
               WHERE g.customer_id = %s AND e.status = 'in progress' AND g.ends_on IS NOT NULL
                 AND EXISTS (SELECT 1 FROM enrolments d WHERE d.programme_id = g.programme_id
                             AND d.status = 'completed' AND d.completed_on IS NOT NULL)
               ORDER BY g.ends_on DESC LIMIT 1""", [customers["A"]]).fetchone()
    path = f"/programmes/{programme['programme_id']}"
    opened = {}
    for day, state in ((programme["ends_on"], "running"), (programme["ends_on"] + datetime.timedelta(days=1), "finished")):
        frozen_at(monkeypatch, day)
        page = client.get("/reports", headers=callers["A"])
        assert page.status_code == 200
        tag, markup = refresh_target(page.text, path)
        counts = {name: re.search(rf'data-report-{name}="(\d+)"', tag) for name in ("completed", "enrolled", "in-progress")}
        assert counts["completed"] and counts["enrolled"], f"{state}: no counts for the update check"
        latest = re.search(r'class="[^"]*report-latest-link[^"]*"[^>]*\bhref="([^"]+)"[^>]*><span>[^<]+</span>, <time datetime="(\d{4}-\d{2}-\d{2})">', markup)
        assert latest, f"{state}: no latest completion for the update check"
        found = {name: m[1] for name, m in counts.items() if m} | {"latest": latest[1].split("#")[0]}
        if state == "running":
            assert tag.startswith("<section") and "report-programme" in tag
            opened = found
        else:
            assert tag.startswith("<li") and 'class="register register-finished"' in page.text
            assert found == opened, "the finished row gives the update check other figures than the running section"
            assert latest[1].startswith(path + "#learner-")
            finished = page.text[page.text.index('class="register register-finished"'):]
            ranges = re.findall(r'class="sheet-row-sub tabular date-range">([^<]*)<', finished)
            assert ranges, "the finished register shows each programme's dates"
            # Only the gaps around "to" may break; the words of each date are joined by non-breaking spaces.
            assert all(re.fullmatch(r"\d{1,2}\u00a0[A-Z][a-z]{2}\u00a0\d{4} to \d{1,2}\u00a0[A-Z][a-z]{2}\u00a0\d{4}", text)
                       for text in ranges), ranges


def test_reports_always_has_the_attendance_section_overview_links_to(client, callers, monkeypatch):
    import app.main as main

    for letter in ("A", "B"):
        overview = client.get("/", headers=callers[letter])
        if 'href="/reports#attendance"' in overview.text:
            assert 'id="attendance"' in client.get("/reports", headers=callers[letter]).text
    real = main.training_values

    def no_monthly_attendance(page, today):
        return {**real(page, today), "attendance": None}

    monkeypatch.setattr(main, "training_values", no_monthly_attendance)
    assert 'href="/reports#attendance"' in client.get("/", headers=callers["A"]).text
    reports = client.get("/reports", headers=callers["A"]).text
    section = reports.split('id="attendance"', 1)[1].split("</section>", 1)[0]
    assert 'class="sheet-empty empty-text"' in section and "No dated completions" in section


def test_roster_by_role_shows_each_learners_status_or_completion_date(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT programme_id, customer_id FROM enrolments WHERE customer_id = ANY(%s)
               GROUP BY programme_id, customer_id HAVING count(DISTINCT status) = 3
               ORDER BY programme_id LIMIT 1""", [[customers["A"], customers["B"]]]).fetchone()
    letter = "A" if programme["customer_id"] == customers["A"] else "B"
    with as_ops(owner_conn):
        enrolment = owner_conn.execute(
            """SELECT enrolment_id, completed_on FROM enrolments
               WHERE programme_id = %s AND status = 'completed' AND completed_on IS NOT NULL LIMIT 1""",
            [programme["programme_id"]]).fetchone()
        # One completed learner without a recorded date: the word, not a blank cell.
        owner_conn.execute("UPDATE enrolments SET completed_on = NULL WHERE enrolment_id = %s", [enrolment["enrolment_id"]])
    try:
        path = f"/programmes/{programme['programme_id']}"
        by_role = client.get(path + "?view=roles", headers=callers[letter]).text
        cells = re.findall(r'<span class="roster-completed tabular">(.*?)</span>\s*<span class="roster-attendance', by_role, re.S)
        assert cells and len(cells) == by_role.count("learning-roster-row press")
        assert all("<time datetime=" in cell or re.search(r'<span class="status status-\w+">[A-Z]', cell) for cell in cells)
        words = {re.search(r'<span class="status status-(\w+)">([^<]+)</span>', c).groups() for c in cells if "<time" not in c}
        assert words == {("accent", "In progress"), ("neutral", "Withdrawn"), ("success", "Completed")}
        assert any("<time datetime=" in cell for cell in cells), "a recorded date is kept"
        assert "<span>Status</span>" in by_role
        # By status the group row says it, so the column keeps only the date.
        by_status = client.get(path, headers=callers[letter]).text
        assert 'class="status status-' not in "".join(re.findall(r'<span class="roster-completed tabular">.*?</span>\s*<span class="roster-attendance', by_status, re.S))
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE enrolments SET completed_on = %s WHERE enrolment_id = %s",
                               [enrolment["completed_on"], enrolment["enrolment_id"]])


@pytest.mark.parametrize("paid", [False, True])
def test_order_document_links_follow_course_context(client, callers, customers, owner_conn, paid):
    with as_ops(owner_conn):
        order = owner_conn.execute(
            "SELECT order_id, reference FROM orders WHERE customer_id = %s AND (status = 'paid') = %s "
            "ORDER BY order_id LIMIT 1",
            [customers["A"], paid],
        ).fetchone()
    order_id = order["order_id"]
    label = "Receipt PDF" if paid else "Order PDF"
    detail = client.get(f"/orders/{order_id}", headers=callers["A"])
    assert f'href="/orders/{order_id}/document.pdf"' in detail.text
    assert f">{label}</span>" in detail.text
    course = re.search(r'href="(/products/[a-f0-9-]+\?order=[^"]+)"', detail.text)
    assert course
    course_page = client.get(unescape(course.group(1)), headers=callers["A"])
    # The booking it was opened from names that order; each row of the Orders register carries its own document,
    # so this order's document is offered once, in its row.
    booking = course_page.text.split('<section class="sheet-section course-booking', 1)[1].split("</section>", 1)[0]
    assert escape(order["reference"]).replace("-", "-<wbr>") in booking
    assert "/document.pdf" not in booking
    orders = course_page.text.split('id="course-order-list"', 1)[1].split("</section>", 1)[0]
    assert orders.count(f'href="/orders/{order_id}/document.pdf"') == 1
    assert f'<span class="visually-hidden">{label}, {escape(order["reference"])}</span>' in orders
    assert course_page.text.count(f"/orders/{order_id}/document.pdf") == 1
    assert course_page.text.count("/document.pdf") == orders.count('class="course-order-document press"')
    assert "Order documents" not in course_page.text


def test_signed_in_shell_names_the_product_without_a_second_heading(client, callers):
    for path in ("/", "/orders", "/me"):
        reply = client.get(path, headers=callers["A"])
        assert reply.status_code == 200
        assert '<a class="nav-item rail-brand press" href="/">' in reply.text
        assert '<a class="brand-compact press" href="/" aria-label="TrendCraft">' in reply.text
        assert "<span>TrendCraft</span></a>" in reply.text
        assert reply.text.count("<h1") == 1


def test_pages_without_the_shell_name_the_product_in_the_band(client, callers):
    outsider = header_for(REFUSED_TENANT, uuid.uuid4(), "Tester")
    for path, headers, status in (("/", callers["unassigned"], 200), ("/", outsider, 403), ("/signed-out", {}, 200),
                                  ("/privacy", {}, 200), ("/faq", {}, 200), ("/no-such-page", {}, 404)):
        reply = client.get(path, headers=headers)
        assert reply.status_code == status, path
        assert 'class="sidebar"' not in reply.text, path
        assert '<a class="band-brand press" href="/">' in reply.text, path
        assert "<span>TrendCraft</span></a>" in reply.text, path
        assert reply.text.count("<h1") == 1, path
    assert "band-brand" not in client.get("/", headers=callers["A"]).text


def test_not_found_keeps_the_signed_in_shell_and_tells_nothing_about_the_address(client, callers, customers):
    """A signed-in member keeps their rail on the not-found page, with no tab lit; the page is the same bytes for a
    missing address, a malformed ID and a staff address. Signed out, the page has no shell."""
    reference = client.get("/no-such-page", headers=callers["A"])
    assert reference.status_code == 404
    assert 'class="sidebar"' in reference.text and 'aria-current="page"' not in reference.text
    for path in ("/orders/not-an-id", f"/orders/{uuid.uuid4()}", "/admin", "/admin/audit-rows"):
        reply = client.get(path, headers=callers["A"])
        assert (reply.status_code, reply.content) == (404, reference.content), path
    assert client.get("/no-such-page", headers=callers["B"]).content != reference.content
    signed_out = client.get("/no-such-page")
    assert signed_out.status_code == 404 and 'class="sidebar"' not in signed_out.text


def test_each_side_column_is_a_named_landmark(client, callers):
    for path in ("/", "/orders", "/products", "/people", "/reports"):
        page = client.get(path, headers=callers["A"])
        assert page.status_code == 200
        asides = re.findall(r"<aside [^>]*>", page.text)
        assert asides and all('aria-label="' in aside for aside in asides), (path, asides)
