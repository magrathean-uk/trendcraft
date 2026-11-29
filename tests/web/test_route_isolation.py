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

import os
import uuid

import pytest
from starlette.routing import Mount

from app import identity, profile_photo
from app.main import create_app
from checks.build_check import customer_tables
from tests.conftest import as_ops, connect
from tests.web.conftest import CANARY_COLUMNS, first_id, object_id_in


# Routes anyone may open without signing in. Nothing on them depends on a customer.
PUBLIC_ROUTES = {"/healthz", "/healthz/", "/privacy", "/faq", "/how-it-works", "/signed-out", "/favicon.ico", "/robots.txt", "/static",
                 "/static/portal.css", "/static/sign-in.css"}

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
STAFF_ROUTES = {"/admin", "/admin/operations", "/admin/users/{user_id}", "/admin/state",
                "/admin/audit-rows", "/admin/assign", "/admin/access",
                "/admin/simulate-change", "/admin/sync"}

# Customer forms that name a customer: naming one the caller holds no membership for must change nothing and get
# exactly the not-found page.
SWITCH_ROUTES = {"/switch"}

# The caller's own data from outside the database (the Microsoft photo): no customer data, no parameter, sign-in needed.
SELF_ROUTES = {"/me/photo"}
PHOTO_ROUTES = {"/people/{person_id}/photo"}

# The screens show enrolment aggregates. Compare those with independent customer totals below
# and let the database suite check individual enrolments. Report programme names have their own canaries.
TABLES_WITHOUT_CANARY = {"enrolments"}


def live_routes():
    """One (method, path) pair for each method on each registered route."""
    for route in create_app().routes:
        for method in sorted(route.methods) if not isinstance(route, Mount) else ("GET",):
            yield method, route.path


def other_customers_canaries(canaries, customer_id):
    return [c for owner, tables in canaries.items() if owner != customer_id for words in tables.values() for c in words]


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


def check_person_photo_route(client, callers, customers):
    own_id = first_id("people", "person_id", customers["A"])
    other_id = first_id("people", "person_id", customers["B"])
    png = b"\x89PNG\r\n\x1a\n" + b"test-image" + profile_photo.PNG_END
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
        conn.execute(
            "UPDATE people SET directory_tenant_id = %s, directory_object_id = %s, "
            "directory_display_name = %s, directory_photo = %s, directory_photo_type = %s WHERE person_id = %s",
            [uuid.uuid4(), uuid.uuid4(), "Directory Person", png, "image/png", own_id],
        )
    response = client.get(f"/people/{own_id}/photo", headers=callers["A"])
    assert response.status_code == 200 and response.content == png
    assert response.headers["cache-control"] == "private, max-age=300"
    hidden = client.get(f"/people/{own_id}/photo", headers=callers["B"])
    missing = client.get(f"/people/{uuid.uuid4()}/photo", headers=callers["B"])
    assert hidden.headers["cache-control"] == missing.headers["cache-control"] == "private, no-store"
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
    if path == "/admin/users/{user_id}":
        with connect(os.environ["OWNER_DATABASE_URL"]) as conn, as_ops(conn):
            row = conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [object_id_in(callers["staff"])]).fetchone()
        path = path.replace("{user_id}", str(row["user_id"]))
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
    if path == "/admin/users/{user_id}":
        path = path.replace("{user_id}", str(uuid.uuid4()))
    for headers in callers.values():
        for suffix in ("/", "//"):
            reply = client.request(method, path + suffix, headers=headers, follow_redirects=False)
            assert (reply.status_code, reply.content) == (404, not_found_for(headers))
            assert reply.headers["cache-control"] == "private, no-store"
            assert "location" not in reply.headers


def test_static_file_slash_variants_are_unknown(client, not_found_for):
    path = "/static/css/tokens.css"
    assert client.get(path).status_code == 200
    for suffix in ("/", "//"):
        reply = client.get(path + suffix, follow_redirects=False)
        assert (reply.status_code, reply.content) == (404, not_found_for({}))
        assert "location" not in reply.headers


def test_staff_register_uses_names_verified_for_the_exact_account(monkeypatch):
    import json

    from app.web.routes.admin import user_row

    tenant = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    other_tenant = "22222222-2222-4222-8222-222222222222"
    account = "33333333-3333-4333-8333-333333333333"
    row = {"user_id": uuid.uuid4(), "tenant_id": tenant, "object_id": account, "customer_ids": [],
           "customer_names": [], "is_staff": False, "kind": None, "first_seen": None, "last_seen": None}
    monkeypatch.setenv("PORTAL_VERIFIED_ACCOUNT_NAMES", '{"' + tenant + ':' + account + '": "Example User"}')
    assert user_row(row)["name"] == "Example User"
    assert user_row({**row, "tenant_id": other_tenant})["name"] == "Unverified account"
    monkeypatch.setenv("PORTAL_VERIFIED_ACCOUNT_NAMES", json.dumps({f"{tenant.upper()}:{account}": "Wrong Name",
                                                                    f"{tenant}:{account}": "Bad\nName"}))
    assert user_row(row)["name"] == "Unverified account"
    monkeypatch.setenv("PORTAL_VERIFIED_ACCOUNT_NAMES", "not json")
    assert user_row(row)["name"] == "Unverified account"


def test_staff_register_and_detail_show_a_verified_directory_name(client, callers, urls, monkeypatch):
    import json

    from tests.web.conftest import ALLOWED_TENANT

    object_id = object_id_in(callers["unassigned"])
    monkeypatch.setenv("PORTAL_VERIFIED_ACCOUNT_NAMES", json.dumps({f"{ALLOWED_TENANT}:{object_id}": "Morgan Example"}))
    with connect(urls["owner"]) as conn, as_ops(conn):
        user_id = conn.execute("SELECT user_id FROM app_users WHERE tenant_id = %s AND object_id = %s",
                               (ALLOWED_TENANT, object_id)).fetchone()["user_id"]
    register = client.get("/admin", headers=callers["staff"])
    details = client.get(f"/admin/users/{user_id}", headers=callers["staff"])
    assert register.status_code == details.status_code == 200
    assert "Morgan Example" in register.text
    assert "Morgan Example" in details.text
