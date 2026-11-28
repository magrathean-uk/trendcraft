# Adds a repeatable fictional year to the demo snapshots.
# app.sync uses the same additions for both snapshot versions when the demo opts in.
# Existing record IDs and the second snapshot's upstream changes are preserved.
from datetime import date
from uuid import NAMESPACE_URL, uuid5


MONTHS = [(2025, 12), *((2026, month) for month in range(1, 12))]
# Twelve learners per customer, in customer order. Every name is distinct, and no surname repeats one already in that
# customer's snapshots. The list position fixes each learner's identifiers, so a name can change but never its place.
LEARNER_NAMES = (
    ("Amelia", "Barker"), ("Kieran", "Holt"), ("Priyanka", "Desai"), ("Stuart", "McLeod"),
    ("Bethany", "Lord"), ("Tomasz", "Nowak"), ("Rebecca", "Hirst"), ("Adam", "Walsh"),
    ("Natalie", "Cross"), ("Gurpreet", "Sandhu"), ("Craig", "Fletcher"), ("Lauren", "Pickering"),
    ("Sarah", "Docherty"), ("Jamal", "Hussain"), ("Emma", "Stokes"), ("Rob", "Kendall"),
    ("Charlotte", "Moss"), ("Aled", "Morgan"), ("Hayley", "Burton"), ("Matthew", "Lam"),
    ("Joanne", "Fraser"), ("Ashok", "Patel"), ("Kate", "Sherwood"), ("Declan", "Murphy"),
    ("Jessica", "Platt"), ("Mark", "Haworth"), ("Nadia", "Begum"), ("Ryan", "Tolley"),
    ("Shona", "Reid"), ("Paul", "Garside"), ("Amira", "Khalil"), ("Lewis", "Booth"),
    ("Claire", "Dempsey"), ("Sam", "Okonkwo"), ("Helen", "Marsh"), ("Connor", "Bright"),
)
COHORT_SIZES = (3, 6, 4, 5, 2, 6, 4, 5, 7, 4, 6, 5)


def demo_id(account, *parts):
    return str(uuid5(NAMESPACE_URL, "/".join(("portal-demo", account, *map(str, parts)))))


def populate_history(crm, learning):
    for account_index, customer in enumerate(crm["accounts"]):
        account = customer["account_id"]
        learners = [p for p in learning["learners"] if p["account_id"] == account]
        products = [p for p in crm["products"] if p["account_id"] == account]
        if not learners or not products:
            continue
        roles = list(dict.fromkeys(p["job_title"] for p in learners if p["job_title"]))
        for index in range(12):
            i = account_index * 12 + index
            first, last = LEARNER_NAMES[i % len(LEARNER_NAMES)]
            learner = {
                "learner_id": demo_id(account, "learner", i), "account_id": account,
                "reference": f"PN-H{account_index + 1}{index + 1:03}",
                "full_name": f"{first} {last}",
                "email": f"{first.lower()}.{last.lower()}@training.example.invalid",
                "job_title": roles[index % len(roles)] if roles else None,
            }
            learning["learners"].append(learner)
            learners.append(learner)

        for quarter in range(4):
            months = MONTHS[quarter * 3:(quarter + 1) * 3]
            product = products[quarter % len(products)]
            programme_id = demo_id(account, "programme", quarter)
            learning["programmes"].append({
                "programme_id": programme_id, "account_id": account, "product_id": product["product_id"],
                "reference": f"PG-H{account_index + 1}{quarter + 1:03}",
                "name": f"{product['name']} · {date(*months[0], 1):%b %Y} cohort",
                "starts_on": date(*months[0], 5).isoformat(), "ends_on": date(*months[-1], 21).isoformat(),
            })
            learner_index = quarter * 5
            for year, month in months:
                index = MONTHS.index((year, month))
                count = COHORT_SIZES[(index + 2 * account_index) % len(COHORT_SIZES)]
                order_id = demo_id(account, "order", year, month)
                crm["orders"].append({
                    "order_id": order_id, "account_id": account, "reference": f"SO-H{account_index + 1}{index + 1:03}",
                    "ordered_on": date(year, month, 4).isoformat(), "status": "paid",
                    "purchase_order": f"PO-H{account_index + 1}{index + 1:03}",
                    "lines": [{
                        "line_id": demo_id(account, "line", year, month), "product_id": product["product_id"],
                        "quantity": count, "unit_price_gbp": product["price_gbp"],
                    }],
                })
                for position in range(count):
                    learner = learners[learner_index % len(learners)]
                    learner_index += 1
                    learning["enrolments"].append({
                        "enrolment_id": demo_id(account, "enrolment", programme_id, learner["learner_id"]),
                        "account_id": account, "programme_id": programme_id, "learner_id": learner["learner_id"],
                        "completion": "completed", "completed_on": date(year, month, 13 + position).isoformat(),
                        "attendance_pct": 74 + (index * 7 + position * 11 + account_index * 5) % 27,
                        "grade": 65 + (index * 13 + position * 3 + account_index * 7) % 36,
                    })
