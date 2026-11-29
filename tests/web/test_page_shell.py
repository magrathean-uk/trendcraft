# What it is for: proves the shell around every page: the product name, the band without a second heading, the not-found page that tells nothing about the address, and the named side columns.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a page could lose its name, repeat a heading, or give away whether an address exists.

import re
import uuid

from tests.web.conftest import header_for, REFUSED_TENANT


def test_signed_in_shell_names_the_product_without_a_second_heading(client, callers):
    for path in ("/", "/orders", "/products", "/people", "/reports", "/me"):
        reply = client.get(path, headers=callers["A"])
        assert reply.status_code == 200
        assert '<a class="nav-item rail-brand press" href="/">' in reply.text
        assert '<a class="brand-compact press" href="/" aria-label="TrendCraft">' in reply.text
        assert "<span>TrendCraft</span></a>" in reply.text
        assert reply.text.count("<h1") == 1
        if path != "/me":
            page_head = reply.text.split("data-page-header>", 1)[1].split("</header>", 1)[0]
            assert "head-meta" not in page_head, path


def test_pages_without_the_shell_name_the_product_in_the_band(client, callers):
    outsider = header_for(REFUSED_TENANT, uuid.uuid4(), "Tester")
    for path, headers, status in (("/", callers["unassigned"], 200), ("/", outsider, 403), ("/signed-out", {}, 200),
                                  ("/privacy", {}, 200), ("/faq", {}, 200), ("/no-such-page", {}, 404)):
        reply = client.get(path, headers=headers)
        assert reply.status_code == status, path
        assert 'class="sidebar"' not in reply.text, path
        assert '<a class="band-brand press" href="/">' in reply.text, path
        assert "<span>TrendCraft</span></a>" in reply.text, path
        assert reply.text.count("<h1") == 1, path
    assert "band-brand" not in client.get("/", headers=callers["A"]).text


def test_not_found_keeps_the_signed_in_shell_and_tells_nothing_about_the_address(client, callers, customers):
    """A signed-in member keeps their rail on the not-found page, with no tab lit; the page is the same bytes for a
    missing address, a malformed ID and a staff address. Signed out, the page has no shell."""
    reference = client.get("/no-such-page", headers=callers["A"])
    assert reference.status_code == 404
    assert 'class="sidebar"' in reference.text and 'aria-current="page"' not in reference.text
    for path in ("/orders/not-an-id", f"/orders/{uuid.uuid4()}", "/admin", "/admin/audit-rows"):
        reply = client.get(path, headers=callers["A"])
        assert (reply.status_code, reply.content) == (404, reference.content), path
    assert client.get("/no-such-page", headers=callers["B"]).content != reference.content
    signed_out = client.get("/no-such-page")
    assert signed_out.status_code == 404 and 'class="sidebar"' not in signed_out.text


def test_each_side_column_is_a_named_landmark(client, callers):
    courses = re.findall(r'href="(/products/[a-f0-9-]+)"', client.get("/products", headers=callers["A"]).text)
    assert courses
    for path in ("/", "/orders", "/products", "/people", "/reports", *courses):
        page = client.get(path, headers=callers["A"])
        assert page.status_code == 200
        asides = re.findall(r"<aside [^>]*>", page.text)
        assert asides and all('aria-label="' in aside for aside in asides), (path, asides)
        assert "Practice exercise" not in page.text, path
