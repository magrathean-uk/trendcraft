# What it is for: the read-only queries behind every page: the customer pages (as portal_app) and the staff page (as portal_ops).
# What uses it: the route modules in app/web/routes and app/web/gate.py, inside db.customer_request for customer pages and db.staff_transaction for the admin page.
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
        """SELECT applied_snapshot, synced_at, extract(epoch FROM now() - synced_at)::int AS age_seconds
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


def _read_orders_with_product_names(conn, limit=None):
    """Orders with their distinct course names and references, line count and total."""
    limit_clause = "LIMIT %s" if limit is not None else ""
    parameters = [limit] if limit is not None else None
    return conn.execute(
        f"""WITH candidate_orders AS (
               SELECT order_id, customer_id, reference, ordered_on, status, purchase_order
               FROM orders
               ORDER BY ordered_on DESC, reference
               {limit_clause}
           )
           SELECT o.order_id, o.reference, o.ordered_on, o.status, o.purchase_order,
                  count(l.line_id) AS lines,
                  coalesce(sum(l.quantity::bigint * l.unit_price_pence), 0) AS total_pence,
                  coalesce(json_agg(json_build_object('name', p.name, 'format', p.format, 'quantity', l.quantity, 'product_id', p.product_id, 'line_id', l.line_id,
                                                      'unit_price_pence', l.unit_price_pence)
                                    ORDER BY p.name, p.reference, l.line_id)
                           FILTER (WHERE p.product_id IS NOT NULL), '[]'::json) AS purchase_lines,
                  coalesce(array_agg(DISTINCT p.name ORDER BY p.name)
                           FILTER (WHERE p.name IS NOT NULL), ARRAY[]::text[]) AS product_names,
                  coalesce(array_agg(DISTINCT p.reference ORDER BY p.reference)
                           FILTER (WHERE p.reference IS NOT NULL), ARRAY[]::text[]) AS product_references,
                  coalesce(array_agg(p.product_id ORDER BY p.reference, l.line_id)
                           FILTER (WHERE p.product_id IS NOT NULL), ARRAY[]::uuid[]) AS product_ids
           FROM candidate_orders o
           LEFT JOIN order_lines l ON l.customer_id = o.customer_id AND l.order_id = o.order_id
           LEFT JOIN products p ON p.customer_id = l.customer_id AND p.product_id = l.product_id
           GROUP BY o.order_id, o.customer_id, o.reference, o.ordered_on, o.status, o.purchase_order
           ORDER BY o.ordered_on DESC, o.reference""",
        parameters,
    ).fetchall()


def read_orders(conn):
    """Every order, newest first, with its course names, line count and total."""
    return _read_orders_with_product_names(conn)


def read_recent_orders(conn):
    """The three newest orders with their distinct product names, for the Overview."""
    return _read_orders_with_product_names(conn, limit=3)


def read_order(conn, order_id, *, order_by_course=False):
    """One order and its lines, or None. Another customer's order and a missing one
    both come back as None: row-level security hides the first."""
    if order_id is None:
        return None
    order = conn.execute(
        """SELECT order_id, reference, ordered_on, status, purchase_order FROM orders WHERE order_id = %s""",
        [order_id]).fetchone()
    if order is None:
        return None
    line_order = "p.name, p.reference, l.line_id" if order_by_course else "p.reference, l.line_id"
    order["lines"] = conn.execute(
        f"""SELECT l.line_id, p.product_id, p.reference AS product_reference, p.name AS product_name,
                  l.quantity, l.unit_price_pence,
                  l.quantity::bigint * l.unit_price_pence AS line_pence
           FROM order_lines l JOIN products p ON p.customer_id = l.customer_id AND p.product_id = l.product_id
           WHERE l.order_id = %s
           ORDER BY {line_order}""",
        [order_id]).fetchall()
    order["total_pence"] = sum(line["line_pence"] for line in order["lines"])
    return order


def read_products(conn):
    return conn.execute(
        "SELECT product_id, reference, name, format, price_pence FROM products ORDER BY name, reference").fetchall()


def read_people(conn, kind):
    """The fictional client contacts or learners. Never the sign-in table."""
    return conn.execute(
        """SELECT person_id, reference, COALESCE(directory_display_name, full_name) AS full_name, job_title, (directory_photo IS NOT NULL) AS has_photo FROM people
           WHERE kind = %s ORDER BY COALESCE(directory_display_name, full_name), reference""",
        [kind]).fetchall()


def read_product(conn, product_id):
    """One course and the orders and programmes that actually use it."""
    product = conn.execute(
        "SELECT product_id, reference, name, format, price_pence FROM products WHERE product_id = %s",
        [product_id]).fetchone()
    if product is None:
        return None
    product["orders"] = conn.execute(
        """SELECT o.order_id, o.reference, o.ordered_on, o.status, sum(l.quantity) AS quantity
           FROM order_lines l
           JOIN orders o ON o.customer_id = l.customer_id AND o.order_id = l.order_id
           WHERE l.product_id = %s
           GROUP BY o.order_id
           ORDER BY o.ordered_on DESC, o.reference""",
        [product_id]).fetchall()
    product["programmes"] = read_course_programmes(conn, [product_id])
    return product


def read_course_order_line(conn, product_id, order_id, line_id):
    """Find this course on the specified order, preferring the exact line that opened it."""
    return conn.execute(
        """SELECT o.reference, l.line_id, l.quantity, l.unit_price_pence,
                  l.quantity::bigint * l.unit_price_pence AS line_pence FROM order_lines l
           JOIN orders o ON o.customer_id = l.customer_id AND o.order_id = l.order_id
           WHERE l.product_id = %s AND l.order_id = %s
           ORDER BY (l.line_id = %s) DESC, l.line_id LIMIT 1""",
        [product_id, order_id, line_id]).fetchone()


def read_person(conn, person_id):
    """One contact or learner. The learner's enrolments come from actual programme membership."""
    person = conn.execute(
        "SELECT kind, reference, COALESCE(directory_display_name, full_name) AS full_name, job_title, email FROM people WHERE person_id = %s",
        [person_id]).fetchone()
    if person is None or person["kind"] != "learner":
        return person
    person["enrolments"] = conn.execute(
        """SELECT g.programme_id, g.product_id, g.reference, g.name, g.starts_on, g.ends_on, p.reference AS product_reference,
                  e.status, e.attendance_pct, e.score, e.completed_on,
                  (SELECT round(avg(cohort.attendance_pct))
                   FROM enrolments cohort
                   WHERE cohort.customer_id = g.customer_id AND cohort.programme_id = g.programme_id)
                    AS programme_attendance_pct
           FROM enrolments e
           JOIN programmes g ON g.customer_id = e.customer_id AND g.programme_id = e.programme_id
           LEFT JOIN products p ON p.customer_id = g.customer_id AND p.product_id = g.product_id
           WHERE e.person_id = %s
           ORDER BY g.starts_on DESC, g.reference""",
        [person_id]).fetchall()
    return person


def read_programme(conn, programme_id):
    """One programme, its course and its roster."""
    programme = conn.execute(
        """SELECT g.programme_id, g.reference, g.name, g.starts_on, g.ends_on,
                  p.product_id, p.name AS product_name, p.reference AS product_reference
           FROM programmes g
           JOIN products p ON p.customer_id = g.customer_id AND p.product_id = g.product_id
           WHERE g.programme_id = %s""",
        [programme_id]).fetchone()
    if programme is None:
        return None
    programme["roster"] = conn.execute(
        """SELECT p.person_id, COALESCE(p.directory_display_name, p.full_name) AS full_name, p.job_title, e.status, e.attendance_pct, e.score, e.completed_on
           FROM enrolments e
           JOIN people p ON p.customer_id = e.customer_id AND p.person_id = e.person_id
           WHERE e.programme_id = %s AND p.kind = 'learner'
           ORDER BY COALESCE(p.directory_display_name, p.full_name), p.reference""",
        [programme_id]).fetchall()
    return programme


def read_average_attendance(conn, programme_ids):
    """Average recorded attendance over every enrolment on the given programmes, rounded; None when none is recorded."""
    if not programme_ids:
        return None
    row = conn.execute("SELECT round(avg(attendance_pct))::int AS attendance FROM enrolments WHERE programme_id = ANY(%s)",
                       [list(programme_ids)]).fetchone()
    return row["attendance"]


def read_enrolled_learner_count(conn):
    """How many different learners are enrolled on any programme (one person on two programmes counts once)."""
    return conn.execute("SELECT count(DISTINCT person_id) AS learners FROM enrolments").fetchone()["learners"]


def read_programme_reports(conn, include_latest=False):
    """Attendance, completion and scores per programme, worked out from the enrolments."""
    latest = """, (SELECT json_build_object('name', COALESCE(p.directory_display_name, p.full_name), 'person_id', e2.person_id,
                                           'completed_on', e2.completed_on)
                   FROM enrolments e2
                   JOIN people p ON p.customer_id = e2.customer_id AND p.person_id = e2.person_id
                   WHERE e2.customer_id = g.customer_id AND e2.programme_id = g.programme_id
                     AND e2.status = 'completed' AND e2.completed_on IS NOT NULL
                   ORDER BY e2.completed_on DESC, e2.person_id ASC LIMIT 1) AS latest_completion""" if include_latest else ""
    role_counts = """, (SELECT json_agg(role)
                        FROM (SELECT p.job_title, count(*) AS total,
                                     count(*) FILTER (WHERE entry.status = 'in progress') AS in_progress,
                                     count(*) FILTER (WHERE entry.status = 'completed') AS completed,
                                     count(*) FILTER (WHERE entry.status = 'withdrawn') AS withdrawn
                              FROM enrolments entry
                              JOIN people p ON p.customer_id = entry.customer_id
                                           AND p.person_id = entry.person_id
                              WHERE entry.customer_id = g.customer_id AND entry.programme_id = g.programme_id
                                AND p.kind = 'learner'
                              GROUP BY p.job_title) role) AS role_counts""" if include_latest else ""
    return conn.execute(
        """SELECT g.programme_id, g.product_id, g.reference, g.name, g.starts_on, g.ends_on,
                  (SELECT p.reference FROM products p
                   WHERE p.customer_id = g.customer_id AND p.product_id = g.product_id) AS product_reference,
                  count(e.enrolment_id) AS enrolled,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'completed') AS completed,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'in progress') AS in_progress,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'withdrawn') AS withdrawn,
                  round(avg(e.attendance_pct)) AS attendance_pct,
                  round(avg(e.score)) AS average_score""" + latest + role_counts + """
           FROM programmes g
           LEFT JOIN enrolments e ON e.customer_id = g.customer_id AND e.programme_id = g.programme_id
           GROUP BY g.programme_id
           ORDER BY g.starts_on, g.reference""").fetchall()


# ---------------------------------------------------------------------------
# One function per customer page: everything that page shows, read in the one
# request transaction. Every page also carries the customer record for its header.
# ---------------------------------------------------------------------------

def read_training_months(conn, start, end):
    return conn.execute(
        """SELECT date_trunc('month', completed_on)::date AS month, count(*) AS completions,
                  round(avg(attendance_pct))::int AS attendance
           FROM enrolments
           WHERE status = 'completed' AND completed_on BETWEEN %s AND %s
           GROUP BY 1 ORDER BY 1""",
        [start, end],
    ).fetchall()


def read_overview_page(conn, period=None):
    return {"customer": read_customer(conn), "contact": read_point_of_contact(conn),
            "programmes": read_programme_reports(conn, include_latest=True),
            "training_months": read_training_months(conn, *period) if period else [],
            "recent_orders": read_recent_orders(conn)}


def read_orders_page(conn):
    return {"customer": read_customer(conn), "orders": read_orders(conn),
            "contact": read_point_of_contact(conn)}


def read_order_page(conn, order_id):
    order = read_order(conn, order_id, order_by_course=True)
    programmes = read_course_programmes(conn, [line["product_id"] for line in order["lines"]]) if order else []
    return {"customer": read_customer(conn), "order": order, "programmes": programmes}


def read_course_programmes(conn, product_ids):
    """The programmes run on the given courses with their enrolment counts, latest start first."""
    if not product_ids:
        return []
    return conn.execute(
        """SELECT g.programme_id, g.product_id, g.reference, g.name, g.starts_on, g.ends_on,
                  count(e.enrolment_id) AS enrolled,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'completed') AS completed,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'in progress') AS in_progress,
                  count(e.enrolment_id) FILTER (WHERE e.status = 'withdrawn') AS withdrawn
           FROM programmes g
           LEFT JOIN enrolments e ON e.customer_id = g.customer_id AND e.programme_id = g.programme_id
           WHERE g.product_id = ANY(%s)
           GROUP BY g.programme_id
           ORDER BY g.starts_on DESC, g.reference""",
        [list(product_ids)]).fetchall()


def read_products_page(conn):
    bookings = conn.execute(
        """SELECT l.product_id, sum(l.quantity)::bigint AS units
           FROM order_lines l JOIN orders o USING (customer_id, order_id)
           WHERE o.status <> 'cancelled' GROUP BY l.product_id"""
    ).fetchall()
    programmes = conn.execute("SELECT count(*) AS n FROM programmes").fetchone()["n"]
    return {"customer": read_customer(conn), "products": read_products(conn),
            "bookings": {row["product_id"]: row["units"] for row in bookings}, "programmes": programmes}


def read_people_page(conn):
    return {"customer": read_customer(conn), "contacts": read_people(conn, "contact"),
            "learners": read_people(conn, "learner"), "contact": read_point_of_contact(conn)}


def read_reports_page(conn, period=None):
    return {"customer": read_customer(conn), "programmes": read_programme_reports(conn, include_latest=True),
            "training_months": read_training_months(conn, *period) if period else [],
            "learners": read_enrolled_learner_count(conn)}


def read_product_page(conn, product_id):
    return {"customer": read_customer(conn), "product": read_product(conn, product_id)}


def read_person_page(conn, person_id):
    person = read_person(conn, person_id)
    contact = read_point_of_contact(conn) if person else None
    return {"customer": read_customer(conn), "person": person, "contact": contact}


def read_programme_page(conn, programme_id):
    return {"customer": read_customer(conn), "programme": read_programme(conn, programme_id)}


def read_contact_page(conn, person_id=None):
    return {"customer": read_customer(conn), "contact": read_point_of_contact(conn),
            "person": read_person(conn, person_id) if person_id else None}


def read_who_am_i_page(conn):
    return {"customer": read_customer(conn)}


# ---------------------------------------------------------------------------
# Staff page (portal_ops, inside db.staff_transaction)
# ---------------------------------------------------------------------------

def read_users_for_staff(conn):
    """Every signed-in user with the contractor mark (kind) and the customers they hold, earliest granted first.
    Pending users hold none. display_name is the directory name of the People record linked to the same sign-in
    (tenant and object ID), or None."""
    return conn.execute(
        """SELECT u.user_id, u.tenant_id, u.object_id, u.first_seen, u.last_seen, u.is_staff, u.kind,
                  (SELECT p.directory_display_name FROM people p
                   WHERE p.directory_tenant_id = u.tenant_id AND p.directory_object_id = u.object_id) AS display_name,
                  coalesce(array_agg(c.customer_id ORDER BY m.assigned_at, c.customer_id)
                           FILTER (WHERE c.customer_id IS NOT NULL), '{}') AS customer_ids,
                  coalesce(array_agg(c.name ORDER BY m.assigned_at, c.customer_id)
                           FILTER (WHERE c.customer_id IS NOT NULL), '{}') AS customer_names
           FROM app_users u
           LEFT JOIN membership m ON m.user_id = u.user_id
           LEFT JOIN customers c ON c.customer_id = m.customer_id
           GROUP BY u.user_id
           ORDER BY u.last_seen DESC, u.user_id""").fetchall()


def read_customers_for_staff(conn):
    return conn.execute("SELECT customer_id, reference, name, status FROM customers ORDER BY name").fetchall()


def customer_exists_for_staff(conn, customer_id):
    return conn.execute("SELECT 1 FROM customers WHERE customer_id = %s", [customer_id]).fetchone() is not None


def user_exists_for_staff(conn, user_id):
    return conn.execute("SELECT 1 FROM app_users WHERE user_id = %s", [user_id]).fetchone() is not None

