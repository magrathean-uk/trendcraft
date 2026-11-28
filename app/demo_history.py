# Adds a repeatable fictional year to the demo snapshots, with each customer on its own calendar and order rhythm.
# app.sync uses the same additions for both snapshot versions when the demo opts in, and gives the snapshots' own
# orders and programmes the customer's purchase-order style and cohort names; people, customers and products keep theirs.
from datetime import date, timedelta
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5


MONTHS = [(2025, 12), *((2026, month) for month in range(1, 12))]
# The last day a learner can have completed on; a learner due to finish later is still in progress.
LAST_COMPLETION = date(2026, 11, 27)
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
# One habit per customer, in customer order: how many months each programme takes orders for, the day of the month
# the main order goes in (one per month), how many days after the first order the programme opens and after the last
# one it closes, how many days before the close its learners finish, the places bought each month, how many extra
# orders a month brings, the extra orders' first day and spacing, their places, the lowest attendance and its range,
# and the purchase-order style.
CUSTOMER_HABITS = (
    {"blocks": (3, 3, 3, 3), "order_days": (2, 6, 3, 8, 4, 7, 3, 5, 9, 2, 6, 4), "lead": 3, "tail": 52,
     "finish": 42, "places": (4, 6, 3, 5, 7, 4, 6, 5, 3, 6, 5, 4), "extra": (0, 1, 0, 2, 1, 0, 2, 1, 0, 1, 2, 1),
     "extra_day": (15, 8), "extra_places": (2, 7), "attendance": (74, 27), "po": "initials"},
    {"blocks": (4, 3, 3, 2), "order_days": (9, 14, 11, 16, 12, 10, 15, 13, 11, 14, 10, 12), "lead": 10, "tail": 64,
     "finish": 49, "places": (2, 3, 2, 4, 3, 2, 3, 4, 2, 3, 4, 5), "extra": (1, 0, 0, 2, 0, 1, 0, 0, 2, 0, 1, 0),
     "extra_day": (22, 3), "extra_places": (5, 12), "attendance": (79, 21), "po": "erp"},
    {"blocks": (2, 3, 3, 4), "order_days": (1, 5, 2, 4, 6, 1, 3, 5, 2, 4, 1, 3), "lead": 6, "tail": 44,
     "finish": 35, "places": (3, 2, 4, 3, 2, 5, 3, 2, 4, 3, 5, 2), "extra": (0, 0, 1, 0, 2, 0, 1, 0, 0, 2, 0, 1),
     "extra_day": (11, 9), "extra_places": (1, 4), "attendance": (68, 28), "po": "year"},
)
REFERENCE_LETTERS = "3456789ACDEFHJKMNPQRTUVWXY"


def demo_id(account, *parts):
    return str(uuid5(NAMESPACE_URL, "/".join(("portal-demo", account, *map(str, parts)))))


def spread(*parts):
    """A repeatable whole number for the given parts, the same on every machine and every run."""
    return int.from_bytes(sha256("/".join(map(str, parts)).encode()).digest()[:8], "big")


def reference(prefix, record_id):
    """A six-character reference in the style the upstream systems use, fixed by the record's ID."""
    number = spread("reference", record_id)
    letters = []
    for _ in range(6):
        number, digit = divmod(number, len(REFERENCE_LETTERS))
        letters.append(REFERENCE_LETTERS[digit])
    return f"{prefix}-{''.join(letters)}"


def initials(name):
    return "".join(word[0] for word in name.split() if word[0].isupper() and not word.isupper())


def number_purchase_orders(orders, customer, style):
    """Each customer's buyers number their own purchase orders in date order, in their own style. An order recorded
    without a purchase order keeps none."""
    serials = {}
    for order in sorted(orders, key=lambda row: (row["ordered_on"], row["order_id"])):
        if "purchase_order" in order and not order["purchase_order"]:
            continue
        ordered_on = date.fromisoformat(order["ordered_on"])
        # The year style starts again each January; the others count on from a number of the customer's own.
        series = ordered_on.year if style == "year" else None
        start = (ordered_on.month - 1) * 14 if series else 1800 + spread("po", customer["account_id"]) % 700
        serial = serials[series] = serials.get(series, start) + 1 + spread("po-step", order["order_id"]) % 4
        if style == "erp":
            order["purchase_order"] = f"45{serial * 7:06}"
        elif style == "year":
            order["purchase_order"] = f"{ordered_on:%Y}/{serial:03}"
        else:
            order["purchase_order"] = f"{initials(customer['name'])}-{serial}"


def cohort_name(product, starts_on):
    return f"{product['name']} · {starts_on:%b %Y} cohort"


def populate_history(crm, learning):
    for account_index, customer in enumerate(crm["accounts"]):
        account = customer["account_id"]
        learners = [p for p in learning["learners"] if p["account_id"] == account]
        products = [p for p in crm["products"] if p["account_id"] == account]
        if not learners or not products:
            continue
        for programme in learning["programmes"]:
            course = next((p for p in products if p["product_id"] == programme["product_id"]), None)
            if programme["account_id"] == account and course:
                programme["name"] = cohort_name(course, date.fromisoformat(programme["starts_on"]))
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

        habit = CUSTOMER_HABITS[account_index % len(CUSTOMER_HABITS)]
        lowest, width = habit["attendance"]
        orders, first_month = [], 0
        for block, length in enumerate(habit["blocks"]):
            months = MONTHS[first_month:first_month + length]
            first_month += length
            product = products[block % len(products)]
            programme_id = demo_id(account, "programme", block)
            order_days = [date(year, month, habit["order_days"][MONTHS.index((year, month))]) for year, month in months]
            starts_on = order_days[0] + timedelta(days=habit["lead"])
            ends_on = order_days[-1] + timedelta(days=habit["tail"])
            learning["programmes"].append({
                "programme_id": programme_id, "account_id": account, "product_id": product["product_id"],
                "reference": reference("PG", programme_id),
                "name": cohort_name(product, starts_on),
                "starts_on": starts_on.isoformat(), "ends_on": ends_on.isoformat(),
            })
            learner_index = block * 5 + account_index * 3
            for (year, month), ordered_on in zip(months, order_days):
                index = MONTHS.index((year, month))
                count = habit["places"][index]
                status = ("delivered", "invoiced", "confirmed")[index - 9] if index >= 9 else "paid"
                order_id = demo_id(account, "order", year, month)
                orders.append({
                    "order_id": order_id, "account_id": account, "reference": reference("SO", order_id),
                    "ordered_on": ordered_on.isoformat(), "status": status,
                    "lines": [{
                        "line_id": demo_id(account, "line", year, month), "product_id": product["product_id"],
                        "quantity": count, "unit_price_gbp": product["price_gbp"],
                    }],
                })
                for position in range(count):
                    learner = learners[learner_index % len(learners)]
                    learner_index += 1
                    # Learners finish in the programme's last weeks, whichever month their place was bought in.
                    completed_on = ends_on - timedelta(days=spread("finish", account, index, position) % habit["finish"])
                    done = completed_on <= LAST_COMPLETION
                    learning["enrolments"].append({
                        "enrolment_id": demo_id(account, "enrolment", programme_id, learner["learner_id"]),
                        "account_id": account, "programme_id": programme_id, "learner_id": learner["learner_id"],
                        "completion": "completed" if done else "in progress",
                        "completed_on": completed_on.isoformat() if done else None,
                        "attendance_pct": lowest + spread("attendance", account, index, position) % width,
                        "grade": 62 + spread("grade", account, index, position) % 37 if done else None,
                    })

                first_day, gap = habit["extra_day"]
                low, high = habit["extra_places"]
                for extra in range(habit["extra"][index]):
                    extra_product = products[(block + extra + 1) % len(products)]
                    order_id = demo_id(account, "additional-order", year, month, extra)
                    orders.append({
                        "order_id": order_id, "account_id": account, "reference": reference("SO", order_id),
                        "ordered_on": date(year, month, first_day + extra * gap).isoformat(), "status": status,
                        "lines": [{
                            "line_id": demo_id(account, "additional-line", year, month, extra),
                            "product_id": extra_product["product_id"],
                            "quantity": low + spread("places", order_id) % (high - low + 1),
                            "unit_price_gbp": extra_product["price_gbp"],
                        }],
                    })
        crm["orders"].extend(orders)
        number_purchase_orders([o for o in crm["orders"] if o["account_id"] == account], customer, habit["po"])
