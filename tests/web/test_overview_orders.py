# What it is for: proves the Overview figures and the Orders pages (the register, an order, its receipt and spend) show only the signed-in customer's own rows, with the right course names, quantities and contacts.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: an order or a total could show another customer's rows or a wrong figure, and the route-isolation sweep would not notice a wrong number.

import datetime
import re
import uuid
from html import unescape

from app import db, queries
from app.web.routes.orders import orders_values
from tests.conftest import as_ops, connect
from tests.web.conftest import ALLOWED_TENANT, first_id, header_for, object_id_in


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


# ---------------------------------------------------------------------------
# Counts: the overview's numbers cover only the customer's own rows
# ---------------------------------------------------------------------------

def test_overview_counts_only_the_customers_own_rows(member_of, customers, owner_conn):
    for letter in ("A", "B"):
        tenant_id, object_id, _user_id = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            shown = queries.read_overview_metrics(conn)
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


def test_recent_overview_orders_show_the_three_latest_orders_with_their_course_names(member_of, customers):
    tenant_id, object_id, _user_id = member_of(customers["A"])
    with db.customer_request(tenant_id, object_id) as (conn, _user):
        orders = queries.read_orders(conn)
        recent = queries.read_recent_orders(conn)
        assert len(recent) == 3
        assert [order["order_id"] for order in recent] == [order["order_id"] for order in orders[:3]]
        for order in orders:
            lines = queries.read_order(conn, order["order_id"])["lines"]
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
        # The counts are the figures'; the head has no line to repeat them in.
        assert 'class="head-meta"' not in page.text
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
    monkeypatch.setattr(queries, "read_point_of_contact", lambda conn: None)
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
    assert 'class="head-meta"' not in page
    labels = re.findall(r'<dt class="figure-label">.*?<span>([^<]+)</span></dt>', page)
    assert labels == ["Courses", "Booked units", "Programmes", "List prices"]
    for heading in ("catalogue-heading", "booked-units"):
        assert re.search(rf'<h2 class="sheet-title" id="{heading}">[^<]+</h2>', page), heading
    assert " in total<" not in page
    # Booked units are the side column's alone; each row's format is its own second line, not a Formats list.
    assert 'id="formats-heading"' not in page
    catalogue = page.split('id="catalogue-heading"', 1)[1].split('<aside', 1)[0]
    assert "Booked units" not in catalogue and "product-units" not in catalogue
