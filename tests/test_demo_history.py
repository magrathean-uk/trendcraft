# What it is for: pins the generated year of records: its identifiers never change, and its learners read as real people.
# What uses it: pytest, through check.sh.
# What would break without it: a name change could silently renumber records that deployed databases already hold.

import hashlib
import json
from collections import Counter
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
        text = "\n".join(sorted(identifiers(generated(snapshot)[2]))) + "\n"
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
