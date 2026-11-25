# What it is for: proves audit rows survive a rolled-back request, that portal_app can write but never read them, and that staff see each "not found" classified.
# What uses it: pytest, through check.sh and the pipeline.
# What would break without it: a 404 could silently erase its own audit row, or a customer could read other customers' audit trail.

import uuid

import psycopg
import pytest

from app import db
from tests.conftest import as_ops


class RecordNotFound(Exception):
    """Stands in for the app's 404."""


def audit_rows_for(owner_conn, object_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT * FROM audit WHERE object_id = %s ORDER BY at", [object_id]).fetchall()


def user_exists(owner_conn, object_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT 1 FROM app_users WHERE object_id = %s", [object_id]).fetchone() is not None


def test_audit_row_survives_a_rolled_back_request_transaction(owner_conn, customers):
    tenant_id, object_id = uuid.uuid4(), uuid.uuid4()
    route, target = "/orders/{order_id}", str(uuid.uuid4())
    try:
        with db.customer_request(tenant_id, object_id) as (conn, user):
            found = conn.execute("SELECT 1 FROM orders WHERE order_id = %s", [target]).fetchone()
            if found is None:
                raise RecordNotFound
    except RecordNotFound:
        pass
    finally:
        db.write_audit("detail not found", "404", route, tenant_id, object_id, None, target)
    # The request really was rolled back: the user it created is gone...
    assert not user_exists(owner_conn, object_id)
    # ...but the audit row, written afterwards in its own transaction, is there.
    rows = audit_rows_for(owner_conn, object_id)
    assert [(r["event"], r["outcome"], r["route"], r["target_id"]) for r in rows] == [("detail not found", "404", route, target)]


def test_an_audit_row_written_inside_the_request_would_be_lost(owner_conn):
    """The control case: this is why the audit writer uses its own transaction."""
    tenant_id, object_id = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(RecordNotFound):
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            conn.execute("INSERT INTO audit (event, outcome, route, tenant_id, object_id) VALUES "
                         "('detail not found', '404', '/orders/x', %s, %s)", [tenant_id, object_id])
            raise RecordNotFound
    assert audit_rows_for(owner_conn, object_id) == []


def test_portal_app_can_write_audit_but_cannot_read_it(app_conn, admin_conn):
    object_id = uuid.uuid4()
    db.write_audit("unassigned visit", "200", "/", uuid.uuid4(), object_id)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("SELECT * FROM audit").fetchall()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("SELECT count(*) FROM audit WHERE object_id = %s", [object_id])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("INSERT INTO audit (event, outcome, route) VALUES ('sync', 'x', '/') RETURNING *")
    with admin_conn.transaction(force_rollback=True):
        assert admin_conn.execute("SELECT count(*) AS n FROM audit").fetchone()["n"] > 0
        admin_conn.execute("GRANT SELECT ON audit TO portal_app")
        admin_conn.execute("SET LOCAL ROLE portal_app")
        assert admin_conn.execute("SELECT count(*) AS n FROM audit").fetchone()["n"] == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("SELECT count(*) FROM audit")


def test_audit_keeps_no_names_emails_or_addresses(owner_conn):
    columns = {r["column_name"] for r in owner_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'audit'")}
    assert columns == {"audit_id", "at", "event", "outcome", "tenant_id", "object_id", "customer_id", "route", "target_id"}


def test_staff_audit_page_classifies_not_found_rows(member_of, customers, owner_conn):
    tenant_id, object_id, _ = member_of(customers["A"])
    with as_ops(owner_conn):
        b_order = owner_conn.execute("SELECT order_id FROM orders WHERE customer_id = %s LIMIT 1", [customers["B"]]).fetchone()
        a_order = owner_conn.execute("SELECT order_id, reference FROM orders WHERE customer_id = %s LIMIT 1", [customers["A"]]).fetchone()
    asked = {"another customer's record": str(b_order["order_id"]), "unknown ID": str(uuid.uuid4()),
             "own record": str(a_order["order_id"])}
    for target in list(asked.values()) + ["not-an-id", a_order["reference"]]:
        db.write_audit("detail not found", "404", "/orders/{order_id}", tenant_id, object_id, customers["A"], target)
    with as_ops(owner_conn):
        rows = [r for r in db.read_audit_for_staff(owner_conn, limit=1000) if r["object_id"] == object_id]
    labels = {r["target_id"]: r["classification"] for r in rows}
    assert labels == {**{v: k for k, v in asked.items()}, "not-an-id": "unknown ID", a_order["reference"]: "unknown ID"}


def test_staff_transaction_refuses_a_non_staff_user(member_of, customers):
    tenant_id, object_id, _ = member_of(customers["A"])
    with db.customer_request(tenant_id, object_id) as (_conn, user):
        pass
    with pytest.raises(PermissionError):
        with db.staff_transaction(user):
            pass


def test_unknown_audit_event_is_refused():
    with pytest.raises(ValueError):
        db.write_audit("made up", "x", "/")
