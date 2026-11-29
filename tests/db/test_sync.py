# What it is for: proves the reconcile applies exactly the snapshot 2 changes, moves the stamp, runs one at a time, and that reset restores snapshot 1 in under 30 seconds without touching users, memberships or audit.
# What uses it: pytest, through check.sh.
# What would break without it: "sync now", the timer and the demo reset could drift from what the admin page and the demo rely on.

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql

from app import cli, db, sync
from tests.conftest import as_ops, connect


@pytest.fixture
def staff_user(monkeypatch, urls):
    """A staff user made the only supported way: grant-staff reading the environment."""
    tenant_id, object_id = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv("PORTAL_STAFF_TENANT_ID", str(tenant_id))
    monkeypatch.setenv("PORTAL_STAFF_OBJECT_ID", str(object_id))
    cli.main(["app.cli", "grant-staff"])
    with db.customer_request(tenant_id, object_id) as (_conn, user):
        pass
    assert user.is_staff
    return user


@pytest.fixture
def back_to_snapshot_1(urls):
    yield
    cli.reset(urls["owner"])


def read_state(owner_conn):
    with as_ops(owner_conn):
        return {
            "orders": {r["reference"]: r["status"] for r in owner_conn.execute("SELECT reference, status FROM orders")},
            "enrolments": {r["enrolment_id"]: (r["status"], r["score"]) for r in owner_conn.execute("SELECT * FROM enrolments")},
            "ids": customer_record_ids(owner_conn),
            "sync": dict(owner_conn.execute("SELECT * FROM sync_status").fetchone()),
            "users": {row["user_id"] for row in owner_conn.execute("SELECT user_id FROM app_users")},
            "memberships": {(row["user_id"], row["customer_id"])
                            for row in owner_conn.execute("SELECT user_id, customer_id FROM membership")},
            "audit": {row["audit_id"] for row in owner_conn.execute("SELECT audit_id FROM audit")},
        }


def customer_record_ids(conn):
    return {table: {row[key] for row in conn.execute(sql.SQL("SELECT {} FROM {}").format(
                         sql.Identifier(key), sql.Identifier(table)))}
            for table, key in sync.PRIMARY_KEYS.items()}


def test_simulate_then_sync_applies_exactly_the_three_upstream_changes(staff_user, owner_conn, back_to_snapshot_1):
    before = read_state(owner_conn)
    sync.simulate_upstream_change(staff_user)
    assert read_state(owner_conn)["orders"] == before["orders"], "simulate must not change customer data by itself"
    result = sync.sync_now(staff_user)
    after = read_state(owner_conn)

    assert result["status"] == "done" and result["snapshot"] == 2
    new_orders = set(after["orders"]) - set(before["orders"])
    changed_orders = {r for r in before["orders"] if after["orders"][r] != before["orders"][r]}
    changed_enrolments = {e for e in before["enrolments"] if after["enrolments"][e] != before["enrolments"][e]}
    assert len(new_orders) == 1
    assert len(changed_orders) == 1 and after["orders"][changed_orders.pop()] == "delivered"
    assert len(changed_enrolments) == 1
    assert after["sync"]["synced_at"] > before["sync"]["synced_at"]
    assert after["sync"]["applied_snapshot"] == 2
    totals = {t: c["inserted"] + c["updated"] + c["deleted"] for t, c in after["sync"]["counts"].items()}
    assert totals == {"customers": 0, "account_managers": 0, "people": 0, "products": 0,
                      "orders": 2, "order_lines": 1, "programmes": 0, "enrolments": 1}
    changed = [entry for entry in after["sync"]["diff"] if entry["kind"] == "changed" and entry["table"] == "orders"]
    assert changed and {"field": "status", "old": "confirmed", "new": "delivered"} in changed[0]["fields"]
    assert len(after["sync"]["diff"]) == sum(totals.values()), "one entry per changed record, as the audit line counts"
    enrolment = next(entry for entry in after["sync"]["diff"] if entry["table"] == "enrolments")
    assert enrolment["record"].startswith("Enrolment of ") and len(enrolment["fields"]) > 1


def test_sync_reconciles_a_snapshot_with_no_enrolments(
        staff_user, owner_conn, back_to_snapshot_1, monkeypatch):
    before = read_state(owner_conn)
    assert before["enrolments"]
    crm, learning = sync.load_snapshot(2)
    sync.simulate_upstream_change(staff_user)
    with monkeypatch.context() as fixture:
        fixture.setattr(sync, "load_snapshot", lambda _number: (crm, {**learning, "enrolments": []}))
        result = sync.sync_now(staff_user)
    after = read_state(owner_conn)

    assert result["status"] == "done"
    assert after["enrolments"] == {}
    assert after["sync"]["applied_snapshot"] == 2
    assert after["sync"]["counts"]["enrolments"] == {
        "inserted": 0, "updated": 0, "deleted": len(before["enrolments"]), "total": 0,
    }
    assert any(
        entry["kind"] == "removed" and entry["record"].startswith("Enrolment of ")
        for entry in after["sync"]["diff"]
    )


def test_reset_restores_snapshot_1_quickly_and_keeps_users_memberships_and_audit(
        staff_user, member_of, customers, owner_conn, urls, back_to_snapshot_1):
    member_of(customers["B"])
    db.write_audit("sync", "previous run", "timer")
    original = read_state(owner_conn)
    sync.simulate_upstream_change(staff_user)
    sync.sync_now(staff_user)
    seconds = cli.reset(urls["owner"])
    restored = read_state(owner_conn)
    assert seconds < 30
    assert restored["orders"] == original["orders"]
    assert restored["enrolments"] == original["enrolments"]
    assert restored["ids"] == original["ids"], "seed IDs must be identical after every reset"
    assert restored["sync"]["upstream_snapshot"] == 1 and restored["sync"]["applied_snapshot"] == 1
    assert restored["users"] == original["users"]
    assert restored["memberships"] == original["memberships"]
    assert original["audit"] <= restored["audit"]
    assert len(restored["audit"] - original["audit"]) == 2  # the simulate and sync rows


def test_a_second_reconcile_returns_already_running(urls, owner_conn):
    with connect(urls["owner"]) as holder:
        with as_ops(holder):
            holder.execute("SELECT pg_advisory_xact_lock(%s)", [sync.SYNC_LOCK_ID])
            result = sync.run_scheduled_sync()
    assert result["status"] == "already running"
    with as_ops(owner_conn):
        last = owner_conn.execute("SELECT outcome FROM audit WHERE event = 'sync' ORDER BY at DESC LIMIT 1").fetchone()
    assert last["outcome"] == "already running"


def test_reset_waits_for_sync_without_locking_the_snapshot_first(urls, owner_conn, monkeypatch):
    waiting = threading.Event()
    take_lock = sync.take_sync_lock

    def record_lock_attempt(conn, wait):
        waiting.set()
        return take_lock(conn, wait)

    monkeypatch.setattr(sync, "take_sync_lock", record_lock_attempt)
    with ThreadPoolExecutor(max_workers=1) as executor, connect(urls["owner"]) as holder:
        with as_ops(holder):
            holder.execute("SELECT pg_advisory_xact_lock(%s)", [sync.SYNC_LOCK_ID])
            reset = executor.submit(cli.reset, urls["owner"])
            assert waiting.wait(3), "reset did not reach the reconcile lock"
            assert not reset.done(), "reset did not wait for the reconcile lock"
            holder.execute("SET LOCAL lock_timeout = '500ms'")
            holder.execute("UPDATE sync_status SET applied_snapshot = upstream_snapshot")
        assert reset.result(timeout=5) < 30
    state = read_state(owner_conn)["sync"]
    assert (state["upstream_snapshot"], state["applied_snapshot"]) == (1, 1)


def test_a_busy_sync_does_not_read_the_snapshot_before_taking_the_lock(urls, monkeypatch):
    read = sync.read_upstream_snapshot
    snapshots = []

    def record_read(conn):
        snapshot = read(conn)
        snapshots.append(snapshot)
        return snapshot

    monkeypatch.setattr(sync, "read_upstream_snapshot", record_read)
    with connect(urls["owner"]) as holder, as_ops(holder):
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [sync.SYNC_LOCK_ID])
        assert sync.run_scheduled_sync()["status"] == "already running"
        assert snapshots == []
    assert sync.run_scheduled_sync()["status"] == "done"
    assert snapshots == [1]


def test_scheduled_sync_moves_the_stamp(owner_conn):
    before = read_state(owner_conn)["sync"]["synced_at"]
    assert sync.run_scheduled_sync()["status"] == "done"
    assert read_state(owner_conn)["sync"]["synced_at"] > before


def timer_rows(owner_conn):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT outcome FROM audit WHERE route = 'timer' ORDER BY at").fetchall()


def test_the_timer_audits_a_run_only_when_it_changed_something(staff_user, owner_conn, back_to_snapshot_1):
    sync.run_scheduled_sync()  # whatever the earlier tests left, the data now matches the snapshot
    before = timer_rows(owner_conn)
    assert sync.run_scheduled_sync()["status"] == "done"
    assert timer_rows(owner_conn) == before, "a quiet run adds no audit row"
    sync.simulate_upstream_change(staff_user)
    sync.run_scheduled_sync()
    added = timer_rows(owner_conn)[len(before):]
    assert len(added) == 1 and added[0]["outcome"].startswith("applied snapshot 2, ")


def test_sync_age_is_reported_for_health():
    age = db.read_sync_age_seconds()
    assert age is not None and 0 <= age < 7200


def test_sync_age_is_none_when_the_database_is_unreachable(urls):
    db.close_pool()
    db.open_pool(psycopg.conninfo.make_conninfo(urls["app"], dbname="portal_missing_" + uuid.uuid4().hex[:6]))
    try:
        assert db.read_sync_age_seconds() is None
    finally:
        db.close_pool()


def test_grant_staff_takes_ids_only_from_the_environment(monkeypatch):
    monkeypatch.delenv("PORTAL_STAFF_TENANT_ID", raising=False)
    monkeypatch.delenv("PORTAL_STAFF_OBJECT_ID", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["app.cli", "grant-staff", str(uuid.uuid4()), str(uuid.uuid4())])


def test_staff_read_the_sync_report_but_portal_app_cannot(owner_conn, app_conn):
    with as_ops(owner_conn):
        report = sync.read_sync_report_for_staff(owner_conn)
    assert report["synced_at"] is not None and set(report["counts"]) == set(sync.TABLE_ORDER) and report["diff"]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sync.read_sync_report_for_staff(app_conn)
