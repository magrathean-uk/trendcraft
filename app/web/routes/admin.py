# What it is for: the staff-only Admin page and its actions: who has access to which customer, the audit log, "simulate a change" and "update now".
# What uses it: the route table in app/main.py; every action checks staff access and the same-origin rule in app/web/gate.py first.
# What would break without it: staff could not grant access, read the audit log or run a sync, and everyone else would still get the not-found page.

import datetime
import hashlib
import json
import os

from fastapi import Form, Request
from fastapi.responses import RedirectResponse, Response

from app import db, owner_auth, queries, sync
from app.dates import MISSING, short_date
from app.web.errors import NotFound
from app.web.formatting import (
    COMPLETION_LABELS,
    figure,
    first_upper,
    number_text,
    order_look,
    plural,
    pounds_text,
    short_date_time,
    uk_time,
    updated_values,
)
from app.web.gate import (
    CROSS_SITE_FORM_REFUSED,
    STAFF_ACCESS_REFUSED,
    SWITCH_REFUSED,
    reject_control_ids,
    route_of,
    staff_caller,
    staff_form_caller,
)
from app.web.render import NO_STORE, render_page, signed_in_values

AUDIT_ROWS_SHOWN = 12


AUDIT_LOOK = {
    # event: label, icon, tone
    "refused tenant": ("Tenant refused", "shield-x", "danger"),
    "unassigned visit": ("Unassigned visit", "user-round-x", "warning"),
    "detail not found": ("Detail not found", "search-x", "accent"),
    "staff assign": ("Membership change", "user-check", "success"),
    "switch customer": ("Organisation switch", "refresh-cw", "accent"),
    "contractor mark": ("Contractor mark", "user-check", "neutral"),
    "simulate change": ("Source change", "git-compare-arrows", "accent"),
    "sync": ("Data update", "refresh-cw", "accent"),
}
AUDIT_OUTCOME_LOOK = {
    STAFF_ACCESS_REFUSED: ("Staff access refused", "shield-x", "danger"),
    CROSS_SITE_FORM_REFUSED: ("Cross-site form refused", "shield-x", "danger"),
    "no membership to remove": ("Membership unchanged", "user-round-x", "neutral"),
    "membership already held": ("Membership unchanged", "user-check", "neutral"),
    "membership removed": ("Membership removed", "user-minus", "warning"),
    SWITCH_REFUSED: ("Switch refused", "shield-x", "danger"),
    db.CONTRACTOR_OUTCOMES[True]: ("Marked as contractor", "user-plus", "accent"),
    db.CONTRACTOR_OUTCOMES[False]: ("Contractor mark cleared", "user-minus", "neutral"),
}
CLASSIFICATION_TONES = {"another customer's record": "danger", "unknown ID": "warning", "own record": "neutral"}


def audit_row_for_screen(row, customer_names):
    """One audit row as the staff page shows it, every identifier whole. Used by the page and by the live list."""
    look = AUDIT_LOOK.get(row["event"], (first_upper(row["event"]), "shield", "neutral"))
    label, icon, tone = AUDIT_OUTCOME_LOOK.get(row["outcome"], look)
    classification = row.get("classification") or ""
    at = uk_time(row["at"])
    outcome = first_upper(row["outcome"])
    if row["route"].startswith("/"):
        details = [detail("Page", row["route"])]
    else:
        details = [detail("Started by", first_upper(row["route"]))]
    if row["target_id"]:
        target = queries.uuid_text_or_none(row["target_id"])
        details.append(detail("Record ID", target, is_id=True) if target else detail("Record ID", "Not a valid ID"))
    if row["tenant_id"]:
        details.append(detail("Tenant ID", row["tenant_id"], is_id=True))
    if row["object_id"]:
        details.append(detail("Object ID", row["object_id"], is_id=True))
    if row["customer_id"]:
        name = customer_names.get(row["customer_id"])
        details.append(detail("Customer", name) if name else detail("Customer ID", row["customer_id"], is_id=True))
    return {"key": str(row["audit_id"]), "event": label, "icon": icon, "tone": tone,
            # An outcome that only repeats the event's name is left out.
            "outcome": "" if outcome.lower() == label.lower() else outcome,
            "time_text": at.strftime("%H:%M"), "date_text": short_date(at), "details": details,
            "classification": first_upper(classification),
            "classification_tone": CLASSIFICATION_TONES.get(classification, "neutral")}


def detail(label, value, is_id=False):
    """One labelled fact on an audit row. is_id marks an identifier, which the page sets in the identifier style."""
    return {"label": label, "value": str(value), "is_id": is_id}


def verified_account_names():
    """Read display names from private configuration, keyed by the exact tenant and account IDs."""
    try:
        values = json.loads(os.environ.get("PORTAL_VERIFIED_ACCOUNT_NAMES", "{}"))
    except (ValueError, TypeError):
        return {}
    if not isinstance(values, dict):
        return {}
    names = {}
    for key, name in values.items():
        parts = key.split(":")
        if (len(parts) != 2 or any(queries.uuid_text_or_none(part) != part for part in parts)
                or not isinstance(name, str) or not name.strip() or len(name) > 100
                or not all(character.isprintable() for character in name)):
            continue
        names[key] = name.strip()
    return names


def user_row(row, customers=(), password_accounts=(), own_id=None, own_name=None, verified_names=None):
    """Build one staff-facing account with its display name and customer membership choices."""
    held = set(row["customer_ids"] or [])
    names = list(row["customer_names"] or [])
    password = next((a for a in password_accounts if (str(row["tenant_id"]), str(row["object_id"])) == (str(a["tenant_id"]), str(a["object_id"]))), None)
    if verified_names is None:
        verified_names = verified_account_names()
    verified_name = verified_names.get(f'{row["tenant_id"]}:{row["object_id"]}')
    name = ((own_name if str(row["user_id"]) == str(own_id) else None)
            or row.get("display_name") or (password and password["display_name"]) or verified_name)
    role = " · ".join(filter(None, ["Staff" if row["is_staff"] else "", "Contractor" if row["kind"] == "contractor" else ""])) or "Member"
    return {"identity_method": "Password" if password else "Microsoft or other sign-in", "role": role,
            "disabled": bool(row.get("disabled_at")), "is_self": str(row["user_id"]) == str(own_id),
            "key": str(row["user_id"]), "user_id": str(row["user_id"]), "object_id": str(row["object_id"]),
            "name": name or "Unverified account", "name_verified": bool(name),
            "reference": "Account " + str(row["object_id"]).split("-", 1)[0],
            "tenant_id": str(row["tenant_id"]), "first_seen": short_date_time(row["first_seen"]),
            "last_seen": short_date_time(row["last_seen"]), "customer": ", ".join(names),
            "access": [{"id": str(c["customer_id"]), "name": c["name"], "held": c["customer_id"] in held}
                       for c in customers],
            "is_staff": row["is_staff"], "is_contractor": row["kind"] == "contractor"}


def sync_values(report):
    """The sync card: snapshots, the stamp, per-table counts and the list of changes from the last sync."""
    changes_word = {"inserted": "new", "updated": "changed", "deleted": "removed"}
    counts = []
    for table, count in sorted((report["counts"] or {}).items()):
        parts = [f"{count[kind]:,}\u00a0{word}" for kind, word in changes_word.items() if count.get(kind)]
        counts.append({"key": table, "label": first_upper(table.replace("_", " ")),
                       "total": number_text(count.get("total")),
                       "changes_text": ", ".join(parts), "changed": bool(parts)})  # breaks only after a comma
    age = None
    if report["synced_at"] is not None:
        age = int((datetime.datetime.now(datetime.timezone.utc) - report["synced_at"]).total_seconds())
    pending = report["upstream_snapshot"] != report["applied_snapshot"]
    # The list of changes keeps at most sync.LONGEST_DIFF_KEPT records; the total comes from the per-table counts.
    changed_total = sum(count.get(kind) or 0 for count in (report["counts"] or {}).values() for kind in changes_word)
    return {"upstream": f"version {report['upstream_snapshot']}",
            "applied": f"version {report['applied_snapshot']}" if report["applied_snapshot"] else "nothing yet",
            "pending": pending, "updated": updated_values(report["synced_at"], age), "counts": counts,
            "changed_total": changed_total,
            # Entries from before records were grouped were plain text; the next sync replaces them.
            "changes": [change_for_screen(entry) for entry in (report["diff"] or []) if isinstance(entry, dict)]}


def change_for_screen(entry):
    """One record from the sync's list of changes: its name, and each changed field with old and new values apart."""
    kind, table = entry["kind"], entry["table"]
    fields = [{"label": FIELD_LABELS.get(f["field"], first_upper(f["field"].replace("_", " "))),
               "old": change_value(table, f["field"], f["old"]), "new": change_value(table, f["field"], f["new"])}
              for f in entry.get("fields", [])]
    return {"key": f"{kind} {entry['record']}", "kind": kind, "subject": entry["record"],
            "detail": {"new": "Added", "removed": "Removed"}.get(kind, ""), "fields": fields}


FIELD_LABELS = {
    "completed_on": "Completed on", "attendance_pct": "Attendance", "purchase_order": "Purchase order",
    "ordered_on": "Ordered", "starts_on": "Starts", "ends_on": "Ends", "job_title": "Job title", "full_name": "Name",
    "price_pence": "Price", "unit_price_pence": "Unit price", "client_since": "Client since",
}


def change_value(table, field, text):
    """A value from the list of changes as the other pages show it: nothing as the missing sign, statuses with the labels
    Orders and Reports use, pounds with the sign, ISO dates as "15 Nov 2026"."""
    if text in (None, "", "None"):
        return MISSING
    if field == "status" and table == "orders":
        return order_look(text)["status"]
    if field == "status":
        return COMPLETION_LABELS.get(text, first_upper(text))
    if field.endswith("_pence") and text.isdigit():
        return "£" + pounds_text(int(text))
    if field.endswith("_pct"):
        return f"{text}%"
    try:
        return short_date(datetime.date.fromisoformat(text))
    except ValueError:
        return text


def admin_values(users, customers, audit, report):
    names = {row["customer_id"]: row["name"] for row in customers}
    verified_names = verified_account_names()
    return {"pending": [user_row(row, verified_names=verified_names) for row in users if not row["customer_ids"]],
            "members": [user_row(row, customers, verified_names=verified_names) for row in users if row["customer_ids"]],
            "customers": [{"id": str(row["customer_id"]), "name": row["name"]} for row in customers],
            "audit": [audit_row_for_screen(row, names) for row in audit[:AUDIT_ROWS_SHOWN]],
            "audit_limit": AUDIT_ROWS_SHOWN,
            "sync": sync_values(report)}


def password_accounts():
    return (owner_auth.config() or {}).get("accounts", ())


def admin_page(request: Request):
    caller, user = staff_caller(request)
    with db.staff_transaction(user, web_request=True) as conn:
        users = queries.read_users_for_staff(conn)
        customers = queries.read_customers_for_staff(conn)
    own_customer = next((row for row in customers if row["customer_id"] == user.customer_id), None)
    accounts = password_accounts()
    verified_names = verified_account_names()
    people = [user_row(row, customers, accounts, user.user_id, caller.display_name, verified_names) for row in users]
    return render_page(request, "pages/admin.html", **signed_in_values(caller, user, own_customer, "admin", "Admin"), users=people)


def admin_user_page(request: Request, user_id: str):
    caller, user = staff_caller(request)
    user_id = queries.uuid_text_or_none(user_id)
    with db.staff_transaction(user, web_request=True) as conn:
        users = queries.read_users_for_staff(conn)
        customers = queries.read_customers_for_staff(conn)
    row = next((row for row in users if str(row["user_id"]) == user_id), None)
    if row is None:
        raise NotFound()
    own_customer = next((row for row in customers if row["customer_id"] == user.customer_id), None)
    person = user_row(row, customers, password_accounts(), user.user_id, caller.display_name)
    return render_page(request, "pages/admin_user.html", **signed_in_values(caller, user, own_customer, "admin", person["name"]), person=person)


def set_account_state(request: Request, user_id: str = Form(""), disabled: str = Form(""), confirm: str = Form("")):
    reject_control_ids(user_id, disabled, confirm)
    caller, staff = staff_form_caller(request)
    user_id = queries.uuid_text_or_none(user_id)
    if not user_id or disabled not in ("true", "false") or confirm != "yes" or (disabled == "true" and user_id == str(staff.user_id)):
        raise NotFound()
    with db.staff_transaction(staff, web_request=True) as conn:
        # Lock both accounts in a consistent order so two staff cannot disable each other concurrently.
        rows = conn.execute(
            """SELECT user_id, is_staff, disabled_at FROM app_users
               WHERE user_id IN (%s, %s) ORDER BY user_id FOR UPDATE""",
            (staff.user_id, user_id),
        ).fetchall()
        locked = {str(row["user_id"]): row for row in rows}
        actor = locked.get(str(staff.user_id))
        if not actor or not actor["is_staff"] or actor["disabled_at"] is not None or user_id not in locked:
            raise NotFound()
        changed = db.set_user_disabled(conn, user_id, disabled == "true")
        if changed:
            db.insert_audit(conn, "account state", "account disabled" if disabled == "true" else "account enabled",
                            route_of(request), caller.tenant_id, caller.object_id, None, user_id)
    return RedirectResponse(f"/admin/users/{user_id}", status_code=303, headers=NO_STORE)


def operations_page(request: Request):
    caller, user = staff_caller(request)
    with db.staff_transaction(user, web_request=True) as conn:
        users = queries.read_users_for_staff(conn)
        customers = queries.read_customers_for_staff(conn)
        audit = db.read_audit_for_staff(conn)
        report = sync.read_sync_report_for_staff(conn)
    own_customer = next((row for row in customers if row["customer_id"] == user.customer_id), None)
    values = admin_values(users, customers, audit, report)
    figures = [
        figure("Customers", number_text(len(customers)), note="Client organisations in the portal"),
        {**figure("With access", number_text(len(values["members"])), note=members_note(values["members"])), "swap": "figure-members"},
        {**figure("Waiting", number_text(len(values["pending"])), note="Signed in, not yet assigned"), "swap": "figure-pending"},
        {**figure("Changed", number_text(values["sync"]["changed_total"]), ), "swap": "figure-changes"},
    ]
    return render_page(request, "pages/operations.html", **signed_in_values(caller, user, own_customer, "admin", "Operations"),
                       figures=figures,
                       **values)


def members_note(members):
    """The With access figure's note: how many of them are contractors, when any are."""
    contractors = sum(1 for person in members if person["is_contractor"])
    if not contractors:
        return "Linked to one or more customers"
    return "Including " + plural(contractors, "contractor", "contractors")


def audit_rows(request: Request):
    """Staff only: the newest audit rows as JSON, for the admin page to poll. Answers 304 when nothing changed."""
    _caller, user = staff_caller(request)
    with db.staff_transaction(user, web_request=True) as conn:
        audit = db.read_audit_for_staff(conn)
        names = {row["customer_id"]: row["name"] for row in queries.read_customers_for_staff(conn)}
    rows = [audit_row_for_screen(row, names) for row in audit[:AUDIT_ROWS_SHOWN]]
    body = json.dumps(rows, separators=(",", ":"))
    etag = '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"'
    headers = dict(NO_STORE, ETag=etag)
    if request.headers.get("if-none-match", "") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def assign_user(request: Request, user_id: str = Form(""), customer_id: str = Form("")):
    """Staff: give a person access to one more customer (from the waiting list, the first one). The grant and its
    audit row commit together."""
    reject_control_ids(user_id, customer_id)
    caller, staff = staff_form_caller(request)
    user_id, customer_id = queries.uuid_text_or_none(user_id), queries.uuid_text_or_none(customer_id)
    with db.staff_transaction(staff, web_request=True) as conn:
        if not (user_id and customer_id and queries.user_exists_for_staff(conn, user_id)
                and queries.customer_exists_for_staff(conn, customer_id)):
            raise NotFound()
        granted = db.assign_user_to_customer(conn, user_id, customer_id)
        db.insert_audit(conn, "staff assign", "membership assigned" if granted else "membership already held",
                        route_of(request), caller.tenant_id, caller.object_id, customer_id, user_id)
    return RedirectResponse("/admin", status_code=303, headers=NO_STORE)


def set_access(request: Request, user_id: str = Form(""), customer_id: list[str] = Form([]), kind: str = Form("member"), return_to_user: str = Form("")):
    """Staff: make a person's memberships exactly the ticked customers, and mark them a contractor when the
    Contractor box is ticked (an unticked box sends nothing, which reads as a member). Each grant, each removal
    and a change of the mark is its own audit row, committed in the same transaction as the change; an unknown
    person, customer or kind changes nothing and gets the not-found page. The person's user row is locked for the
    whole save (db.lock_user). The mark grants nothing: the ticked customers alone decide what the person sees."""
    reject_control_ids(user_id, kind, *customer_id)
    caller, staff = staff_form_caller(request)
    user_id = queries.uuid_text_or_none(user_id)
    wanted = [queries.uuid_text_or_none(value) for value in customer_id]
    with db.staff_transaction(staff, web_request=True) as conn:
        if not (user_id and kind in db.USER_KINDS and queries.user_exists_for_staff(conn, user_id) and all(wanted)
                and all(queries.customer_exists_for_staff(conn, value) for value in wanted)):
            raise NotFound()
        granted, removed = db.set_user_access(conn, user_id, wanted)
        marked = db.set_user_kind(conn, user_id, kind)
        for gained in granted:
            db.insert_audit(conn, "staff assign", "membership assigned", route_of(request),
                            caller.tenant_id, caller.object_id, gained, user_id)
        for lost in removed:
            db.insert_audit(conn, "staff assign", "membership removed", route_of(request),
                            caller.tenant_id, caller.object_id, lost, user_id)
        if marked:
            db.insert_audit(conn, "contractor mark", db.CONTRACTOR_OUTCOMES[kind == "contractor"], route_of(request),
                            caller.tenant_id, caller.object_id, None, user_id)
    destination = f"/admin/users/{user_id}" if return_to_user == "yes" else "/admin"
    return RedirectResponse(destination, status_code=303, headers=NO_STORE)


def simulate_change(request: Request):
    """Staff: the upstream systems move to snapshot 2. Nothing changes on screen until a sync."""
    _caller, staff = staff_form_caller(request)
    sync.simulate_upstream_change(staff, route_of(request))
    return RedirectResponse("/admin/operations", status_code=303, headers=NO_STORE)


def sync_now(request: Request):
    """Staff: apply the current upstream snapshot now."""
    _caller, staff = staff_form_caller(request)
    sync.sync_now(staff, route_of(request))
    return RedirectResponse("/admin/operations", status_code=303, headers=NO_STORE)
