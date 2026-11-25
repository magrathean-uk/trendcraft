# What it is for: the read-only queries behind every page: the customer pages (as portal_app) and the staff page (as portal_ops).
# What uses it: app/main.py, inside db.customer_request for customer pages and db.staff_transaction for the admin page.
# What would break without it: no page would have anything to show.
#
# Customer queries never filter on customer_id themselves. Row-level security in the
# database returns only the signed-in customer's rows, so "SELECT ... FROM orders" is
# already "this customer's orders". A query here that names a customer would be a bug.

import re

CANONICAL_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
OPEN_ORDER_STATUSES = ("confirmed", "delivered", "invoiced")


def uuid_text_or_none(text):
    """An ID from a web address or a form, lower-cased, or None if it is not exactly a UUID."""
    return text.lower() if CANONICAL_UUID.fullmatch(text or "") else None


def has_control_characters(text):
    return CONTROL_CHARACTERS.search(text) is not None


# ---------------------------------------------------------------------------
# Customer pages (portal_app, inside db.customer_request)
# ---------------------------------------------------------------------------

def read_customer(conn):
    """The signed-in customer's own record."""
    return conn.execute(
        "SELECT customer_id, reference, name, status, sector, city, client_since FROM customers").fetchone()


def read_point_of_contact(conn):
    """The customer's account manager."""
    return conn.execute(
        "SELECT full_name, job_title, email, phone FROM account_managers ORDER BY full_name LIMIT 1").fetchone()


def read_sync_stamp(conn):
    """When the data last came from the upstream systems, and how many seconds ago."""
    return conn.execute(
        """SELECT synced_at, extract(epoch FROM now() - synced_at)::int AS age_seconds
           FROM sync_status""").fetchone()


def read_overview_metrics(conn):
    """A few headline numbers for the overview page."""
    return conn.execute(
        """SELECT
             (SELECT count(*) FROM orders) AS orders,
             (SELECT count(*) FROM orders WHERE status = ANY(%s)) AS open_orders,
             (SELECT count(*) FROM people WHERE kind = 'learner') AS learners,
             (SELECT count(*) FROM programmes) AS programmes,
             (SELECT round(100.0 * count(*) FILTER (WHERE status = 'completed') / nullif(count(*), 0))
                FROM enrolments) AS completion_pct,
             (SELECT round(avg(attendance_pct)) FROM enrolments) AS attendance_pct""",
        [list(OPEN_ORDER_STATUSES)],
    ).fetchone()


def read_orders(conn):
    """Every order, newest first, with its line count and total."""
    return conn.execute(
        """SELECT o.order_id, o.reference, o.ordered_on, o.status, o.purchase_order,
                  count(l.line_id) AS lines,
                  coalesce(sum(l.quantity::bigint * l.unit_price_pence), 0) AS total_pence
           FROM orders o LEFT JOIN order_lines l ON l.customer_id = o.customer_id AND l.order_id = o.order_id
           GROUP BY o.order_id
           ORDER BY o.ordered_on DESC, o.reference""").fetchall()


def read_recent_orders(conn):
    """The three newest orders, for the Overview."""
    return read_orders(conn)[:3]


def read_order(conn, order_id):
    """One order and its lines, or None. Another customer's order and a missing one
    both come back as None: row-level security hides the first."""
    if order_id is None:
        return None
    order = conn.execute(
        """SELECT order_id, reference, ordered_on, status, purchase_order FROM orders WHERE order_id = %s""",
        [order_id]).fetchone()
    if order is None:
        return None
    order["lines"] = conn.execute(
        """SELECT p.reference AS product_reference, p.name AS product_name, l.quantity, l.unit_price_pence,
                  l.quantity::bigint * l.unit_price_pence AS line_pence
           FROM order_lines l JOIN products p ON p.customer_id = l.customer_id AND p.product_id = l.product_id
           WHERE l.order_id = %s
           ORDER BY p.reference""",
        [order_id]).fetchall()
    order["total_pence"] = sum(line["line_pence"] for line in order["lines"])
    return order


def read_products(conn):
    return conn.execute(
        "SELECT reference, name, format, price_pence FROM products ORDER BY name").fetchall()


def read_people(conn, kind):
    """The fictional client contacts or learners. Never the sign-in table."""
    return conn.execute(
        "SELECT reference, full_name, job_title, email FROM people WHERE kind = %s ORDER BY full_name",
        [kind]).fetchall()


def read_enrolled_learner_count(conn):
    """How many different learners are enrolled on any programme (one person on two programmes counts once)."""
    return conn.execute("SELECT count(DISTINCT person_id) AS learners FROM enrolments").fetchone()["learners"]


def read_programme_reports(conn):
    """Attendance, completion and scores per programme, worked out from the enrolments."""
    return conn.execute(
        """SELECT g.reference, g.name, g.starts_on, g.ends_on,
                  count(e.enrolment_id) AS enrolled,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'completed') AS completed,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'in progress') AS in_progress,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'withdrawn') AS withdrawn,
                  round(avg(e.attendance_pct)) AS attendance_pct,
                  round(avg(e.score)) AS average_score
           FROM programmes g
           LEFT JOIN enrolments e ON e.customer_id = g.customer_id AND e.programme_id = g.programme_id
           GROUP BY g.programme_id
           ORDER BY g.starts_on, g.reference""").fetchall()


# ---------------------------------------------------------------------------
# One function per customer page: everything that page shows, read in the one
# request transaction. Every page also carries the customer record for its header.
# ---------------------------------------------------------------------------

def read_overview_page(conn):
    return {"customer": read_customer(conn), "contact": read_point_of_contact(conn),
            "stamp": read_sync_stamp(conn), "metrics": read_overview_metrics(conn),
            "recent_orders": read_recent_orders(conn)}


def read_orders_page(conn):
    return {"customer": read_customer(conn), "orders": read_orders(conn)}


def read_order_page(conn, order_id):
    return {"customer": read_customer(conn), "order": read_order(conn, order_id)}


def read_products_page(conn):
    return {"customer": read_customer(conn), "products": read_products(conn)}


def read_people_page(conn):
    return {"customer": read_customer(conn), "contacts": read_people(conn, "contact"),
            "learners": read_people(conn, "learner")}


def read_reports_page(conn):
    return {"customer": read_customer(conn), "programmes": read_programme_reports(conn),
            "learners": read_enrolled_learner_count(conn)}


def read_contact_page(conn):
    return {"customer": read_customer(conn), "contact": read_point_of_contact(conn)}


def read_who_am_i_page(conn):
    return {"customer": read_customer(conn)}


# ---------------------------------------------------------------------------
# Staff page (portal_ops, inside db.staff_transaction)
# ---------------------------------------------------------------------------

def read_users_for_staff(conn):
    """Every signed-in user with their customer, if any. Pending users have none."""
    return conn.execute(
        """SELECT u.user_id, u.tenant_id, u.object_id, u.first_seen, u.last_seen, u.is_staff,
                  c.customer_id, c.name AS customer_name
           FROM app_users u
           LEFT JOIN membership m ON m.user_id = u.user_id
           LEFT JOIN customers c ON c.customer_id = m.customer_id
           ORDER BY u.last_seen DESC""").fetchall()


def read_customers_for_staff(conn):
    return conn.execute("SELECT customer_id, reference, name, status FROM customers ORDER BY name").fetchall()


def customer_exists_for_staff(conn, customer_id):
    return conn.execute("SELECT 1 FROM customers WHERE customer_id = %s", [customer_id]).fetchone() is not None


def user_exists_for_staff(conn, user_id):
    return conn.execute("SELECT 1 FROM app_users WHERE user_id = %s", [user_id]).fetchone() is not None

