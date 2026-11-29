# What it is for: proves the reconcile applies exactly the snapshot 2 changes, moves the stamp, runs one at a time, and that reset restores snapshot 1 in under 30 seconds without touching users, memberships or audit.
# What uses it: pytest, through check.sh.
# What would break without it: "sync now", the timer and the demo reset could drift from what the admin page and the demo rely on.

import json
import threading
import traceback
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


# ---------------------------------------------------------------------------
# PORTAL_DEMO_EMAIL_DOMAIN: demo addresses re-homed to a configurable tenant domain
# ---------------------------------------------------------------------------

FIXTURE_DOMAIN = "demo.example.net"  # neutral fixture domain; the real one is private runtime configuration
LEGACY_SUFFIX = ".example.invalid"  # what the demo files held before re-homing


def email_columns(owner_conn):
    """Every demo address with the identity and customer it belongs to, for both tables."""
    with as_ops(owner_conn):
        return {
            table: {row[key]: (row["customer_id"], row["email"])
                    for row in owner_conn.execute(f"SELECT {key}, customer_id, email FROM {table}")}
            for table, key in (("account_managers", "manager_id"), ("people", "person_id"))
        }


def assert_rehomed(before, after):
    """Same records, same customers, same local parts, only the domain moved; empty values stay empty."""
    for table in before:
        assert set(after[table]) >= set(before[table]), f"{table}: a record went missing"
        for key, (customer_id, old) in before[table].items():
            new_customer, new = after[table][key]
            assert new_customer == customer_id
            assert new == (old.rpartition("@")[0] + "@" + FIXTURE_DOMAIN if old else old)


@pytest.mark.parametrize("history", ["", "1"], ids=["plain", "year-of-history"])
@pytest.mark.parametrize("snapshot", [1, 2])
def test_sync_rehomes_seeded_demo_addresses_in_place(
        snapshot, history, staff_user, member_of, customers, owner_conn, back_to_snapshot_1, monkeypatch):
    member_of(customers["B"])
    db.write_audit("sync", "previous run", "timer")
    before, emails_before = read_state(owner_conn), email_columns(owner_conn)
    assert all(old.endswith(LEGACY_SUFFIX) for rows in emails_before.values() for _customer, old in rows.values() if old)
    with as_ops(owner_conn):
        old_audit = owner_conn.execute("SELECT * FROM audit ORDER BY audit_id").fetchall()
    if snapshot == 2:
        sync.simulate_upstream_change(staff_user)

    with monkeypatch.context() as fixture:
        fixture.setenv(sync.DEMO_EMAIL_DOMAIN_SETTING, FIXTURE_DOMAIN)
        fixture.setenv("PORTAL_DEMO_HISTORY", history)
        result = sync.sync_now(staff_user)
        after, emails_after = read_state(owner_conn), email_columns(owner_conn)
        again = sync.sync_now(staff_user)

    assert result["status"] == "done" and result["snapshot"] == snapshot
    assert_rehomed(emails_before, emails_after)
    assert all(old.endswith("@" + FIXTURE_DOMAIN) for rows in emails_after.values() for _c, old in rows.values() if old)
    for table in ("account_managers", "people"):  # retained records were updated, not replaced
        retained = [key for key in emails_before[table] if key in emails_after[table]]
        assert len(retained) == len(emails_before[table])
        assert result["counts"][table]["updated"] >= sum(1 for key in retained if emails_before[table][key][1])
        assert result["counts"][table]["deleted"] == 0
    for table in ("customers", "account_managers", "people"):
        assert after["ids"][table] >= before["ids"][table]
    assert after["users"] == before["users"] and after["memberships"] == before["memberships"]
    assert before["audit"] <= after["audit"]
    with as_ops(owner_conn):
        kept = owner_conn.execute("SELECT * FROM audit WHERE audit_id = ANY(%s) ORDER BY audit_id",
                                  [[r["audit_id"] for r in old_audit]]).fetchall()
    assert kept == old_audit, "earlier audit history is not rewritten"
    if not history:
        assert after["orders"].keys() >= before["orders"].keys()
        assert after["ids"]["order_lines"] >= before["ids"]["order_lines"]
    email_changes = [f for entry in after["sync"]["diff"] if isinstance(entry, dict)
                     for f in entry["fields"] if f["field"] == "email"]
    assert email_changes, "the report still lists the address changes"
    assert all(f["old"] == sync.PLACEHOLDER_LABEL and f["new"].endswith("@" + FIXTURE_DOMAIN) for f in email_changes)
    assert LEGACY_SUFFIX not in json.dumps(after["sync"]["diff"])
    assert not sync.changed_anything(again), "a second sync finds the addresses already re-homed"


def test_rehoming_covers_both_exports_and_generated_history_through_the_one_function(monkeypatch):
    for snapshot in sync.SNAPSHOTS:
        with monkeypatch.context() as fixture:
            fixture.setenv("PORTAL_DEMO_HISTORY", "1")
            crm, learning = sync.load_snapshot(snapshot)
            crm["contacts"][0]["email"] = ""
            learning["learners"][0]["email"] = None
            plain = sync.rows_from_snapshot(crm, learning)
            fixture.setenv(sync.DEMO_EMAIL_DOMAIN_SETTING, f" {FIXTURE_DOMAIN.upper()} ")
            moved = sync.rows_from_snapshot(crm, learning)
        generated = [p for p in learning["learners"] if p["email"] and p["reference"].startswith("PN-H")]
        assert generated, "the year of history is part of what is re-homed"
        for table in sync.TABLE_ORDER:
            assert len(moved[table]) == len(plain[table])
            for old, new in zip(plain[table], moved[table]):
                assert {k: v for k, v in old.items() if k != "email"} == {k: v for k, v in new.items() if k != "email"}
                if "email" in old:
                    expected = old["email"].rpartition("@")[0] + "@" + FIXTURE_DOMAIN if old["email"] else old["email"]
                    assert new["email"] == expected
        assert moved["people"][0]["email"] == "" or moved["people"][0]["email"] is None
        assert {row["email"] for row in moved["people"] if row["email"]} and all(
            row["email"].endswith("@" + FIXTURE_DOMAIN) for row in moved["people"] + moved["account_managers"] if row["email"])
        assert not any(LEGACY_SUFFIX in str(row.values()) for rows in moved.values() for row in rows)


def test_without_the_setting_addresses_and_reports_are_unchanged(monkeypatch, staff_user, owner_conn, back_to_snapshot_1):
    monkeypatch.delenv(sync.DEMO_EMAIL_DOMAIN_SETTING, raising=False)
    before = email_columns(owner_conn)
    result = sync.sync_now(staff_user)
    assert email_columns(owner_conn) == before
    assert not sync.changed_anything(result)
    monkeypatch.setenv(sync.DEMO_EMAIL_DOMAIN_SETTING, "   ")
    assert sync.demo_email_domain() is None
    assert sync.rehome_email("a@b.invalid", None) == "a@b.invalid"


@pytest.mark.parametrize("value", [
    "not a domain", "under_score.example.net", "-lead.example.net", "trail-.example.net", "single", "a..example.net",
    "demo.example.net/path", "someone@demo.example.net", "demo.example.net:25", "demo.example.net.", "demo.123",
    "x" * 64 + ".example.net", "d\u00e9mo.example.net", ("a" * 60 + ".") * 5 + "net",
])
def test_an_invalid_demo_domain_stops_the_sync_without_echoing_it(value, staff_user, owner_conn, monkeypatch):
    before = email_columns(owner_conn)
    monkeypatch.setenv(sync.DEMO_EMAIL_DOMAIN_SETTING, value)
    with pytest.raises(sync.DemoEmailDomainError) as failure:
        sync.sync_now(staff_user)
    shown = "".join(traceback.format_exception(failure.value))
    assert sync.DEMO_EMAIL_DOMAIN_SETTING in str(failure.value)
    assert value not in shown and value not in repr(failure.value)
    assert email_columns(owner_conn) == before


def test_a_valid_demo_domain_is_lower_cased_and_trimmed(monkeypatch):
    for value in (FIXTURE_DOMAIN, f"  {FIXTURE_DOMAIN.upper()}\n", "a-b.c1.example.org"):
        monkeypatch.setenv(sync.DEMO_EMAIL_DOMAIN_SETTING, value)
        assert sync.demo_email_domain() == value.strip().lower()


def test_only_legacy_placeholder_old_addresses_read_as_placeholder_in_the_report():
    shown = sync.reported_old_value
    legacy = "casey.fixture@brand.example.invalid"
    assert shown("people", "email", legacy, FIXTURE_DOMAIN) == sync.PLACEHOLDER_LABEL
    assert shown("account_managers", "email", legacy, FIXTURE_DOMAIN) == sync.PLACEHOLDER_LABEL
    assert shown("people", "email", legacy, None) == legacy, "no re-homing, no change to the report"
    assert shown("people", "email", "pat@fixture.internal", FIXTURE_DOMAIN) == "pat@fixture.internal"
    assert shown("people", "email", f"pat@{FIXTURE_DOMAIN}", FIXTURE_DOMAIN) == f"pat@{FIXTURE_DOMAIN}"
    assert shown("people", "email", "", FIXTURE_DOMAIN) == ""
    assert shown("people", "email", None, FIXTURE_DOMAIN) is None
    assert shown("people", "job_title", legacy, FIXTURE_DOMAIN) == legacy
    assert shown("customers", "email", legacy, FIXTURE_DOMAIN) == legacy
