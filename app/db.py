# What it is for: every database conversation the web app has: the connection pool, the customer request transaction, the staff transaction and the audit writer.
# What uses it: app/main.py for each request and the admin page, app/sync.py for the reconcile, and the database tests.
# What would break without it: no page could read data, and nothing would tell the database which customer is asking.

import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

AUDIT_EVENTS = ("refused tenant", "unassigned visit", "detail not found", "staff assign", "simulate change", "sync")
LONGEST_TARGET_ID_KEPT = 200

_pool = None


@dataclass(frozen=True)
class PortalUser:
    """The signed-in person as the database knows them. No names, no emails."""
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    object_id: uuid.UUID
    is_staff: bool
    customer_id: uuid.UUID | None


# ---------------------------------------------------------------------------
# The pool
# ---------------------------------------------------------------------------

def open_pool(database_url=None, max_size=5):
    """Open the shared pool of portal_app connections. Each connection runs in
    autocommit mode, so every transaction below is an explicit BEGIN ... COMMIT."""
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            database_url or os.environ["DATABASE_URL"],
            min_size=1,
            max_size=max_size,
            timeout=3,
            kwargs={"autocommit": True, "row_factory": dict_row},
            reset=reset_connection_on_return,
            open=True,
        )
    return _pool


def reset_connection_on_return(conn):
    """The pool calls this whenever a connection comes back. The app only ever
    switches role or sets a customer for one transaction (SET LOCAL,
    set_config(..., true)), but portal_app could do either for the whole
    session. So drop any role and every setting here, and if the connection
    is still not acting as its own login, raise: the pool then throws it away."""
    conn.execute("RESET ROLE")
    conn.execute("RESET ALL")
    row = conn.execute("SELECT current_user = session_user AS plain").fetchone()
    if not row["plain"]:
        raise RuntimeError("connection still acting as another role after reset")


def close_pool():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_pool():
    return _pool if _pool is not None else open_pool()


# ---------------------------------------------------------------------------
# Customer request transaction
# ---------------------------------------------------------------------------

def user_key_for(tenant_id, object_id):
    """The text the database policies compare against: "tenant:object"."""
    return f"{uuid.UUID(str(tenant_id))}:{uuid.UUID(str(object_id))}"


def identify_user_in_transaction(conn, tenant_id, object_id):
    """Inside an open transaction: say who is asking, record the visit, read
    their own membership and, if they have one, set the customer for this
    transaction only. Returns a PortalUser."""
    tenant_id = uuid.UUID(str(tenant_id))
    object_id = uuid.UUID(str(object_id))
    conn.execute("SELECT set_config('app.user_key', %s, true)", [user_key_for(tenant_id, object_id)])
    row = conn.execute(
        """INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s)
           ON CONFLICT (tenant_id, object_id) DO UPDATE SET last_seen = now()
           RETURNING user_id, is_staff""",
        [tenant_id, object_id],
    ).fetchone()
    membership = conn.execute("SELECT customer_id FROM membership WHERE user_id = %s", [row["user_id"]]).fetchone()
    customer_id = membership["customer_id"] if membership else None
    if customer_id is not None:
        conn.execute("SELECT set_config('app.customer_id', %s, true)", [str(customer_id)])
    return PortalUser(row["user_id"], tenant_id, object_id, row["is_staff"], customer_id)


@contextmanager
def customer_request(tenant_id, object_id):
    """Run one customer request as one transaction. Takes only the verified
    tenant and object IDs from the sign-in header; the customer comes from the
    membership table, never from anything the browser sent. Yields
    (connection, PortalUser). Commits on success, rolls back on any error."""
    with get_pool().connection() as conn:
        with conn.transaction():
            user = identify_user_in_transaction(conn, tenant_id, object_id)
            yield conn, user


# ---------------------------------------------------------------------------
# Staff and system transactions
# ---------------------------------------------------------------------------

def switch_to_ops_role(conn):
    """Inside an open transaction: act as portal_ops until the transaction ends."""
    conn.execute("SET LOCAL ROLE portal_ops")


@contextmanager
def staff_transaction(user):
    """Run staff work as portal_ops in one transaction. Refuses anyone whose
    staff flag is not set; the flag is read by customer_request."""
    if not (user and user.is_staff):
        raise PermissionError("staff only")
    with ops_transaction() as conn:
        yield conn


@contextmanager
def ops_transaction():
    """Run system work (the sync timer, sync now) as portal_ops in one transaction."""
    with get_pool().connection() as conn:
        with conn.transaction():
            switch_to_ops_role(conn)
            yield conn


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

def write_audit(event, outcome, route, tenant_id=None, object_id=None, customer_id=None, target_id=None):
    """Write one audit row in its own short transaction on its own connection.
    Call it after the request transaction has finished, so a rolled-back
    request or a 404 never takes the audit row with it."""
    if event not in AUDIT_EVENTS:
        raise ValueError(f"unknown audit event: {event}")
    if target_id is not None:
        target_id = str(target_id)[:LONGEST_TARGET_ID_KEPT]
    with get_pool().connection() as conn:
        conn.execute(
            """INSERT INTO audit (event, outcome, route, tenant_id, object_id, customer_id, target_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            [event, outcome, route, tenant_id, object_id, customer_id, target_id],
        )


def find_record_owner(conn, target_id):
    """As portal_ops: which customer owns the record with this ID or reference?
    None when no record matches."""
    text = (target_id or "").strip()
    as_uuid = parse_uuid_or_none(text)
    row = conn.execute(
        """SELECT customer_id FROM (
               SELECT customer_id, order_id AS id, reference FROM orders
               UNION ALL SELECT customer_id, product_id, reference FROM products
               UNION ALL SELECT customer_id, person_id, reference FROM people
               UNION ALL SELECT customer_id, programme_id, reference FROM programmes
               UNION ALL SELECT customer_id, enrolment_id, NULL FROM enrolments
               UNION ALL SELECT customer_id, line_id, NULL FROM order_lines
               UNION ALL SELECT customer_id, manager_id, NULL FROM account_managers
               UNION ALL SELECT customer_id, customer_id, reference FROM customers
           ) AS records
           WHERE id = %s OR reference = %s
           LIMIT 1""",
        [as_uuid, text],
    ).fetchone()
    return row["customer_id"] if row else None


def classify_not_found(conn, audit_row):
    """As portal_ops: label a "detail not found" row for the staff audit page."""
    owner = find_record_owner(conn, audit_row["target_id"])
    if owner is None:
        return "unknown ID"
    if owner == audit_row["customer_id"]:
        return "own record"
    return "another customer's record"


def read_audit_for_staff(conn, limit=200):
    """As portal_ops: the newest audit rows, each "detail not found" row
    classified at display time. Other events get classification None."""
    rows = conn.execute("SELECT * FROM audit ORDER BY at DESC LIMIT %s", [limit]).fetchall()
    for row in rows:
        row["classification"] = classify_not_found(conn, row) if row["event"] == "detail not found" else None
    return rows


def parse_uuid_or_none(text):
    try:
        return uuid.UUID(str(text))
    except (ValueError, TypeError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Staff actions on memberships
# ---------------------------------------------------------------------------

def assign_user_to_customer(conn, user_id, customer_id):
    """As portal_ops: give a user access to one customer (replacing any other)."""
    conn.execute(
        """INSERT INTO membership (user_id, customer_id) VALUES (%s, %s)
           ON CONFLICT (user_id) DO UPDATE SET customer_id = excluded.customer_id, assigned_at = now()""",
        [user_id, customer_id],
    )


def remove_membership(conn, user_id):
    """As portal_ops: take a user's access away; they return to "not yet assigned"."""
    conn.execute("DELETE FROM membership WHERE user_id = %s", [user_id])


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def read_sync_age_seconds():
    """Seconds since the last reconcile, or None if the database did not answer
    within 3 seconds or nothing has been synced yet."""
    try:
        with get_pool().connection(timeout=3) as conn:
            with conn.transaction():
                conn.execute("SET LOCAL statement_timeout = '3s'")
                row = conn.execute(
                    "SELECT extract(epoch FROM now() - synced_at)::int AS age FROM sync_status"
                ).fetchone()
        return row["age"] if row else None
    except (psycopg.Error, OSError):
        return None
