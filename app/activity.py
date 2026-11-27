# Turns scoped records into the monthly and labelled series used by portal charts.
# Routes use these views for counts and percentages. Templates render the same values as text and bars.
# Missing observations stay distinguishable from recorded zero values.
from collections import Counter, defaultdict
from datetime import date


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
