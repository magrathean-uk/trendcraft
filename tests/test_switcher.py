# What it is for: proves the organisation switcher and per-customer access through HTTP: a switch shows the other customer's records and nothing of the first, anything that is not one of the caller's memberships is refused and audited, and nothing the browser sends can choose a customer.
# What uses it: pytest, through ./check.sh.
# What would break without it: a forged form, cookie or header could move someone into a customer they were never given, or staff access changes could go unrecorded.
import re
import uuid
from html import escape, unescape

import pytest

from app import db
from tests.conftest import as_ops
from tests.test_request_flow import (SAME_SITE, audit_rows_for, client, header_for, make_member, make_staff,  # noqa: F401
                                     new_caller, user_id_of, ALLOWED_TENANT)


def references_on(page, customer_refs):
    return {ref for ref in customer_refs if ref in page}


@pytest.fixture
def order_refs(owner_conn, customers):
    """Every order reference by customer letter, so a page can be checked for both customers' records."""
    with as_ops(owner_conn):
        return {letter: {r["reference"] for r in owner_conn.execute(
            "SELECT reference FROM orders WHERE customer_id = %s", [customers[letter]])} for letter in "ABC"}


@pytest.fixture
def two_customer_caller(new_caller, owner_conn, customers):
    """Headers for a person holding A (granted first) and B, and their object ID."""
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    make_member(owner_conn, object_id, customers["B"])
    return headers, object_id


def chosen_of(owner_conn, object_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT chosen_customer_id FROM app_users WHERE object_id = %s",
                                  [object_id]).fetchone()["chosen_customer_id"]


def customer_name(owner_conn, customer_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT name FROM customers WHERE customer_id = %s", [customer_id]).fetchone()["name"]


def active_organisation(page):
    """The organisation displayed by the picker in the navigation."""
    return unescape(re.search(r'class="org-text">([^<]*)</span>', page).group(1))


def switch(client, headers, customer_id, return_to="/", extra=SAME_SITE):
    return client.post("/switch", data={"customer_id": str(customer_id), "return_to": return_to},
                       headers={**headers, **extra}, follow_redirects=False)


# ---------------------------------------------------------------------------
# The switch
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("return_to", ["/", "/orders", "/products", "/people", "/reports"])
def test_switch_shows_the_other_customer_and_returns_to_the_same_section(
        return_to, client, two_customer_caller, owner_conn, customers, order_refs):
    headers, object_id = two_customer_caller
    before = client.get("/orders", headers=headers).text
    assert references_on(before, order_refs["A"]) and not references_on(before, order_refs["B"])

    reply = switch(client, headers, customers["B"], return_to)
    assert (reply.status_code, reply.headers["location"]) == (303, return_to)
    assert reply.headers["cache-control"] == "private, no-store"
    assert chosen_of(owner_conn, object_id) == customers["B"]

    after = client.get("/orders", headers=headers).text
    assert references_on(after, order_refs["B"]), "the switched-to customer's orders must show"
    assert not references_on(after, order_refs["A"]), "nothing of the first customer may remain"
    overview = client.get("/", headers=headers).text
    assert active_organisation(overview) == customer_name(owner_conn, customers["B"])

    switched = [r for r in audit_rows_for(owner_conn, object_id) if r["event"] == "switch customer"]
    assert [(r["outcome"], r["customer_id"]) for r in switched] == [("customer switched", customers["B"])]


@pytest.mark.parametrize("return_to", ["", "/orders/" + str(uuid.uuid4()), "/admin", "/me", "https://elsewhere.example.invalid/",
                                       "//elsewhere.example.invalid", "/orders?x=1", "/people/"])
def test_switch_from_any_other_page_returns_to_overview(return_to, client, two_customer_caller, customers):
    headers, _object_id = two_customer_caller
    reply = switch(client, headers, customers["B"], return_to)
    assert (reply.status_code, reply.headers["location"]) == (303, "/")


@pytest.mark.parametrize("target", ["C", "random", "malformed", "empty"])
def test_switch_to_a_customer_without_a_membership_is_refused_and_audited(
        target, client, two_customer_caller, owner_conn, customers, order_refs):
    headers, object_id = two_customer_caller
    value = {"C": str(customers["C"]), "random": str(uuid.uuid4()), "malformed": "not-an-id", "empty": ""}[target]
    not_found = client.get("/unknown-address", headers=headers)
    reply = switch(client, headers, value, "/orders")
    assert (reply.status_code, reply.content) == (404, not_found.content)
    assert chosen_of(owner_conn, object_id) is None
    page = client.get("/orders", headers=headers).text
    assert references_on(page, order_refs["A"]) and not references_on(page, order_refs["C"] | order_refs["B"])
    refused = [r for r in audit_rows_for(owner_conn, object_id) if r["event"] == "switch customer"]
    assert [(r["outcome"], r["customer_id"], r["target_id"]) for r in refused] == [
        ("switch refused", customers["A"], value or None)]


def test_switch_by_someone_with_no_membership_is_refused(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    reply = switch(client, headers, customers["A"])
    assert reply.status_code == 404
    assert "not yet assigned" in client.get("/", headers=headers).text
    refused = [r for r in audit_rows_for(owner_conn, object_id) if r["event"] == "switch customer"]
    assert [(r["outcome"], r["customer_id"]) for r in refused] == [("switch refused", None)]


def test_get_on_the_switch_address_changes_nothing(client, two_customer_caller, owner_conn, customers):
    headers, object_id = two_customer_caller
    not_found = client.get("/unknown-address", headers=headers)
    for query in ("", f"?customer_id={customers['B']}&return_to=/orders"):
        reply = client.get("/switch" + query, headers=headers, follow_redirects=False)
        assert (reply.status_code, reply.content) == (404, not_found.content)
    assert chosen_of(owner_conn, object_id) is None


@pytest.mark.parametrize("extra", [{}, {"Origin": "https://elsewhere.example.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                                   {"Sec-Fetch-Site": "same-site", "Origin": "https://elsewhere.example.invalid"},
                                   {"Origin": "null"}])
def test_a_cross_site_switch_is_refused_audited_and_changes_nothing(extra, client, two_customer_caller, owner_conn, customers):
    headers, object_id = two_customer_caller
    reply = switch(client, headers, customers["B"], "/orders", extra=extra)
    assert reply.status_code == 403
    assert chosen_of(owner_conn, object_id) is None
    rows = [r["outcome"] for r in audit_rows_for(owner_conn, object_id) if r["event"] == "switch customer"]
    assert rows == ["cross-site form refused"]


def test_the_customer_named_in_the_query_string_is_ignored(client, two_customer_caller, owner_conn, customers):
    """Only the form field names the customer; a query parameter naming B beside a form naming nothing is refused."""
    headers, object_id = two_customer_caller
    reply = client.post(f"/switch?customer_id={customers['B']}", data={"return_to": "/"},
                        headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 404
    assert chosen_of(owner_conn, object_id) is None


def test_forged_cookies_headers_and_query_parameters_change_nothing(client, two_customer_caller, owner_conn, customers,
                                                                   order_refs):
    headers, object_id = two_customer_caller
    b = str(customers["B"])
    forged_headers = {**headers, "X-Customer-Id": b, "X-Customer": b, "X-Organisation": b, "Customer-Id": b}
    client.cookies.update({"customer_id": b, "customer": b, "organisation": b, "chosen_customer_id": b})
    try:
        for path in ("/", "/orders", "/products", "/people", "/reports", "/me"):
            page = client.get(f"{path}?customer_id={b}&customer={b}&organisation={b}", headers=forged_headers)
            assert page.status_code == 200
            assert active_organisation(page.text) == customer_name(owner_conn, customers["A"]), path
            assert not references_on(page.text, order_refs["B"]), path
    finally:
        client.cookies.clear()
    assert chosen_of(owner_conn, object_id) is None


def test_the_other_customers_record_stays_not_found_and_audited_while_the_first_is_chosen(
        client, two_customer_caller, owner_conn, customers):
    headers, object_id = two_customer_caller
    with as_ops(owner_conn):
        b_order = owner_conn.execute("SELECT order_id FROM orders WHERE customer_id = %s LIMIT 1",
                                     [customers["B"]]).fetchone()["order_id"]
    not_found = client.get(f"/orders/{uuid.uuid4()}", headers=headers)
    reply = client.get(f"/orders/{b_order}", headers=headers)
    assert (reply.status_code, reply.content) == (404, not_found.content)
    misses = [r for r in audit_rows_for(owner_conn, object_id) if r["event"] == "detail not found"]
    assert (misses[-1]["customer_id"], misses[-1]["target_id"]) == (customers["A"], str(b_order))
    # After switching to B, the same address is B's own order.
    assert switch(client, headers, customers["B"]).status_code == 303
    assert client.get(f"/orders/{b_order}", headers=headers).status_code == 200


def test_a_removed_chosen_customer_falls_back_to_the_other(client, two_customer_caller, owner_conn, customers):
    headers, object_id = two_customer_caller
    assert switch(client, headers, customers["B"]).status_code == 303
    with as_ops(owner_conn):
        db.remove_membership(owner_conn, user_id_of(owner_conn, object_id), customers["B"])
    assert chosen_of(owner_conn, object_id) is None
    page = client.get("/", headers=headers).text
    fact = re.search(r'<dl class="menu-facts"><div><dt>Customer</dt><dd>([^<]*)</dd>', page)
    assert fact is not None, "the account menu must identify the remaining customer"
    assert unescape(fact.group(1)) == customer_name(owner_conn, customers["A"])
    assert "data-org-switch" not in page


# ---------------------------------------------------------------------------
# Staff: access per customer
# ---------------------------------------------------------------------------

def held_by(owner_conn, user_id):
    with as_ops(owner_conn):
        return {r["customer_id"] for r in owner_conn.execute("SELECT customer_id FROM membership WHERE user_id = %s",
                                                             [user_id])}


def test_staff_grant_and_remove_each_customer_separately_with_an_audit_row_each(client, new_caller, owner_conn, customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    user_id = user_id_of(owner_conn, person_object)

    def save(*letters):
        form = {"user_id": str(user_id), "customer_id": [str(customers[letter]) for letter in letters]}
        reply = client.post("/admin/access", data=form, headers={**staff, **SAME_SITE}, follow_redirects=False)
        assert (reply.status_code, reply.headers["location"]) == (303, "/admin")
        return held_by(owner_conn, user_id)

    assert save("A", "B") == {customers["A"], customers["B"]}
    assert save("B") == {customers["B"]}
    assert save("B", "C") == {customers["B"], customers["C"]}
    assert save("B", "C") == {customers["B"], customers["C"]}  # nothing changed, nothing logged
    assert save() == set()
    assert "not yet assigned" in client.get("/", headers=person).text
    rows = [(r["outcome"], r["customer_id"], r["target_id"]) for r in audit_rows_for(owner_conn, staff_object)
            if r["event"] == "staff assign"]
    u = str(user_id)
    assert rows == [("membership assigned", customers["B"], u), ("membership removed", customers["A"], u),
                    ("membership assigned", customers["C"], u),
                    ("membership removed", customers["B"], u), ("membership removed", customers["C"], u)]


def test_staff_remove_one_customer_keeps_the_others(client, new_caller, owner_conn, customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    person, person_object = new_caller()
    for letter in "AB":
        make_member(owner_conn, person_object, customers[letter])
    user_id = user_id_of(owner_conn, person_object)
    reply = client.post("/admin/remove", data={"user_id": str(user_id), "customer_id": str(customers["A"])},
                        headers={**staff, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 303
    assert held_by(owner_conn, user_id) == {customers["B"]}
    reply = client.post("/admin/assign", data={"user_id": str(user_id), "customer_id": str(customers["C"])},
                        headers={**staff, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 303
    assert held_by(owner_conn, user_id) == {customers["B"], customers["C"]}, "a grant adds; it never replaces"
    rows = [(r["outcome"], r["customer_id"]) for r in audit_rows_for(owner_conn, staff_object) if r["event"] == "staff assign"]
    assert rows == [("membership removed", customers["A"]), ("membership assigned", customers["C"])]


@pytest.mark.parametrize("bad", ["unknown customer", "malformed customer", "unknown user"])
def test_staff_access_form_with_an_unknown_value_changes_nothing(bad, client, new_caller, owner_conn, customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    user_id = user_id_of(owner_conn, person_object)
    form = {"user_id": str(user_id), "customer_id": [str(customers["B"])]}
    if bad == "unknown customer":
        form["customer_id"].append(str(uuid.uuid4()))
    elif bad == "malformed customer":
        form["customer_id"].append("nope")
    else:
        form["user_id"] = str(uuid.uuid4())
    reply = client.post("/admin/access", data=form, headers={**staff, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 404
    assert held_by(owner_conn, user_id) == {customers["A"]}


def test_a_non_staff_caller_cannot_change_access(client, two_customer_caller, owner_conn, customers):
    headers, object_id = two_customer_caller
    user_id = user_id_of(owner_conn, object_id)
    not_found = client.get("/unknown-address", headers=headers)
    for path, form in (("/admin/access", {"user_id": str(user_id), "customer_id": [str(customers["C"])]}),
                       ("/admin/assign", {"user_id": str(user_id), "customer_id": str(customers["C"])}),
                       ("/admin/remove", {"user_id": str(user_id), "customer_id": str(customers["A"])})):
        reply = client.post(path, data=form, headers={**headers, **SAME_SITE}, follow_redirects=False)
        assert (reply.status_code, reply.content) == (404, not_found.content), path
    assert held_by(owner_conn, user_id) == {customers["A"], customers["B"]}
    refused = [r["outcome"] for r in audit_rows_for(owner_conn, object_id) if r["event"] == "staff assign"]
    assert refused == ["staff access refused"] * 3


# ---------------------------------------------------------------------------
# The control's markup
# ---------------------------------------------------------------------------

def test_one_customer_gets_no_switcher_markup(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    for path in ("/", "/orders", "/me"):
        page = client.get(path, headers=headers).text
        assert "data-org-switch" not in page and 'action="/switch"' not in page and "org-" not in page, path
        assert 'class="menu-facts"' in page, "the account menu keeps the plain customer fact"


def test_two_customers_get_the_switcher_with_the_current_one_marked(client, two_customer_caller, owner_conn, customers):
    headers, _object_id = two_customer_caller
    names = {letter: customer_name(owner_conn, customers[letter]) for letter in "AB"}
    page = client.get("/orders", headers=headers).text
    rail, menu = (re.search(rf'<details class="org-switch org-switch-{place}" data-org-switch>.*?</details>', page, re.S)
                  for place in ("rail", "menu"))
    assert rail and menu, "the rail and the phone's account menu each carry the switcher"
    for found in (rail.group(0), menu.group(0)):
        assert f'aria-label="Organisation: {escape(names["A"])}"' in found
        assert '<form class="org-menu" method="post" action="/switch">' in found
        assert '<input type="hidden" name="return_to" value="/orders">' in found
        assert "org-tick" not in found
        options = re.findall(r'<button class="org-option press" type="submit" name="customer_id" value="([^"]+)"'
                             r'( aria-current="true")?><span class="org-option-name">([^<]+)</span>', found)
        assert [(value, bool(current), unescape(name)) for value, current, name in options] == sorted(
            [(str(customers["A"]), True, names["A"]), (str(customers["B"]), False, names["B"])], key=lambda o: o[2])
    # The rail's switcher sits directly above the account button.
    foot = page.split('<div class="rail-foot">', 1)[1].split("</nav>", 1)[0]
    assert foot.index("org-switch-rail") < foot.index("account-button-wide")
    assert "data-theme-control" not in foot
    # A record page returns to Overview after a switch.
    with as_ops(owner_conn):
        order = owner_conn.execute("SELECT order_id FROM orders WHERE customer_id = %s LIMIT 1",
                                   [customers["A"]]).fetchone()["order_id"]
    detail = client.get(f"/orders/{order}", headers=headers).text
    assert '<input type="hidden" name="return_to" value="/">' in detail


def test_admin_shows_one_row_per_person_with_a_tick_box_per_customer(client, new_caller, two_customer_caller, owner_conn,
                                                                      customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    _headers, object_id = two_customer_caller
    user_id = str(user_id_of(owner_conn, object_id))
    page = client.get("/admin", headers=staff).text
    rows = re.findall(rf'<li class="access-row" data-key="{user_id}">.*?</li>', page, re.S)
    assert len(rows) == 1, "a person with two customers is one row"
    ticks = re.findall(r'<input type="checkbox" name="customer_id" value="([^"]+)"( checked)?>', rows[0])
    with as_ops(owner_conn):
        every = [str(r["customer_id"]) for r in owner_conn.execute("SELECT customer_id FROM customers ORDER BY name")]
        with_access = owner_conn.execute("SELECT count(DISTINCT user_id) AS n FROM membership").fetchone()["n"]
        waiting = owner_conn.execute("""SELECT count(*) AS n FROM app_users u
                                        WHERE NOT EXISTS (SELECT 1 FROM membership m WHERE m.user_id = u.user_id)""").fetchone()["n"]
    assert [value for value, _ in ticks] == every
    assert {value for value, held in ticks if held} == {str(customers["A"]), str(customers["B"])}
    assert 'action="/admin/access"' in rows[0]
    figures = dict(re.findall(r'<dt class="figure-label">(?:<svg[^>]*><use[^>]*/></svg>)?<span>([^<]+)</span></dt>\s*<dd class="figure-value tabular"[^>]*>'
                              r'(?:<span class="figure-sign">[^<]*</span>)?<span data-roll>([^<]+)</span>', page))
    assert figures["With access"] == f"{with_access:,}" and figures["Waiting"] == f"{waiting:,}"
    assert f"<span>{with_access} with access</span><span>{waiting} waiting</span>" in page
