# What it is for: copies the fictional upstream systems (CRM and learning platform demo data files in demo_data/) into the customer tables and records what changed.
# What uses it: the admin page ("simulate upstream change", "sync now"), the 30-minute timer in app/sync_timer.py, and `python -m app.cli reset`.
# What would break without it: the customer tables would stay empty and the "last updated" stamp would never move.

import json
import os
import re
import uuid
from datetime import date
from decimal import Decimal

from psycopg.types.json import Jsonb

from app import db, demo_history
from app.paths import REPO_ROOT

DEMO_DATA_DIR = REPO_ROOT / "demo_data"
SNAPSHOTS = (1, 2)
SYNC_LOCK_ID = 7_301_126  # any fixed number; every reconcile takes this advisory lock
LONGEST_DIFF_KEPT = 40
DEMO_EMAIL_DOMAIN_SETTING = "PORTAL_DEMO_EMAIL_DOMAIN"
PLACEHOLDER_LABEL = "Placeholder address"
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Domains reserved for documentation and testing (RFC 2606, RFC 6761): what the demo files held before re-homing.
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
RESERVED_SUFFIXES = (".example", ".invalid", ".test", ".localhost", *("." + d for d in RESERVED_DOMAINS))
EMAIL_TABLES = ("account_managers", "people")

# Parents before children, so inserts never point at a missing row.
TABLE_ORDER = ("customers", "account_managers", "people", "products", "orders", "order_lines", "programmes", "enrolments")
PRIMARY_KEYS = {
    "customers": "customer_id",
    "account_managers": "manager_id",
    "people": "person_id",
    "products": "product_id",
    "orders": "order_id",
    "order_lines": "line_id",
    "programmes": "programme_id",
    "enrolments": "enrolment_id",
}
SINGULAR = {
    "customers": "customer", "account_managers": "account manager", "people": "person", "products": "product",
    "orders": "order", "order_lines": "order line", "programmes": "programme", "enrolments": "enrolment",
}


# ---------------------------------------------------------------------------
# Reading the demo data files
# ---------------------------------------------------------------------------

def load_snapshot(number):
    """Read both upstream exports for one snapshot number."""
    if number not in SNAPSHOTS:
        raise ValueError(f"no snapshot {number}")
    crm = json.loads((DEMO_DATA_DIR / f"crm_snapshot_{number}.json").read_text())
    learning = json.loads((DEMO_DATA_DIR / f"learning_snapshot_{number}.json").read_text())
    if os.environ.get("PORTAL_DEMO_HISTORY") == "1":
        demo_history.populate_history(crm, learning)
    return crm, learning


class DemoEmailDomainError(ValueError):
    """PORTAL_DEMO_EMAIL_DOMAIN is set but is not a domain name. The message never holds the value."""


def demo_email_domain():
    """The optional private domain for invented demo addresses, from PORTAL_DEMO_EMAIL_DOMAIN: None when unset
    or blank, otherwise a lower-case DNS name of at least two letter-digit-hyphen labels. Anything else stops
    the run, and the error does not repeat the value."""
    value = os.environ.get(DEMO_EMAIL_DOMAIN_SETTING, "").strip()
    if not value:
        return None
    domain = value.lower()
    labels = domain.split(".")
    if (len(domain) > 253 or len(labels) < 2 or not all(DNS_LABEL.fullmatch(label) for label in labels)
            or labels[-1].isdigit()):
        raise DemoEmailDomainError(f"{DEMO_EMAIL_DOMAIN_SETTING} is not a valid domain name")
    return domain


def rehome_email(email, domain):
    """An invented address at the tenant domain, with its local part kept. Empty values, values with no
    local part or no @, and every value when no domain is set are returned as they were."""
    if domain is None or not email or not email.strip():
        return email
    local, at, _old_domain = email.strip().rpartition("@")
    return f"{local}@{domain}" if at and local else email


def is_placeholder_address(email):
    """True for an address at one of the reserved documentation or testing domains."""
    domain = (email or "").strip().rpartition("@")[2].lower()
    return domain in RESERVED_DOMAINS or domain.endswith(RESERVED_SUFFIXES)


def pounds_to_pence(text):
    return int(Decimal(text) * 100)


def day_or_none(text):
    return date.fromisoformat(text) if text else None


def rows_from_snapshot(crm, learning):
    """Turn the two exports into rows shaped exactly like the database tables."""
    U = uuid.UUID
    domain = demo_email_domain()  # checked first, so a bad setting stops the run before any row is built
    rows = {table: [] for table in TABLE_ORDER}
    for a in crm["accounts"]:
        rows["customers"].append({
            "customer_id": U(a["account_id"]), "reference": a["reference"], "name": a["name"], "status": a["status"],
            "sector": a["sector"], "city": a["city"], "client_since": day_or_none(a["client_since"]),
        })
        m = a["account_manager"]
        rows["account_managers"].append({
            "manager_id": U(m["manager_id"]), "customer_id": U(a["account_id"]), "full_name": m["full_name"],
            "job_title": m["job_title"], "email": rehome_email(m["email"], domain), "phone": m["phone"],
        })
    for c in crm["contacts"]:
        rows["people"].append({
            "person_id": U(c["contact_id"]), "customer_id": U(c["account_id"]), "reference": c["reference"],
            "full_name": c["full_name"], "email": rehome_email(c["email"], domain), "job_title": c["job_title"],
            "kind": "contact",
        })
    for p in crm["products"]:
        rows["products"].append({
            "product_id": U(p["product_id"]), "customer_id": U(p["account_id"]), "reference": p["reference"],
            "name": p["name"], "format": p["format"], "price_pence": pounds_to_pence(p["price_gbp"]),
        })
    for o in crm["orders"]:
        rows["orders"].append({
            "order_id": U(o["order_id"]), "customer_id": U(o["account_id"]), "reference": o["reference"],
            "ordered_on": day_or_none(o["ordered_on"]), "status": o["status"], "purchase_order": o["purchase_order"],
        })
        for line in o["lines"]:
            rows["order_lines"].append({
                "line_id": U(line["line_id"]), "customer_id": U(o["account_id"]), "order_id": U(o["order_id"]),
                "product_id": U(line["product_id"]), "quantity": line["quantity"],
                "unit_price_pence": pounds_to_pence(line["unit_price_gbp"]),
            })
    for person in learning["learners"]:
        rows["people"].append({
            "person_id": U(person["learner_id"]), "customer_id": U(person["account_id"]), "reference": person["reference"],
            "full_name": person["full_name"], "email": rehome_email(person["email"], domain),
            "job_title": person["job_title"], "kind": "learner",
        })
    for p in learning["programmes"]:
        rows["programmes"].append({
            "programme_id": U(p["programme_id"]), "customer_id": U(p["account_id"]), "product_id": U(p["product_id"]),
            "reference": p["reference"], "name": p["name"],
            "starts_on": day_or_none(p["starts_on"]), "ends_on": day_or_none(p["ends_on"]),
        })
    for e in learning["enrolments"]:
        rows["enrolments"].append({
            "enrolment_id": U(e["enrolment_id"]), "customer_id": U(e["account_id"]), "programme_id": U(e["programme_id"]),
            "person_id": U(e["learner_id"]), "status": e["completion"], "attendance_pct": e["attendance_pct"],
            "score": e["grade"], "completed_on": day_or_none(e["completed_on"]),
        })
    return rows


# ---------------------------------------------------------------------------
# The reconcile
# ---------------------------------------------------------------------------

def take_sync_lock(conn, wait):
    """Take the lock for this transaction. A reset waits and a sync tries once."""
    if wait:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", [SYNC_LOCK_ID])
        return True
    return conn.execute("SELECT pg_try_advisory_xact_lock(%s) AS got", [SYNC_LOCK_ID]).fetchone()["got"]


def names_by_id(rows_by_table):
    """ID to a readable name for the records others are named after: orders, people and programmes."""
    names = {}
    for row in rows_by_table.get("orders", []):
        names[row["order_id"]] = row["reference"]
    for row in rows_by_table.get("people", []):
        names[row["person_id"]] = row["full_name"]
    for row in rows_by_table.get("programmes", []):
        names[row["programme_id"]] = row["name"]
    return names


def describe(table, row, names):
    """A record as the staff page names it: "Order SO-UEMPW3", "Order line on SO-KKWXDD",
    "Enrolment of Jack Jennings on Accounting Fundamentals 2026"."""
    if table == "order_lines":
        return f"Order line on {names.get(row['order_id'], 'an order')}"
    if table == "enrolments":
        return f"Enrolment of {names.get(row['person_id'], 'a learner')} on {names.get(row['programme_id'], 'a programme')}"
    label = row.get("reference") or row.get("full_name") or row.get("name") or str(row[PRIMARY_KEYS[table]])[:8]
    return f"{SINGULAR[table].capitalize()} {label}"


def stored_value(value):
    """A value as the list of changes keeps it: text (dates as 2026-11-26), or None for nothing."""
    return None if value is None else str(value)


def reported_old_value(table, field, old, domain):
    """The old value as the change report shows it. While demo addresses are being re-homed, a legacy reserved
    placeholder address on a demo person or account manager reads "Placeholder address"; nothing else is
    changed, and the audit log and earlier change reports are not rewritten."""
    if (domain and field == "email" and table in EMAIL_TABLES and is_placeholder_address(old)
            and not old.strip().lower().endswith("@" + domain)):
        return PLACEHOLDER_LABEL
    return old


def change_entry(kind, table, row, names, fields=()):
    """One record in the list of changes, with every field that changed on it grouped together."""
    return {"kind": kind, "table": table, "record": describe(table, row, names),
            "fields": [{"field": f, "old": stored_value(old), "new": stored_value(new)} for f, old, new in fields]}


def read_existing_rows(conn, table, columns):
    key = PRIMARY_KEYS[table]
    found = conn.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
    return {row[key]: dict(row) for row in found}


def insert_row(conn, table, row):
    columns = list(row)
    placeholders = ", ".join(["%s"] * len(columns))
    conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})", list(row.values()))


def update_row(conn, table, row, changed_columns):
    key = PRIMARY_KEYS[table]
    assignments = ", ".join(f"{c} = %s" for c in changed_columns)
    conn.execute(f"UPDATE {table} SET {assignments} WHERE {key} = %s", [row[c] for c in changed_columns] + [row[key]])


def delete_row(conn, table, key_value):
    conn.execute(f"DELETE FROM {table} WHERE {PRIMARY_KEYS[table]} = %s", [key_value])


def reconcile(conn, *, reset=False):
    """In a portal_ops transaction, take the advisory lock before the sync row lock."""
    if not take_sync_lock(conn, wait=reset):
        return {"status": "already running", "counts": {}, "diff": []}
    snapshot = read_upstream_snapshot(conn)
    if reset:
        snapshot = 1
        conn.execute("UPDATE sync_status SET upstream_snapshot = %s", [snapshot])
    return apply_snapshot(conn, snapshot)


def apply_snapshot(conn, snapshot):
    """Match the locked snapshot and report the counts and changed records."""
    wanted = rows_from_snapshot(*load_snapshot(snapshot))
    domain = demo_email_domain()
    names = names_by_id(wanted)
    counts, diff, existing_by_table = {}, [], {}
    for table in TABLE_ORDER:
        # Empty tables still need the old rows to name deletions in the change report.
        columns = list(wanted[table][0]) if wanted[table] else ["*"]
        existing = read_existing_rows(conn, table, columns)
        existing_by_table[table] = existing
        counts[table] = {"inserted": 0, "updated": 0, "deleted": 0, "total": len(wanted[table])}
        for row in wanted[table]:
            old = existing.get(row[PRIMARY_KEYS[table]])
            if old is None:
                insert_row(conn, table, row)
                counts[table]["inserted"] += 1
                diff.append(change_entry("new", table, row, names))
                continue
            changed = [c for c in columns if old[c] != row[c]]
            if changed:
                update_row(conn, table, row, changed)
                counts[table]["updated"] += 1
                diff.append(change_entry("changed", table, row, names, [(c, reported_old_value(table, c, old[c], domain), row[c]) for c in changed]))
    # A removed record is named from what the database held, since it is gone from the snapshot.
    names = {**names_by_id({t: list(rows.values()) for t, rows in existing_by_table.items()}), **names}
    for table in reversed(TABLE_ORDER):
        wanted_keys = {row[PRIMARY_KEYS[table]] for row in wanted[table]}
        for key_value, old in existing_by_table[table].items():
            if key_value not in wanted_keys:
                delete_row(conn, table, key_value)
                counts[table]["deleted"] += 1
                diff.append(change_entry("removed", table, old, names))
    diff = diff[:LONGEST_DIFF_KEPT] or ["no changes"]
    conn.execute(
        """UPDATE sync_status SET applied_snapshot = %s, synced_at = now(), counts = %s, diff = %s""",
        [snapshot, Jsonb(counts), Jsonb(diff)],
    )
    return {"status": "done", "snapshot": snapshot, "counts": counts, "diff": diff}


def read_upstream_snapshot(conn):
    return conn.execute("SELECT upstream_snapshot FROM sync_status FOR UPDATE").fetchone()["upstream_snapshot"]


def read_sync_report_for_staff(conn):
    """As portal_ops, for the staff page: the stamp plus the counts and the list
    of changes from the last reconcile. portal_app may read only the stamp."""
    return conn.execute(
        "SELECT upstream_snapshot, applied_snapshot, synced_at, counts, diff FROM sync_status").fetchone()


def summarise(result):
    if result["status"] != "done":
        return result["status"]
    changes = sum(c["inserted"] + c["updated"] + c["deleted"] for c in result["counts"].values())
    return f"applied snapshot {result['snapshot']}, {changes} changed {'row' if changes == 1 else 'rows'}"


# ---------------------------------------------------------------------------
# What the admin page, the timer and the reset command call
# ---------------------------------------------------------------------------

def simulate_upstream_change(user, route="/admin/simulate-change"):
    """Staff: the upstream systems now hold snapshot 2. Nothing in the customer
    tables changes until the next sync."""
    with db.staff_transaction(user) as conn:
        conn.execute("UPDATE sync_status SET upstream_snapshot = 2")
    db.write_audit("simulate change", "upstream is snapshot 2", route,
                   user.tenant_id, user.object_id, user.customer_id)


def sync_now(user, route="/admin/sync"):
    """Staff: apply the current upstream snapshot now."""
    with db.staff_transaction(user) as conn:
        result = reconcile(conn)
    db.write_audit("sync", summarise(result), route, user.tenant_id, user.object_id, user.customer_id)
    return result


def run_scheduled_sync():
    """The body of the 30-minute timer in app/sync_timer.py. Safe to call from
    several processes at once: only one reconcile runs at a time. A completed
    run that changed nothing writes no audit row (the timer's log line and the
    sync stamp still record it), so a quiet night does not push real events
    out of the staff page's audit list; a run that changed something, or did
    not complete, is audited."""
    with db.ops_transaction() as conn:
        result = reconcile(conn)
    if result["status"] != "done" or changed_anything(result):
        db.write_audit("sync", summarise(result), "timer")
    return result


def changed_anything(result):
    """True when a reconcile inserted, updated or deleted at least one row."""
    return any(count[kind] for count in result["counts"].values() for kind in ("inserted", "updated", "deleted"))


def reset_to_first_snapshot(conn):
    """For `python -m app.cli reset`: upstream back to snapshot 1 and applied.
    Users, memberships and the audit log are not touched. The connection must
    already be inside a transaction acting as portal_ops."""
    return reconcile(conn, reset=True)
