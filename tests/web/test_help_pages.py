# What it is for: proves the help pages (Point of contact, How it works, Privacy, My account) never show one customer another customer's references, programme names, course names or people, and the public pages show no customer's at all.
# What uses it: pytest, through check.sh. It reads both fixture snapshots, with and without the demo year (PORTAL_DEMO_HISTORY=1), and renders the pages from a database in each state.
# What would break without it: an example on a help page copied from the seeded data could name another customer's order, programme or learner, and the isolation tests would not notice, because the text is in a template, not a query.

import base64
import json
import os
import pathlib
import re
import uuid
from html import unescape

import pytest
from fastapi.testclient import TestClient

from app import cli, identity, owner_auth, sync
from app.main import create_app
from app.web.render import OWN_PHOTO_HEADERS
from tests.conftest import as_ops, connect

ALLOWED_TENANT = str(uuid.uuid4())
SIGNED_IN_HELP = ("/contact", "/faq", "/how-it-works", "/privacy", "/me")
PUBLIC_HELP = ("/faq", "/how-it-works", "/privacy", "/signed-out")


def records_by_customer():
    """For each customer ID: every reference, programme, course and person name and the customer's own name, from
    both snapshots, with and without the demo year."""
    found = {}
    previous = os.environ.get("PORTAL_DEMO_HISTORY")
    try:
        for demo in ("0", "1"):
            os.environ["PORTAL_DEMO_HISTORY"] = demo
            for number in sync.SNAPSHOTS:
                crm, learning = sync.load_snapshot(number)
                for account in crm["accounts"]:
                    mine = found.setdefault(account["account_id"], set())
                    mine |= {account["reference"], account["name"], account["account_manager"]["full_name"]}
                for table, fields in (
                    (crm["contacts"], ("reference", "full_name")),
                    (crm["products"], ("reference", "name")),
                    (crm["orders"], ("reference", "purchase_order")),
                    (learning["learners"], ("reference", "full_name")),
                    (learning["programmes"], ("reference", "name")),
                ):
                    for row in table:
                        found.setdefault(row["account_id"], set()).update(row[f] for f in fields if row.get(f))
    finally:
        if previous is None:
            os.environ.pop("PORTAL_DEMO_HISTORY", None)
        else:
            os.environ["PORTAL_DEMO_HISTORY"] = previous
    return found


RECORDS = records_by_customer()


def page_text(html):
    """The page as a reader meets it: tags dropped, entities decoded, white space folded."""
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


def header_for(object_id):
    claims = [{"typ": "tid", "val": ALLOWED_TENANT}, {"typ": "oid", "val": str(object_id)},
              {"typ": "given_name", "val": "Tester"}]
    principal = {"auth_typ": "aad", "name_typ": "name", "role_typ": "roles", "claims": claims}
    return {identity.PRINCIPAL_HEADER: base64.b64encode(json.dumps(principal).encode()).decode()}


@pytest.fixture(scope="module")
def client():
    previous = os.environ.get("PORTAL_ALLOWED_TENANTS")
    os.environ["PORTAL_ALLOWED_TENANTS"] = ALLOWED_TENANT
    yield TestClient(create_app(), raise_server_exceptions=False)
    if previous is None:
        os.environ.pop("PORTAL_ALLOWED_TENANTS", None)
    else:
        os.environ["PORTAL_ALLOWED_TENANTS"] = previous


@pytest.fixture(scope="module")
def members(client, urls):
    """One signed-in member of every customer, by customer ID."""
    with connect(urls["owner"]) as conn, as_ops(conn):
        customer_ids = [str(r["customer_id"]) for r in conn.execute("SELECT customer_id FROM customers")]
    made = {}
    for customer_id in customer_ids:
        object_id = uuid.uuid4()
        made[customer_id] = header_for(object_id)
        assert client.get("/me", headers=made[customer_id]).status_code == 200  # the first visit records the user
        with connect(urls["owner"]) as conn, as_ops(conn):
            conn.execute("""INSERT INTO membership (user_id, customer_id)
                            SELECT user_id, %s FROM app_users WHERE object_id = %s""", [customer_id, str(object_id)])
    return made


def leaks(text, customer_id):
    """Anything in the text that belongs to another customer and not to this one (None: any customer's)."""
    own = RECORDS.get(customer_id, set())
    others = set().union(*(found for cid, found in RECORDS.items() if cid != customer_id)) - own
    return sorted(word for word in others if word in text)


def check_help_pages(client, members):
    assert set(members) == set(RECORDS), "every customer in the fixtures has a member here"
    for customer_id, headers in members.items():
        for path in SIGNED_IN_HELP:
            reply = client.get(path, headers=headers)
            assert reply.status_code == 200, path
            assert leaks(page_text(reply.text), customer_id) == [], f"{path} for customer {customer_id}"
    for path in PUBLIC_HELP:
        reply = client.get(path)
        assert reply.status_code == 200, path
        assert leaks(page_text(reply.text), None) == [], f"public {path}"


def test_the_records_cover_every_kind_of_name():
    everything = set().union(*RECORDS.values())
    assert len(RECORDS) == 3
    assert "PN-H1001" in everything, "the demo year is included"
    assert sum(bool(re.fullmatch(r"SO-[A-Z0-9]{6}", word)) for word in everything) > 50, "with its orders"
    assert any(re.fullmatch(r"PG-[A-Z0-9]{6}", word) for word in everything), "the snapshots' references are included"


def test_help_pages_name_nothing_of_another_customer(client, members):
    check_help_pages(client, members)


def test_help_pages_name_nothing_of_another_customer_with_the_demo_year(client, members, urls):
    previous = os.environ.get("PORTAL_DEMO_HISTORY")
    os.environ["PORTAL_DEMO_HISTORY"] = "1"
    try:
        cli.reset(urls["owner"])
        check_help_pages(client, members)
    finally:
        if previous is None:
            os.environ.pop("PORTAL_DEMO_HISTORY", None)
        else:
            os.environ["PORTAL_DEMO_HISTORY"] = previous
        cli.reset(urls["owner"])


def test_the_check_would_catch_an_example_from_another_customer():
    a, b = sorted(RECORDS)[:2]
    borrowed = sorted(w for w in RECORDS[b] - RECORDS[a] if w.startswith("PG-"))[0]
    assert leaks(f"Example: {borrowed}", a) == [borrowed]
    assert leaks(f"Example: {borrowed}", None) == [borrowed]


def test_how_it_works_describes_several_memberships_and_one_working_customer(client):
    page = re.sub(r"\s+", " ", unescape(client.get("/how-it-works").text))
    assert "to one client organisation" not in page, "a person may hold more than one"
    assert "one or more client organisations" in page
    assert "one at a time" in page, "several memberships, one working customer"


def test_the_design_notes_say_where_the_switcher_needs_javascript():
    design = (pathlib.Path(__file__).resolve().parent.parent.parent / "DESIGN.md").read_text(encoding="utf-8")
    switcher = next(line for line in design.splitlines() if line.startswith("- **Organisation switcher.**"))
    assert "needs JavaScript" in switcher, "on a phone its only way in is the scripted account menu"



def test_faq_retains_existing_links_and_supports_a_configured_helpdesk(client, monkeypatch):
    monkeypatch.delenv("PORTAL_HELPDESK_EMAIL", raising=False)
    for path in ("/faq", "/how-it-works"):
        reply = client.get(path)
        assert reply.status_code == 200
        assert "<title>FAQ · TrendCraft</title>" in reply.text
        assert reply.text.count('<meta name="description"') == 1 and reply.text.count('<meta name="theme-color"') == 1
        assert 'href="mailto:?subject=TrendCraft%20help"' in reply.text
        assert "<span>Open email draft</span>" in reply.text
        assert "ready for their address" in reply.text
        for target in ("steps", "access-help", "training-link-example", "hiw-audit-section",
                       "access-sign-in", "access-assigned", "access-refused", "access-not-found", "shared-links"):
            assert f'id="{target}"' in reply.text
        assert "data-journey" not in reply.text

    monkeypatch.setenv("PORTAL_HELPDESK_EMAIL", "support@training.test")
    configured = client.get("/faq")
    assert 'href="mailto:support@training.test?subject=TrendCraft%20help"' in configured.text
    assert "<span>Email IT helpdesk</span>" in configured.text
    assert "ready for their address" not in configured.text

    monkeypatch.setenv("PORTAL_HELPDESK_EMAIL", "bad address")
    invalid = client.get("/faq")
    assert 'href="mailto:?subject=TrendCraft%20help"' in invalid.text


def test_privacy_keeps_account_and_retention_details_without_a_sample_log(client):
    reply = client.get("/privacy")
    assert reply.status_code == 200
    for target in ("stored", "not-stored", "audit-entry", "where", "photos", "cookies", "providers", "deletion"):
        assert f'id="{target}"' in reply.text
    text = page_text(reply.text)
    for statement in ("Organisation ID", "Account ID", "audit log", "email address", "IP address", "31 Dec 2026",
                      "contractor", "organisation switches", "account photo", "Cloudflare", "UK West",
                      "no analytics"):
        assert statement in text
    assert "Example" not in text
    assert "register-audit" not in reply.text


def test_privacy_matches_the_cookie_and_photo_lifetimes_the_code_sets(client):
    """The page states the password session's lifetime and how long a browser may keep the account photo; both
    must stay what the code actually sets."""
    text = page_text(client.get("/privacy").text)
    assert owner_auth.LIFETIME == 3 * 60 * 60 and "lasts three hours" in text
    assert OWN_PHOTO_HEADERS["Cache-Control"] == "private, max-age=3600" and "up to an hour" in text
    assert "max-age=31536000" in (pathlib.Path(__file__).resolve().parents[2] / "app/static/app.js").read_text() and "for a year" in text


def test_privacy_matches_what_the_password_sign_in_keeps(client):
    """The password form's attempt limiter keeps addresses in memory for its window, and a password account's IDs
    come from configuration rather than Microsoft; the page must say both."""
    text = page_text(client.get("/privacy").text)
    assert owner_auth.ATTEMPT_WINDOW == 15 * 60
    assert "uses a 15-minute window to limit sign-in attempts by IP address" in text
    assert "keeps this data in memory only" in text
    assert "for a password account, from its configuration" in text
    assert "A password account involves no Microsoft token or photo" in text
