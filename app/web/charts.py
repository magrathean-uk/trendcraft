# What it is for: turns scoped records into the course colours and the monthly and ranked series the portal's charts draw; templates show the same values as text and bars.
# What uses it: the overview, orders, products, programmes and reports modules in app/web/routes.
# What would break without it: the charts would be empty and one course could show a different colour on different pages.

from collections import Counter, defaultdict
from datetime import date

from app import queries


# Missing observations stay distinguishable from recorded zero values.
def month_start(day, offset=0):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def monthly_series(values, today, suffix=""):
    months = []
    for offset in range(-11, 1):
        month = month_start(today, offset)
        value = values.get(month)
        months.append({
            "label": month.strftime("%b"), "full": month.strftime("%B %Y"),
            "year": month.year if offset == -11 or month.month == 1 else None,
            "value": value, "text": "No data" if value is None else f"{value:,}{suffix}",
        })
    if not values:
        return None
    return {"items": months, "peak": 100 if suffix == "%" else max(1, max(values.values())),
            "period": f'{months[0]["full"]} to {months[-1]["full"]}'}


def training_series(rows, today):
    dates = [month_start(today, offset) for offset in range(-11, 1)]
    completions = {month: 0 for month in dates} if rows else {}
    completions.update({row["month"]: row["completions"] for row in rows})
    attendance = {row["month"]: row["attendance"] for row in rows if row["attendance"] is not None}
    return {"completions": monthly_series(completions, today), "attendance": monthly_series(attendance, today, "%")}


def order_series(orders, today):
    first = month_start(today, -11)
    counts = Counter(month_start(row["ordered_on"]) for row in orders if row["ordered_on"] and first <= row["ordered_on"] <= today)
    return monthly_series({month_start(today, offset): counts[month_start(today, offset)] for offset in range(-11, 1)}, today) if counts else None


def ranked_series(entries, suffix="", peak=None):
    items = [{"label": label, "value": value, "text": f"{value:,}{suffix}"} for label, value in entries]
    if not items:
        return None
    return {"items": items, "peak": peak or max(1, max(item["value"] for item in items))}


def attendance_by_role(roster):
    groups = defaultdict(list)
    for row in roster:
        if row["attendance_pct"] is not None:
            groups[row["job_title"] or "No role recorded"].append(row["attendance_pct"])
    return ranked_series(((name, (sum(values) * 2 + len(values)) // (len(values) * 2))
                          for name, values in sorted(groups.items())), "%", peak=100)


COURSE_SLOTS = 6  # --course-1 to --course-6 in tokens.css; a seventh and later course shares --course-other


def course_tokens(products):
    """Each course in the customer's catalogue gets its colour token in catalogue order (name, then reference, as
    Courses lists them), so a course has the same colour on every page that shows it."""
    return {str(product["product_id"]): f"course-{index + 1}" if index < COURSE_SLOTS else "course-other"
            for index, product in enumerate(products)}


def course_part(product_id, products_by_id, tokens):
    """The token and the name a chart shows for one course; courses past the sixth are one "Other courses" part."""
    token = tokens.get(str(product_id), "course-other")
    product = products_by_id.get(str(product_id))
    return token, (product["name"] if product and token != "course-other" else "Other courses")


def course_legend(products, tokens, present):
    """Mark and name for each course a chart shows, in catalogue order, with "Other courses" last."""
    items, other = [], False
    for product in products:
        product_id = str(product["product_id"])
        if product_id not in present:
            continue
        if tokens[product_id] == "course-other":
            other = True
        else:
            items.append({"name": product["name"], "token": tokens[product_id]})
    if other or any(product_id not in tokens for product_id in present):
        items.append({"name": "Other courses", "token": "course-other"})
    return items


def course_months(counts, today, products):
    """A twelve-month series whose every month is split by course: counts maps a month's first day to a Counter of
    product IDs. Each month's parts add up to its printed total; None when the twelve months hold nothing."""
    if not any(sum(month.values()) for month in counts.values()):
        return None
    months = [month_start(today, offset) for offset in range(-11, 1)]
    series = monthly_series({month: sum(counts.get(month, Counter()).values()) for month in months}, today)
    tokens = course_tokens(products)
    by_id = {str(product["product_id"]): product for product in products}
    order = {product_id: index for index, product_id in enumerate(by_id)}
    present = set()
    for month, item in zip(months, series["items"]):
        parts = {}
        for product_id, count in sorted(counts.get(month, Counter()).items(),
                                        key=lambda entry: (order.get(entry[0], len(order)), entry[0])):
            if not count:
                continue
            present.add(product_id)
            token, name = course_part(product_id, by_id, tokens)
            part = parts.setdefault(token, {"token": token, "name": name, "value": 0})
            part["value"] += count
        item["parts"] = list(parts.values())
    series["legend"] = course_legend(products, tokens, present)
    return series


def completions_by_course(rosters, today):
    """Completions in the last twelve months by month and course, from the programmes' own rosters."""
    first = month_start(today, -11)
    counts = {}
    for programme in rosters:
        for row in programme["roster"]:
            day = row["completed_on"]
            if row["status"] == "completed" and day and first <= day <= today:
                counts.setdefault(month_start(day), Counter())[str(programme["product_id"])] += 1
    return counts


def orders_by_course(orders, products, today):
    """Orders placed in the last twelve months by month and course. An order is counted once, under the course of its
    largest line (by amount, then catalogue order), so each month's parts add up to its number of orders."""
    first = month_start(today, -11)
    order = {str(product["product_id"]): index for index, product in enumerate(products)}
    counts = {}
    for row in orders:
        day = row["ordered_on"]
        if not day or not first <= day <= today:
            continue
        lines = [line for line in row.get("purchase_lines") or [] if line.get("product_id")]
        main = min(lines, key=lambda line: (-(line.get("quantity") or 0) * (line.get("unit_price_pence") or 0),
                                            order.get(str(line["product_id"]), len(order)))) if lines else None
        counts.setdefault(month_start(day), Counter())[str(main["product_id"]) if main else "none"] += 1
    return counts


def with_course_months(conn, page):
    """Adds what the completions chart needs to split each month by course: the catalogue (for the colours) and
    every programme's roster, read through the same customer-scoped reads as the programme page."""
    page["products"] = queries.read_products(conn)
    page["rosters"] = [programme for programme in (queries.read_programme(conn, row["programme_id"])
                                                   for row in page["programmes"]) if programme]
    return page


def training_values(page, today):
    """The completions chart split by course, and attendance by completion month."""
    training = training_series(page["training_months"], today)
    training["completions"] = course_months(completions_by_course(page["rosters"], today), today, page["products"])
    return training


def course_usage(products, bookings):
    """Booked units by course, in catalogue order, each in its course colour, measured against the largest."""
    tokens = course_tokens(products)
    items = [{"label": product["name"], "value": bookings[product["product_id"]],
              "text": f"{bookings[product['product_id']]:,}", "token": tokens[str(product["product_id"])]}
             for product in products if product["product_id"] in bookings]
    return {"items": items, "peak": max(1, max(item["value"] for item in items))} if items else None
