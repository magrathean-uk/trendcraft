# What it is for: every database conversation the web app has: the connection pool, the customer request transaction, the staff transaction and the audit writer.
# What uses it: app/web/gate.py for each request and app/web/routes/admin.py for the admin page, app/sync.py for the reconcile, and the database tests.
# What would break without it: no page could read data, and nothing would tell the database which customer is asking.

import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import identity, queries

AUDIT_EVENTS = ("refused tenant", "unassigned visit", "detail not found", "staff assign", "simulate change", "sync",
                "switch customer", "contractor mark", "account state")
USER_KINDS = ("member", "contractor")
# The audit outcome of a change to the contractor mark, by whether the person is now a contractor.
CONTRACTOR_OUTCOMES = {True: "marked as contractor", False: "contractor mark cleared"}
LONGEST_TARGET_ID_KEPT = 200

# A connection attempt gives up after 5 seconds, and TCP keepalives let a silently dropped connection fail fast
# instead of hanging. These bind connections only: statement and lock timeouts are set per web transaction
# (bound_web_transaction), so the sync keeps its own, longer rules.
CONNECTION_SETTINGS = {"connect_timeout": 5, "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10,
                       "keepalives_count": 3, "tcp_user_timeout": 15000}
WEB_STATEMENT_TIMEOUT_MS = 15000
WEB_LOCK_TIMEOUT_MS = 5000

_pool = None


@dataclass(frozen=True)
class PortalUser:
    """The signed-in person as the database knows them. No names, no emails."""
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    object_id: uuid.UUID
    is_staff: bool
    customer_id: uuid.UUID | None
    # Every customer the person holds a membership of, earliest granted first. customer_id is one of these, or None.
    customer_ids: tuple = ()
    # Marked a contractor by staff. A label only: it grants and refuses nothing; memberships decide access.
    is_contractor: bool = False
    disabled: bool = False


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
            kwargs={"autocommit": True, "row_factory": dict_row, **CONNECTION_SETTINGS},
            configure=check_portal_app_login,
            reset=reset_connection_on_return,
            open=True,
        )
    return _pool


def bound_web_transaction(conn):
    """Inside an open transaction opened for a web request: give a slow statement and a lock wait a limit, for
    this transaction only. A request that hits a limit fails and the person sees the 503 page."""
    conn.execute("SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)",
                 [str(WEB_STATEMENT_TIMEOUT_MS), str(WEB_LOCK_TIMEOUT_MS)])


def check_portal_app_login(conn):
    row = conn.execute("SELECT current_user = 'portal_app' AND session_user = 'portal_app' AS plain").fetchone()
    if not row["plain"]:
        raise RuntimeError("the connection must log in and act as portal_app")


def reset_connection_on_return(conn):
    """The pool calls this whenever a connection comes back. The app only ever
    switches role or sets a customer for one transaction (SET LOCAL,
    set_config(..., true)), but portal_app could do either for the whole
    session. So drop any role and every setting here, and if the connection
    is still not acting as its own login, raise: the pool then throws it away."""
    conn.execute("RESET ROLE")
    conn.execute("RESET ALL")
    check_portal_app_login(conn)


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
    their own memberships and, if they have any, set the customer for this
    transaction only: the one stored as their choice, checked against the
    memberships read here, or else the earliest granted. Returns a PortalUser."""
    tenant_id = uuid.UUID(str(tenant_id))
    object_id = uuid.UUID(str(object_id))
    conn.execute("SELECT set_config('app.user_key', %s, true)", [user_key_for(tenant_id, object_id)])
    row = conn.execute(
        """INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s)
           ON CONFLICT (tenant_id, object_id) DO UPDATE SET last_seen = now()
           RETURNING user_id, is_staff, chosen_customer_id, kind, disabled_at""",
        [tenant_id, object_id],
    ).fetchone()
    if row["disabled_at"] is not None:
        raise identity.IdentityError("account_disabled")
    memberships = [r["customer_id"] for r in conn.execute(
        "SELECT customer_id FROM membership WHERE user_id = %s ORDER BY assigned_at, customer_id",
        [row["user_id"]])]
    customer_id = choose_customer(row["chosen_customer_id"], memberships)
    if customer_id is not None:
        conn.execute("SELECT set_config('app.customer_id', %s, true)", [str(customer_id)])
    return PortalUser(row["user_id"], tenant_id, object_id, row["is_staff"], customer_id, tuple(memberships),
                      row["kind"] == "contractor")


def choose_customer(chosen, memberships):
    """The stored choice if it is one of the memberships, else the earliest granted, else None."""
    if chosen is not None and chosen in memberships:
        return chosen
    return memberships[0] if memberships else None


@contextmanager
def customer_request(tenant_id, object_id):
    """Run one customer request as one transaction. Takes only the verified
    tenant and object IDs from the sign-in header; the customer comes from the
    membership table, never from anything the browser sent. Yields
    (connection, PortalUser). Commits on success, rolls back on any error."""
    with get_pool().connection() as conn:
        with conn.transaction():
            bound_web_transaction(conn)
            user = identify_user_in_transaction(conn, tenant_id, object_id)
            yield conn, user


def store_chosen_customer(conn, user, customer_id):
    """Inside the caller's request transaction: make customer_id the customer they work in from the next
    request on. True when stored; False when it is not one of their memberships. The membership check here
    gives a clean refusal; the foreign key on app_users is what guarantees it, whatever the code does."""
    held = conn.execute("SELECT 1 FROM membership WHERE user_id = %s AND customer_id = %s",
                        [user.user_id, customer_id]).fetchone()
    if held is None:
        return False
    conn.execute("UPDATE app_users SET chosen_customer_id = %s WHERE user_id = %s", [customer_id, user.user_id])
    return True


def read_organisation_names(tenant_id, object_id, customer_ids):
    """The names of the caller's customers, for the organisation switcher, as [(customer_id, name)].
    Each name is read in its own short transaction with that one customer set, so no transaction ever sees two
    customers' rows. The membership check and the name are one statement, so they share one snapshot: a name is
    never read after staff removed that membership."""
    names = []
    with get_pool().connection() as conn:
        for customer_id in customer_ids:
            with conn.transaction():
                bound_web_transaction(conn)
                conn.execute("SELECT set_config('app.user_key', %s, true)", [user_key_for(tenant_id, object_id)])
                conn.execute("SELECT set_config('app.customer_id', %s, true)", [str(customer_id)])
                row = conn.execute(
                    """SELECT c.customer_id, c.name FROM customers c
                       WHERE c.customer_id = %s
                         AND EXISTS (SELECT 1 FROM membership m WHERE m.customer_id = c.customer_id)""",
                    [customer_id]).fetchone()
            if row is not None and row["customer_id"] == customer_id:
                names.append((row["customer_id"], row["name"]))
    return names


# ---------------------------------------------------------------------------
# Staff and system transactions
# ---------------------------------------------------------------------------

def switch_to_ops_role(conn):
    """Inside an open transaction: act as portal_ops until the transaction ends."""
    conn.execute("SET LOCAL ROLE portal_ops")


@contextmanager
def staff_transaction(user, web_request=False):
    """Run staff work as portal_ops in one transaction. Refuses anyone whose
    staff flag is not set; the flag is read by customer_request. Staff pages ask for the web limits
    (web_request=True); the sync actions do not, so they keep the sync's own rules."""
    if not (user and user.is_staff):
        raise PermissionError("staff only")
    with ops_transaction(web_request=web_request) as conn:
        yield conn


@contextmanager
def ops_transaction(web_request=False):
    """Run system work (the sync timer, sync now) as portal_ops in one transaction. A web request (staff work)
    asks for the web limits; the sync does not, so a long reconcile is not cut short."""
    with get_pool().connection() as conn:
        with conn.transaction():
            if web_request:
                bound_web_transaction(conn)
            switch_to_ops_role(conn)
            yield conn


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

def write_audit(event, outcome, route, tenant_id=None, object_id=None, customer_id=None, target_id=None):
    """Write one audit row in its own short transaction on its own connection.
    Call it for refusals, after the request transaction has finished, so a rolled-back
    request or a 404 never takes the audit row with it."""
    with get_pool().connection() as conn:
        insert_audit(conn, event, outcome, route, tenant_id, object_id, customer_id, target_id)


def insert_audit(conn, event, outcome, route, tenant_id=None, object_id=None, customer_id=None, target_id=None):
    """Add one audit row on the caller's connection. Inside a staff transaction this is how a change and its audit
    row commit together, or neither does."""
    if event not in AUDIT_EVENTS:
        raise ValueError(f"unknown audit event: {event}")
    if target_id is not None:
        target_id = str(target_id)
        target_id = None if queries.has_control_characters(target_id) else target_id[:LONGEST_TARGET_ID_KEPT]
    conn.execute(
        """INSERT INTO audit (event, outcome, route, tenant_id, object_id, customer_id, target_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        [event, outcome, route, tenant_id, object_id, customer_id, target_id],
    )


def find_order_owner(conn, target_id):
    """As portal_ops: find the owner of a UUID accepted by the order route."""
    order_id = queries.uuid_text_or_none(target_id)
    if order_id is None:
        return None
    row = conn.execute("SELECT customer_id FROM orders WHERE order_id = %s", [order_id]).fetchone()
    return row["customer_id"] if row else None


def classify_not_found(conn, audit_row):
    """Look up the target using the same ID rules as the recorded route."""
    if audit_row["route"] != "/orders/{order_id}":
        return "unknown ID"
    owner = find_order_owner(conn, audit_row["target_id"])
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


# ---------------------------------------------------------------------------
# Staff actions on memberships
# ---------------------------------------------------------------------------

def lock_user(conn, user_id):
    """As portal_ops, inside the staff transaction: lock the person's own user row until it ends. Their page
    requests lock the same row first thing (identify_user_in_transaction's upsert), so a change to their
    memberships waits for a request already running and a request that starts meanwhile waits for the change.
    Taken before reading their current memberships, so two staff saves for one person run one after the other.
    True when the user exists."""
    return conn.execute("SELECT 1 FROM app_users WHERE user_id = %s FOR UPDATE", [user_id]).fetchone() is not None


def assign_user_to_customer(conn, user_id, customer_id):
    """As portal_ops: give a user access to one more customer. Their other memberships stay.
    True when the membership is new, False when they already held it."""
    lock_user(conn, user_id)
    row = conn.execute(
        """INSERT INTO membership (user_id, customer_id) VALUES (%s, %s)
           ON CONFLICT (user_id, customer_id) DO NOTHING RETURNING customer_id""",
        [user_id, customer_id],
    ).fetchone()
    return row is not None


def remove_membership(conn, user_id, customer_id=None):
    """As portal_ops: take away access to one customer, or to every customer when customer_id is None.
    Returns the customers that lost the membership, earliest granted first. A stored choice pointing at a
    removed customer is cleared by the database (the foreign key's ON DELETE SET NULL)."""
    lock_user(conn, user_id)
    if customer_id is None:
        removed = conn.execute("DELETE FROM membership WHERE user_id = %s RETURNING customer_id, assigned_at",
                               [user_id]).fetchall()
    else:
        removed = conn.execute("""DELETE FROM membership WHERE user_id = %s AND customer_id = %s
                                  RETURNING customer_id, assigned_at""", [user_id, customer_id]).fetchall()
    return [r["customer_id"] for r in sorted(removed, key=lambda r: (r["assigned_at"], str(r["customer_id"])))]


def set_user_access(conn, user_id, customer_ids):
    """As portal_ops: make the user's memberships exactly customer_ids. Returns (granted, removed). The user is
    locked before their current memberships are read and stays locked until the transaction ends."""
    lock_user(conn, user_id)
    held = [r["customer_id"] for r in conn.execute(
        "SELECT customer_id FROM membership WHERE user_id = %s ORDER BY assigned_at, customer_id", [user_id])]
    wanted = list(dict.fromkeys(uuid.UUID(str(c)) for c in customer_ids))
    granted = [c for c in wanted if c not in held and assign_user_to_customer(conn, user_id, c)]
    removed = []
    for customer_id in held:
        if customer_id not in wanted:
            removed += remove_membership(conn, user_id, customer_id)
    return granted, removed


def set_user_disabled(conn, user_id, disabled: bool) -> bool:
    """As portal_ops: serialize the status change with visits and other staff changes."""
    lock_user(conn, user_id)
    row = conn.execute("""UPDATE app_users SET disabled_at = CASE WHEN %s THEN now() ELSE NULL END
                          WHERE user_id = %s AND (disabled_at IS NOT NULL) <> %s RETURNING user_id""",
                       [disabled, user_id, disabled]).fetchone()
    return row is not None


def set_user_kind(conn, user_id, kind):
    """As portal_ops: mark the user a contractor or a member. True when the mark changed, False when it already
    read so. The database refuses any value but the two; this only labels the person and grants nothing."""
    if kind not in USER_KINDS:
        raise ValueError(f"unknown user kind: {kind}")
    lock_user(conn, user_id)
    row = conn.execute("UPDATE app_users SET kind = %s WHERE user_id = %s AND kind <> %s RETURNING user_id",
                       [kind, user_id, kind]).fetchone()
    return row is not None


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


# ---------------------------------------------------------------------------
# A request that writes nothing: the not-found page's shell
# ---------------------------------------------------------------------------

@contextmanager
def existing_user_request(tenant_id, object_id):
    """Like customer_request, but read only: no first-visit row and no last_seen. Yields (connection, PortalUser),
    or (connection, None) for someone who has never signed in. For the not-found page's shell, which must not record
    a visit that the page itself did not make."""
    tenant_id = uuid.UUID(str(tenant_id))
    object_id = uuid.UUID(str(object_id))
    with get_pool().connection() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SELECT set_config('app.user_key', %s, true)", [user_key_for(tenant_id, object_id)])
            row = conn.execute("""SELECT user_id, is_staff, chosen_customer_id, kind, disabled_at FROM app_users
                                  WHERE tenant_id = %s AND object_id = %s""", [tenant_id, object_id]).fetchone()
            user = None
            if row is not None:
                memberships = [r["customer_id"] for r in conn.execute(
                    "SELECT customer_id FROM membership WHERE user_id = %s ORDER BY assigned_at, customer_id",
                    [row["user_id"]])]
                customer_id = choose_customer(row["chosen_customer_id"], memberships)
                if customer_id is not None:
                    conn.execute("SELECT set_config('app.customer_id', %s, true)", [str(customer_id)])
                user = PortalUser(row["user_id"], tenant_id, object_id, row["is_staff"], customer_id,
                                  tuple(memberships), row["kind"] == "contractor", row["disabled_at"] is not None)
            yield conn, user
