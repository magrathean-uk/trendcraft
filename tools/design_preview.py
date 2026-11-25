# Design preview: serves the real page templates with invented data on http://127.0.0.1:8010 so the design can be judged.
# Used by people reviewing the design and by tests/test_design_browser.py, which starts its own copy on a spare port.
# Without it the screens could not be seen before the real routes and database exist; delete it once they render the same templates.
"""Run with:  python tools/design_preview.py [--port 8010]

Switch theme from the account button (Appearance). Add ?as=staff to any address for the staff variant,
?as=member to go back, ?as=signed-out to see a page with no one signed in.
/orders?empty=1 shows the empty state.
"""

import argparse
import datetime
import pathlib
import zoneinfo

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "app"
UK_TIME = zoneinfo.ZoneInfo("Europe/London")

templates = Jinja2Templates(directory=APP_DIR / "templates")
preview = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
preview.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

NAV_KEYS = {"": "overview", "orders": "orders", "products": "products", "people": "people", "reports": "reports", "admin": "admin"}

# Invented data: a fictional client firm and a fictional person. Nothing here is real.
ORDERS = [
    # id, title, reference, date, seats, pounds, status
    ("3d1f6a2e-8b4c-4f0a-9c55-1e2b7a90c4d1", "Leadership Foundations", "R7K3QX", "14/11/26", 12, 4860, "Scheduled"),
    ("9a7c2e51-3f08-4b6d-8e12-55c0d9f7a3b8", "Data Protection Essentials", "M2PW8D", "06/11/26", 18, 1710, "Awaiting PO"),
    ("c42e8f17-6a3d-4e91-b0c7-2d9f81e5a604", "Managing Difficult Conversations", "T9DH4L", "28/10/26", 8, 2240, "In Progress"),
    ("51b9d3a8-0e7f-4c26-9a41-8f3c6e2d1b75", "Excel for Operations Teams", "B4XN7R", "21/10/26", 6, 925, "In Progress"),
    ("e8f02c6d-4b19-4a73-8d5e-a1c7b39f6e20", "Health and Safety Refresher", "K8QV2M", "02/09/26", 24, 2880, "Completed"),
    ("7f3a9e14-c2d8-4b05-a6e9-3b8d0f71c5a2", "Project Management Basics", "H3LZ6W", "19/08/26", 10, 3450, "Completed"),
    ("2c6b8d40-9e15-4f7a-b3c8-6d1e0a4f9b37", "Customer Service Excellence", "P6RJ9T", "07/07/26", 15, 2175, "Completed"),
    ("a05e7c3b-1d6f-4e82-9b4a-c8f2d6e3a719", "First Aid at Work", "W2CF5N", "16/06/26", 9, 1566, "Completed"),
    ("6e4d1b9f-7a20-4c3e-8f65-0b9a2c7d4e18", "Fire Warden Training", "D7MS3K", "28/05/26", 12, 1140, "Completed"),
    ("d9a3f6c2-5e81-4b7d-a0c4-7e2b5f8d1a63", "Presentation Skills", "F5TB8Y", "14/04/26", 7, 1729, "Completed"),
    ("4b8e2a7d-6c39-4f1e-9d02-a5c3e8b6f471", "Coaching for Line Managers", "J4GX2P", "03/03/26", 5, 2325, "Completed"),
    ("f1c7a5e9-2b64-4d8a-b7f3-9e0d4c6a2b85", "Mental Health Awareness", "N9WK4V", "22/01/26", 20, 1560, "Completed"),
]
STATUS_LOOK = {
    "Scheduled": ("accent", "calendar-clock"),
    "Awaiting PO": ("warning", "clock-alert"),
    "In Progress": ("accent", "circle-play"),
    "Completed": ("success", "circle-check"),
}
BOOKING_DETAILS = {
    "R7K3QX": [("Start Date", "03/12/26"), ("Delivery", "On Site, Leeds"), ("Purchase Order", "PO-48213"), ("Booked By", "Tamsin Hale")],
}


def pounds(amount):
    return f"{amount:,}"


def order_as_row(order):
    order_id, title, reference, date_text, seats, amount, status = order
    tone, icon = STATUS_LOOK[status]
    return {
        "id": order_id, "href": f"/orders/{order_id}", "title": title, "reference": reference,
        "date_text": date_text, "quantity": str(seats), "quantity_unit": "seats", "amount": pounds(amount),
        "status": status, "tone": tone, "icon": icon,
    }


def open_orders():
    return [order for order in ORDERS if order[6] != "Completed"]


def theme_from(request):
    theme = request.cookies.get("theme", "system")
    return theme if theme in ("light", "dark", "system") else "system"


def preview_role(request):
    return request.cookies.get("preview_role", "member")


def signed_in_user(request):
    role = preview_role(request)
    if role == "signed-out":
        return None
    return {
        "first_name": "Maren",
        "customer_name": "Pellmoor Freight",
        "tenant_label": "Pellmoor Directory",
        "object_id_short": "7c1e…a04b",
        "role_label": "Staff" if role == "staff" else "Member",
        "is_staff": role == "staff",
    }


def shell_context(request, page_title, active_nav):
    return {
        "page_title": page_title,
        "theme": theme_from(request),
        "active_nav": active_nav,
        "user": signed_in_user(request),
        "environment_name": "Local",
        "app_version": "3f9a2c1",
        "sign_out_url": "/signout",
    }


def part_of_day(now):
    if now.hour < 12:
        return "morning"
    return "afternoon" if now.hour < 18 else "evening"


def overview_context(request):
    now = datetime.datetime.now(UK_TIME)
    synced = now - datetime.timedelta(minutes=12)
    spend = sum(order[5] for order in ORDERS)
    booked = sum(order[5] for order in open_orders())
    return {
        **shell_context(request, "Overview", "overview"),
        "day_part": part_of_day(now),
        "updated": {"iso": synced.isoformat(timespec="seconds"), "time_text": synced.strftime("%H:%M"), "age_text": "12 minutes ago"},
        "tiles": [
            {"label": "Learners", "value": "47", "unit": "", "prefix": "", "note": "4 cohorts", "icon": "users-round", "href": "/people"},
            {"label": "Completion", "value": "68", "unit": "%", "prefix": "", "note": "32 of 47 learners", "icon": "circle-check", "href": "/reports"},
            {"label": "Average Score", "value": "74", "unit": "%", "prefix": "", "note": "Last 90 days", "icon": "award", "href": "/reports"},
            {"label": "Attendance", "value": "91", "unit": "%", "prefix": "", "note": "Last 90 days", "icon": "user-check", "href": "/reports"},
            {"label": "Open Orders", "value": str(len(open_orders())), "unit": "", "prefix": "", "note": f"£{pounds(booked)} booked", "icon": "receipt-text", "href": "/orders"},
            {"label": "Spend in 2026", "value": pounds(spend), "unit": "", "prefix": "£", "note": f"{len(ORDERS)} orders", "icon": "pound-sterling", "href": "/orders"},
        ],
        "next_session": {"when_text": "Thu 03/12/26, 09:30", "title": "Leadership Foundations"},
        "contact": {"name": "Elin Marsh", "role": "Account Manager", "email": "elin.marsh@example.invalid", "phone": "0113 496 0721", "href": "/contact"},
    }


def orders_context(request):
    if request.query_params.get("empty") == "1":
        return {**shell_context(request, "Orders", "orders"), "summary": None, "sections": []}
    spend = sum(order[5] for order in ORDERS)
    return {
        **shell_context(request, "Orders", "orders"),
        "summary": f"{len(ORDERS)} orders · £{pounds(spend)} in 2026",
        "sections": [
            {"title": "Open", "orders": [order_as_row(order) for order in open_orders()]},
            {"title": "Completed", "orders": [order_as_row(order) for order in ORDERS if order[6] == "Completed"]},
        ],
    }


def order_detail_context(request, order):
    row = order_as_row(order)
    details = BOOKING_DETAILS.get(row["reference"], [("Delivery", "Remote"), ("Purchase Order", "PO-" + row["reference"][:5])])
    return {
        **shell_context(request, row["title"], "orders"),
        "back_href": "/orders",
        "order": {**row, "amount": f"{order[5]:,}.00", "details": [{"label": label, "value": value} for label, value in details]},
    }


def remember_role_if_asked(request, response):
    asked = request.query_params.get("as")
    if asked in ("member", "staff", "signed-out"):
        response.set_cookie("preview_role", asked, path="/", samesite="lax")
    return response


def with_role_from_query(request):
    """Let ?as=staff take effect on the same request it is asked on."""
    asked = request.query_params.get("as")
    if asked in ("member", "staff", "signed-out"):
        request.cookies["preview_role"] = asked


@preview.get("/", response_class=HTMLResponse)
def overview_page(request: Request):
    with_role_from_query(request)
    response = templates.TemplateResponse(request, "overview.html", overview_context(request))
    return remember_role_if_asked(request, response)


@preview.get("/orders", response_class=HTMLResponse)
def orders_page(request: Request):
    with_role_from_query(request)
    response = templates.TemplateResponse(request, "orders.html", orders_context(request))
    return remember_role_if_asked(request, response)


@preview.get("/orders/{order_id}", response_class=HTMLResponse)
def order_detail_page(request: Request, order_id: str):
    with_role_from_query(request)
    for order in ORDERS:
        if order[0] == order_id:
            response = templates.TemplateResponse(request, "order_detail.html", order_detail_context(request, order))
            return remember_role_if_asked(request, response)
    return not_found_page(request, "orders")


@preview.get("/signout")
def sign_out(request: Request):
    return RedirectResponse("/?as=signed-out", status_code=303)


@preview.get("/{anything:path}", response_class=HTMLResponse)
def anything_else(request: Request, anything: str):
    with_role_from_query(request)
    section = anything.strip("/").split("/")[0]
    response = not_found_page(request, NAV_KEYS.get(section))
    return remember_role_if_asked(request, response)


def not_found_page(request, active_nav):
    context = shell_context(request, "Page Not Found", active_nav)
    return templates.TemplateResponse(request, "not_found.html", context, status_code=404)


def main():
    parser = argparse.ArgumentParser(description="Serve the design preview.")
    parser.add_argument("--port", type=int, default=8010)
    arguments = parser.parse_args()
    uvicorn.run(preview, host="127.0.0.1", port=arguments.port, log_level="warning")


if __name__ == "__main__":
    main()
