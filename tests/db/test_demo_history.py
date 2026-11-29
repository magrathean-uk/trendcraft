# What it is for: pins the generated year of records: people keep their identifiers, and each customer's year reads as its own.
# What uses it: pytest, through check.sh.
# What would break without it: a changed person ID would lose a directory profile and portrait, or the customers could drift back into copies of each other.

import hashlib
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from app.demo_history import LAST_COMPLETION, MONTHS, populate_history

DEMO_DATA = Path(__file__).resolve().parent.parent.parent / "demo_data"
# sha256 of the sorted customer, account manager, person and product identifiers and references, both snapshots with
# the generated year added. The live database pairs people with directory profiles and portraits by these.
PEOPLE_SHA256 = "741ebefde9f4d3fedbb379a408bd22ef0f698018b60267d3db11e187370560c0"
# sha256 of the sorted identifiers of the generated orders, order lines, programmes and enrolments.
RECORDS_SHA256 = "76d1c76e1e221a92dac04f622093ddd5cfcd0bd1b813caae06c71a77355e1c69"


def generated(snapshot):
    crm = json.loads((DEMO_DATA / f"crm_snapshot_{snapshot}.json").read_text())
    learning = json.loads((DEMO_DATA / f"learning_snapshot_{snapshot}.json").read_text())
    base = {key: len(rows) for source in (crm, learning) for key, rows in source.items() if isinstance(rows, list)}
    populate_history(crm, learning)
    added = {kind: source[kind][base[kind]:] for kind, source in
             (("learners", learning), ("programmes", learning), ("enrolments", learning), ("orders", crm))}
    return crm, learning, added


def digest(lines):
    return hashlib.sha256(("\n".join(sorted(lines)) + "\n").encode()).hexdigest()


def people_identifiers(crm, learning):
    found = set()
    for account in crm["accounts"]:
        found.add(f"customer {account['account_id']} {account['reference']}")
        found.add(f"account manager {account['account_manager']['manager_id']} {account['account_id']}")
    found.update(f"person {row['contact_id']} {row['reference']}" for row in crm["contacts"])
    found.update(f"person {row['learner_id']} {row['reference']}" for row in learning["learners"])
    found.update(f"product {row['product_id']} {row['reference']}" for row in crm["products"])
    return found


def test_people_customers_and_products_keep_their_identifiers():
    found = set()
    for snapshot in (1, 2):
        crm, learning, _ = generated(snapshot)
        found |= people_identifiers(crm, learning)
    assert len(found) == 109
    assert digest(found) == PEOPLE_SHA256


def test_the_year_is_the_same_on_every_run():
    for snapshot in (1, 2):
        added = generated(snapshot)[2]
        assert added == generated(snapshot)[2]
        ids = {f"{kind}.{key}={value}" for kind, rows in added.items() for row in rows
               for key, value in row.items() if key in ("order_id", "programme_id", "enrolment_id")}
        ids |= {f"lines.line_id={line['line_id']}" for row in added["orders"] for line in row["lines"]}
        assert digest(ids) == RECORDS_SHA256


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


def by_customer(crm, added):
    for account in crm["accounts"]:
        ours = account["account_id"]
        programmes = [row for row in added["programmes"] if row["account_id"] == ours]
        orders = [row for row in added["orders"] if row["account_id"] == ours]
        enrolments = [row for row in added["enrolments"] if row["account_id"] == ours]
        yield account, programmes, orders, enrolments


def test_each_customer_has_varied_orders_and_a_running_programme():
    today = date(2026, 11, 30)
    for snapshot in (1, 2):
        crm, learning, added = generated(snapshot)
        for account, programmes, orders, _ in by_customer(crm, added):
            counts = Counter(row["ordered_on"][:7] for row in orders)
            assert len(counts) == 12
            assert min(counts.values()) == 1 and max(counts.values()) >= 3
            assert {"paid", "delivered", "invoiced", "confirmed"} <= {row["status"] for row in orders}
            running = [row for row in programmes if date.fromisoformat(row["starts_on"]) <= today
                       <= date.fromisoformat(row["ends_on"])]
            assert running, account["name"]
            enrolments = [row for row in added["enrolments"] if row["programme_id"] in
                          {programme["programme_id"] for programme in running}]
            assert "in progress" in {row["completion"] for row in enrolments}
            assert all(row["completed_on"] is None and row["grade"] is None
                       for row in enrolments if row["completion"] == "in progress")
        for kind, id_key in (("orders", "order_id"), ("programmes", "programme_id"),
                             ("learners", "learner_id"), ("enrolments", "enrolment_id")):
            ids = [row[id_key] for row in added[kind]]
            assert len(ids) == len(set(ids))
        for kind, source in (("orders", crm), ("programmes", learning)):
            references = Counter((row["account_id"], row["reference"]) for row in source[kind])
            assert max(references.values()) == 1, references.most_common(1)


def test_learners_finish_near_their_programme_end_across_the_year():
    for snapshot in (1, 2):
        crm, _, added = generated(snapshot)
        for account, programmes, _, enrolments in by_customer(crm, added):
            dates = {row["programme_id"]: (date.fromisoformat(row["starts_on"]), date.fromisoformat(row["ends_on"]))
                     for row in programmes}
            for row in enrolments:
                if row["completion"] == "completed":
                    starts_on, ends_on = dates[row["programme_id"]]
                    completed_on = date.fromisoformat(row["completed_on"])
                    # In the programme's last weeks: never in its first half, never after it closes.
                    assert starts_on + (ends_on - starts_on) / 2 < completed_on <= ends_on, (row, starts_on, ends_on)
                    assert completed_on <= LAST_COMPLETION
            months = {row["completed_on"][:7] for row in enrolments if row["completed_on"]}
            year = {f"{year}-{month:02}" for year, month in MONTHS}
            assert len(months & year) >= 6, (account["name"], sorted(months))


def test_the_customers_do_not_mirror_each_other():
    crm, _, added = generated(1)
    years = list(by_customer(crm, added))
    assert len(years) == 3
    seen = {"order days": set(), "programme dates": set(), "order counts": set(), "places": set(), "po style": set()}
    for account, programmes, orders, _ in years:
        everything = [row for row in crm["orders"] if row["account_id"] == account["account_id"]]
        mine = {
            "order days": tuple(sorted(row["ordered_on"][5:] for row in orders)),
            "programme dates": tuple(sorted((row["starts_on"], row["ends_on"]) for row in programmes)),
            "order counts": tuple(sorted(Counter(row["ordered_on"][:7] for row in orders).items())),
            "places": tuple(row["lines"][0]["quantity"] for row in sorted(orders, key=lambda row: row["ordered_on"])),
            "po style": re.sub(r"\d", "9", orders[0]["purchase_order"]),
        }
        for key, value in mine.items():
            assert value not in seen[key], (key, account["name"])
            seen[key].add(value)
        for row in orders:
            assert re.fullmatch(r"SO-[A-Z0-9]{6}", row["reference"]), row["reference"]
        # The snapshots' own orders take the customer's style too, so its Orders list has one purchase-order format.
        for row in everything:
            assert not set(re.findall(r"\d{3,}", row["purchase_order"])) & set(re.findall(r"\d{3,}", row["reference"]))
            assert re.sub(r"\d", "9", row["purchase_order"])[:4] == mine["po style"][:4], row["purchase_order"]
            assert len(row["purchase_order"]) <= 8, "a longer one wraps in the Orders list at desktop width"
        purchase_orders = [row["purchase_order"] for row in everything]
        assert len(set(purchase_orders)) == len(purchase_orders)
        assert all(re.fullmatch(r"PG-[A-Z0-9]{6}", row["reference"]) for row in programmes)


def test_snapshot_orders_and_programmes_match_the_year():
    """Every programme reads '<Course> · <Mon YYYY> cohort', once per customer, and an order in both snapshots keeps
    its purchase order, so the second snapshot changes no purchase order of the first."""
    first, second = generated(1), generated(2)
    for crm, learning, _ in (first, second):
        for account in crm["accounts"]:
            names = [row["name"] for row in learning["programmes"] if row["account_id"] == account["account_id"]]
            assert all(re.fullmatch(r".+ · [A-Z][a-z]{2} \d{4} cohort", name) for name in names), names
            assert len(names) == len(set(names)), names
    before = {row["order_id"]: row["purchase_order"] for row in first[0]["orders"]}
    after = {row["order_id"]: row["purchase_order"] for row in second[0]["orders"]}
    assert all(after[order_id] == purchase_order for order_id, purchase_order in before.items())
