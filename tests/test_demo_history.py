# What it is for: pins the generated year of records: its identifiers never change, and its learners read as real people.
# What uses it: pytest, through check.sh.
# What would break without it: a name change could silently renumber records that deployed databases already hold.

import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path

from app.demo_history import populate_history

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
# sha256 of the sorted identifiers and references the generator made on 28 November 2026, before the names changed.
IDENTIFIERS_SHA256 = "4411def4d2de00ea42208a75b86465d17162c7996a12e50fcb9b27b38d96ceb7"


def generated(snapshot):
    crm = json.loads((FIXTURES / f"crm-snapshot-{snapshot}.json").read_text())
    learning = json.loads((FIXTURES / f"learning-snapshot-{snapshot}.json").read_text())
    base = {key: len(rows) for source in (crm, learning) for key, rows in source.items() if isinstance(rows, list)}
    populate_history(crm, learning)
    added = {kind: source[kind][base[kind]:] for kind, source in
             (("learners", learning), ("programmes", learning), ("enrolments", learning), ("orders", crm))}
    return crm, learning, added


def identifiers(added):
    found = set()
    for kind, rows in added.items():
        for row in rows:
            found.update(f"{kind}.{key}={value}" for key, value in row.items()
                         if key.endswith("_id") or key in ("reference", "purchase_order"))
            found.update(f"lines.line_id={line['line_id']}" for line in row.get("lines", ()))
    return found


def test_generated_identifiers_never_change():
    for snapshot in (1, 2):
        added = generated(snapshot)[2]
        # Extra orders use their own reference series, so the original identifier digest remains a guard.
        original = {**added, "orders": [row for row in added["orders"] if not row["reference"].startswith("SO-X")]}
        text = "\n".join(sorted(identifiers(original))) + "\n"
        assert hashlib.sha256(text.encode()).hexdigest() == IDENTIFIERS_SHA256
    assert generated(1)[2] == generated(1)[2]


def test_generated_learners_have_distinct_ordinary_names():
    for snapshot in (1, 2):
        crm, learning, added = generated(snapshot)
        for account in crm["accounts"]:
            ours = account["account_id"]
            names = [p["full_name"] for p in learning["learners"] if p["account_id"] == ours]
            names += [p["full_name"] for p in crm["contacts"] if p["account_id"] == ours]
            surnames = Counter(name.split(" ", 1)[1] for name in names)
            first_names = Counter(name.split()[0] for name in names)
            assert max(surnames.values()) == 1, surnames.most_common(2)
            assert max(first_names.values()) <= 2, first_names.most_common(2)
        for person in added["learners"]:
            first, last = person["full_name"].lower().split(" ", 1)
            assert person["email"] == f"{first}.{last}@training.example.invalid"


def test_both_customers_have_varied_orders_and_a_running_programme():
    today = date(2026, 11, 28)
    for snapshot in (1, 2):
        crm, learning, added = generated(snapshot)
        for account in crm["accounts"]:
            account_id = account["account_id"]
            orders = [row for row in added["orders"] if row["account_id"] == account_id]
            counts = Counter(row["ordered_on"][:7] for row in orders)
            assert len(counts) == 12
            assert min(counts.values()) == 1 and max(counts.values()) >= 3
            assert {"paid", "delivered", "invoiced", "confirmed"} <= {row["status"] for row in orders}
            programmes = [row for row in added["programmes"] if row["account_id"] == account_id]
            running = [row for row in programmes if date.fromisoformat(row["starts_on"]) <= today
                       <= date.fromisoformat(row["ends_on"])]
            assert running
            enrolments = [row for row in added["enrolments"] if row["programme_id"] in
                          {programme["programme_id"] for programme in running}]
            assert {"completed", "in progress"} <= {row["completion"] for row in enrolments}
            assert all(row["completed_on"] is None and row["grade"] is None
                       for row in enrolments if row["completion"] == "in progress")
        for kind, id_key in (("orders", "order_id"), ("programmes", "programme_id"),
                             ("learners", "learner_id"), ("enrolments", "enrolment_id")):
            ids = [row[id_key] for row in added[kind]]
            assert len(ids) == len(set(ids))
