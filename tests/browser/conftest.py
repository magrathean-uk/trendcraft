# What it is for: the shared set-up for the browser design tests: the invented people, the table of pages, the real portal started twice, and the browser launcher.
# What uses it: pytest loads it before every test in tests/browser; the test files and probes.py import its tables and constants.
# What would break without it: no browser test could reach the portal or launch a browser, and PAGES, the list of every page the design checks cover, would not exist.

import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import pytest
from playwright.sync_api import sync_playwright

from app import db
from tests.conftest import as_ops, connect


REPO = pathlib.Path(__file__).resolve().parent.parent.parent
SCREENSHOTS = pathlib.Path(os.environ.get("DESIGN_SCREENSHOTS", REPO / "artifacts" / "screenshots"))
ENGINES = ("chromium", "webkit", "firefox")
WIDTHS = {390: 844, 820: 1180, 1440: 900}
THEMES = ("light", "dark")
THREADS_PER_ENGINE = 2

# Fixed rather than random: the test files import this module a second time under its package name, and both copies must name the same tenant.
ALLOWED_TENANT = str(uuid.uuid5(uuid.NAMESPACE_URL, "design-suite/allowed-tenant"))
OTHER_TENANT = str(uuid.uuid5(uuid.NAMESPACE_URL, "design-suite/other-tenant"))


# The invented people the local identity shim plays. Staff is listed first, so it is the default identity:
# a cross-site form post carries no cookie, and must still come from staff to reach the cross-site check.
PEOPLE = {"staff": "Tamsin", "staff_only": "Morgan", "a": "Maren", "newcomer": "Kit", "outsider": "Rory",
          "dual": "Ines", "contractor": "Noor", "photo_peer": "Avery"}  # dual holds customers A (granted first) and B; contractor holds A
# and B and is marked a contractor


# Every page: who opens it, how, and the status it must answer with.
#   who: a label from PEOPLE, None for nobody (public pages), or "plain" for the second app with no shim.
PAGES = {
    "overview": ("a", "/", 200),
    "orders": ("a", "/orders", 200),
    "order-detail": ("a", "{order}", 200),
    "contact-detail": ("a", "{contact}", 200),
    "learner-detail": ("a", "{learner}", 200),
    "programme-detail": ("a", "{programme}", 200),
    "course-detail": ("a", "{course}", 200),
    "products": ("a", "/products", 200),
    "people": ("a", "/people", 200),
    "reports": ("a", "/reports", 200),
    "contact": ("a", "/contact", 200),
    "who-am-i": ("a", "/me", 200),
    "overview-two-customers": ("dual", "/", 200),
    "admin": ("staff", "/admin", 200),
    "not-assigned": ("newcomer", "/", 200),
    "refused": ("outsider", "/", 403),
    "not-found": ("a", "/no-such-page", 404),
    "cross-site": ("staff", "cross-site:/admin/simulate-change", 403),
    "privacy": (None, "/privacy", 200),
    "faq": (None, "/faq", 200),
    "faq-signed-out": ("plain", "/faq", 200),
    "privacy-signed-out": ("plain", "/privacy", 200),
    "signed-out": (None, "/signed-out", 200),
    "sign-in-problem": ("plain", "/orders", 401),
    "error": ("plain-signed-in", "/", 503),  # the database cannot be reached
}


# ---------------------------------------------------------------------------
# The real app, started twice: the portal with the local identity shim, and a second copy with no shim and no
# database, which is the only way to reach the sign-in problem page and the error page from a browser.
# ---------------------------------------------------------------------------

def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_app(extra_env, log_path):
    port = free_port()
    env = dict(os.environ, ENV="local", APP_VERSION="a1b2c3d", PORTAL_ALLOWED_TENANTS=ALLOWED_TENANT,
               PORTAL_NEXT_SESSION="", PORTAL_CONTACT_OVERRIDE="", **extra_env)
    log = open(log_path, "w")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
                               "--log-level", "warning"], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            urllib.request.urlopen(url + "/static/css/tokens.css", timeout=1)
            return server, url
        except OSError:
            time.sleep(0.1)
    server.terminate()
    pytest.fail("the app did not start: " + pathlib.Path(log_path).read_text())


def principal_header(tenant_id, object_id, first_name):
    claims = [{"typ": "tid", "val": tenant_id}, {"typ": "oid", "val": object_id}, {"typ": "given_name", "val": first_name}]
    principal = {"auth_typ": "aad", "name_typ": "name", "role_typ": "roles", "claims": claims}
    return base64.b64encode(json.dumps(principal).encode()).decode()


def record_user(tenant_id, object_id):
    """The user row, as the portal makes it on a first visit."""
    with db.customer_request(uuid.UUID(tenant_id), uuid.UUID(object_id)) as (_conn, user):
        return user.user_id


@pytest.fixture(scope="session")
def portal(urls, customers):
    """Starts both apps and returns their addresses, the people and the first order of customer A."""
    object_ids = {label: str(uuid.uuid4()) for label in PEOPLE}
    for label in ("staff", "staff_only", "a", "newcomer", "dual", "contractor", "photo_peer"):
        user_id = record_user(ALLOWED_TENANT, object_ids[label])
        with connect(urls["owner"]) as conn, as_ops(conn):
            if label in ("staff", "a", "dual", "contractor", "photo_peer"):
                db.assign_user_to_customer(conn, user_id, customers["A"])
            if label in ("dual", "contractor"):
                db.assign_user_to_customer(conn, user_id, customers["B"])
            if label == "contractor":
                db.set_user_kind(conn, user_id, "contractor")
            if label in ("staff", "staff_only"):
                conn.execute("UPDATE app_users SET is_staff = true WHERE user_id = %s", [user_id])
    with connect(urls["owner"]) as conn, as_ops(conn):
        order = conn.execute("SELECT order_id FROM orders WHERE customer_id = %s ORDER BY ordered_on DESC LIMIT 1",
                             [customers["A"]]).fetchone()["order_id"]
        contact = conn.execute("SELECT person_id FROM people WHERE customer_id = %s AND kind = 'contact' ORDER BY reference LIMIT 1", [customers["A"]]).fetchone()["person_id"]
        learner = conn.execute("SELECT person_id FROM people WHERE customer_id = %s AND kind = 'learner' ORDER BY reference LIMIT 1", [customers["A"]]).fetchone()["person_id"]
        programme = conn.execute("SELECT programme_id FROM programmes WHERE customer_id = %s ORDER BY reference LIMIT 1", [customers["A"]]).fetchone()["programme_id"]
        course = conn.execute("SELECT product_id FROM products WHERE customer_id = %s ORDER BY reference LIMIT 1", [customers["A"]]).fetchone()["product_id"]
    shim = ";".join(f"{label}={OTHER_TENANT if label == 'outsider' else ALLOWED_TENANT}:{object_ids[label]}:{name}"
                    for label, name in PEOPLE.items())
    logs = pathlib.Path(tempfile.mkdtemp(prefix="design-suite-"))
    # The two account photos have different sizes so a test can tell which the browser reused.
    static = REPO / "app" / "static"
    photos = f"staff_only={static / 'favicon.png'};photo_peer={static / 'apple-touch-icon.png'}"
    main_server, main_url = start_app({"PORTAL_LOCAL_IDENTITY": shim, "PORTAL_LOCAL_PHOTOS": photos},
                                      logs / "portal.log")
    plain_server, plain_url = start_app({"PORTAL_LOCAL_IDENTITY": "", "DATABASE_URL": "dbname=no_such_portal_database"},
                                        logs / "plain.log")
    yield {"url": main_url, "plain_url": plain_url, "order": f"/orders/{order}", "object_ids": object_ids,
           "contact": f"/people/{contact}", "learner": f"/people/{learner}",
           "programme": f"/programmes/{programme}", "course": f"/products/{course}",
           "header": principal_header(ALLOWED_TENANT, str(uuid.uuid4()), "Robin")}
    for server in (main_server, plain_server):
        server.terminate()
        server.wait(timeout=10)


@pytest.fixture(scope="session")
def browsers():
    """Share browsers across the focused checks without starting the sweep."""
    with sync_playwright() as playwright:
        launched = {}

        def browser_for(engine):
            if engine not in launched:
                launched[engine] = getattr(playwright, engine).launch()
            return launched[engine]

        yield browser_for
        for browser in launched.values():
            browser.close()
