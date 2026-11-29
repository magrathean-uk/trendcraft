# What it is for: proves the stylesheets reach the browser as one file per page type: each bundle is its source files joined in the listed order, a page links exactly one stylesheet, and the bundle is cached for a year under its fingerprint.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a reordered or missing source file would change the cascade unnoticed, or a page could go back to dozens of stylesheet requests.

import re

from app import paths
from app.web import render, stylesheets

CSS = paths.STATIC_DIR / "css"


def linked_stylesheets(html):
    return re.findall(r'<link rel="stylesheet" href="([^"]+)">', html)


def test_each_bundle_is_its_source_files_joined_in_order_and_each_page_links_one_stylesheet(client, callers):
    assert set(stylesheets.BUNDLES) == {"portal.css", "sign-in.css"}
    for name, sources in stylesheets.BUNDLES.items():
        reply = client.get(render.stylesheet_url(name))
        assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/css")
        assert reply.text == "".join((CSS / source).read_text(encoding="utf-8") for source in sources)
        assert reply.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert len(stylesheets.BUNDLES["portal.css"]) == 23 and stylesheets.BUNDLES["sign-in.css"] == ("tokens.css", "sign-in.css")
    assert linked_stylesheets(client.get("/").text) == [render.stylesheet_url("sign-in.css")]
    for path, headers in (("/", callers["A"]), ("/orders", callers["A"]), ("/faq", {}), ("/signed-out", {})):
        assert linked_stylesheets(client.get(path, headers=headers).text) == [render.stylesheet_url("portal.css")], path


def test_the_bundle_fingerprint_follows_its_content_and_only_that_fingerprint_is_cached_for_a_year(client):
    portal = render.stylesheet_url("portal.css")
    assert stylesheets.BUNDLE_VERSIONS["portal.css"] != stylesheets.BUNDLE_VERSIONS["sign-in.css"]
    assert stylesheets.BUNDLE_VERSIONS["portal.css"] == stylesheets.hashlib.sha256(
        stylesheets.build_bundle(stylesheets.BUNDLES["portal.css"]).encode("utf-8")).hexdigest()[:16]
    current = client.get(portal)
    assert client.get("/static/portal.css?v=0000000000000000").headers["cache-control"] == "public, max-age=3600"
    assert client.get("/static/portal.css").headers["cache-control"] == "public, max-age=3600"
    again = client.get(portal, headers={"If-None-Match": current.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"].endswith("immutable")
    for validator in ("W/" + current.headers["etag"], '"something-else", ' + current.headers["etag"], "*"):
        assert client.get(portal, headers={"If-None-Match": validator}).status_code == 304, validator
    assert client.get(portal, headers={"If-None-Match": '"something-else"'}).status_code == 200
    assert client.head(portal).status_code == 200
    assert client.get("/static/portal.css/").status_code == 404
    assert client.get("/static/css/base.css").status_code == 200  # the readable source files stay served
