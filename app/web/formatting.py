# What it is for: turns stored values into the words and numbers a page shows: dates and times in UK time, money, counts, plurals, "last synced" ages, labelled figures and status looks.
# What uses it: the shared page helpers in app/web and every route module in app/web/routes.
# What would break without it: each route would format values its own way, and the same date, price or count would read differently from page to page.

import datetime
import zoneinfo
from decimal import ROUND_HALF_UP, Decimal

from app.dates import MISSING, short_date, short_date_clock

UK_TIME = zoneinfo.ZoneInfo("Europe/London")


def describe_age(seconds):
    """"12 minutes ago" and so on, for the "last synced" lines. app.js uses the same wording as it ages."""
    if seconds is None:
        return "never"
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def pounds_text(pence):
    """Pounds without the sign, which templates draw smaller: 2,426 or 2,426.50."""
    whole, part = divmod(int(pence or 0), 100)
    return f"{whole:,}" if part == 0 else f"{whole:,}.{part:02d}"


def number_text(value):
    return MISSING if value is None else f"{int(value):,}"


def uk_time(value):
    return value.astimezone(UK_TIME)


def short_date_time(value):
    """"15 Nov 2026 14:05" in UK time: when a person was first or last seen.
    The date comes from app/dates.py, so it matches every other page."""
    return short_date_clock(uk_time(value)) if value else MISSING


def time_or_date_text(value):
    """"14:05" for today (UK time), otherwise "24 Nov 2026 14:05"."""
    local = uk_time(value)
    if local.date() == datetime.datetime.now(UK_TIME).date():
        return local.strftime("%H:%M")
    return short_date_clock(local)


def updated_values(synced_at, age_seconds):
    """When the portal last synced, "14:05" and "12 minutes ago", or None before the first sync."""
    if synced_at is None:
        return None
    return {"iso": synced_at.isoformat(timespec="seconds"), "time_text": time_or_date_text(synced_at),
            "age_text": describe_age(age_seconds)}


SYNC_OVERDUE_SECONDS = 2 * 3600  # syncs run every half hour; four missed in a row means the records may be stale


def overdue_values(stamp):
    """When the last sync is overdue, its time and age for the plain line at the top of the worksheet; otherwise None.
    Before the first sync the pages are simply empty, so that is not reported as overdue."""
    if not stamp or stamp["synced_at"] is None or (stamp["age_seconds"] or 0) <= SYNC_OVERDUE_SECONDS:
        return None
    return updated_values(stamp["synced_at"], stamp["age_seconds"])


def plural(count, one, many):
    return f"{count:,} {one if count == 1 else many}"


ORDER_LOOK = {
    # status: label, tone (the colour of its badge)
    "confirmed": ("Confirmed", "accent"),
    "delivered": ("Delivered", "accent"),
    "invoiced": ("Invoiced", "warning"),
    "paid": ("Paid", "success"),
    "cancelled": ("Cancelled", "neutral"),
}


def order_look(status):
    label, tone = ORDER_LOOK.get(status, (status.capitalize(), "neutral"))
    return {"status": label, "tone": tone}


def order_row(order):
    return {"href": f"/orders/{order['order_id']}",
            "target": f"order-{order['order_id']}",
            "title": order["reference"],
            "purchase_order": order.get("purchase_order"),
            "date_text": short_date(order["ordered_on"]),
            "amount": pounds_text(order["total_pence"]),
            "product_names": order.get("product_names", []),
            "purchase_lines": [
                {**line,
                 "quantity_label": plural(line["quantity"], "unit", "units"),
                 "unit_price": pounds_text(line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None,
                 "line_amount": pounds_text(line["quantity"] * line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None}
                for line in order.get("purchase_lines", [])
            ],
            "show_recorded_prices": order["status"] == "paid",
            **order_look(order["status"]),
            }


ENROLMENT_TONES = {"in progress": "accent", "completed": "success", "withdrawn": "neutral"}


def date_range(starts_on, ends_on):
    """"12 Jan 2026 to 18 Dec 2026": the ordinary spaces around "to" are the only places the range may break."""
    return f"{short_date(starts_on)} to {short_date(ends_on)}"


def rounded_average(values):
    """The mean of the recorded values, rounded half up like the database's round(), or None when none is recorded."""
    values = [value for value in values if value is not None]
    if not values:
        return None
    return int((Decimal(sum(values)) / len(values)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def share(part, whole):
    """part as a percentage of whole, rounded to one decimal, for chart widths."""
    return round(100 * part / whole, 1) if whole else 0


# Enrolment states as the Reports legend writes them.
COMPLETION_LABELS = {"completed": "Completed", "in progress": "In progress", "withdrawn": "Withdrawn"}


def first_upper(text):
    """Capital first letter, the rest untouched (so references such as SO-UEMPW3 keep their case)."""
    return text[:1].upper() + text[1:]


def figure(label, value, unit=None, note=None, meter=None, sign=None):
    """One figure for the strip under a page head (see figures in partials/_parts.html)."""
    return {"label": label, "value": value, "unit": unit, "note": note, "meter": meter, "sign": sign}
