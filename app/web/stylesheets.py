# What it is for: the one ordered list of the stylesheet source files, and the two bundles built from them when the app starts: portal.css for every signed-in and help page, sign-in.css for the sign-in page.
# What uses it: app/web/render.py (the fingerprinted bundle addresses the two page templates link), app/web/middleware.py (serves the bundles) and checks/design_lint.py (reads BUNDLES to prove every file under css/ is in one).
# What would break without it: each page would link its stylesheets one by one (23 requests on a signed-in page), or the cascade order would live in two places and drift.

import hashlib

from app.paths import STATIC_DIR

# Source files under app/static/css, in cascade order, per bundle. Keep this a plain literal: the design lint reads it
# without importing the app. tokens.css opens both bundles (the sign-in page needs the same colours and sizes); every
# other file belongs to exactly one bundle. A new stylesheet is added here and nowhere else.
BUNDLES = {
    "portal.css": (
        "tokens.css",
        "base.css",
        "interaction.css",
        "shell.css",
        "organisation-switcher.css",
        "page.css",
        "tick-boxes-and-notes.css",
        "sheet-content.css",
        "status.css",
        "registers.css",
        "rows-and-sections.css",
        "buttons.css",
        "account-menu.css",
        "live-rows.css",
        "charts.css",
        "orders.css",
        "icons-and-facts.css",
        "faq.css",
        "pointer-feedback.css",
        "reports.css",
        "programmes.css",
        "people.css",
        "motion.css",
    ),
    "sign-in.css": (
        "tokens.css",
        "sign-in.css",
    ),
}


def build_bundle(sources):
    return "".join((STATIC_DIR / "css" / name).read_text(encoding="utf-8") for name in sources)


# Built once at start-up: the text served for each bundle and its fingerprint (any change to any source file changes it).
BUNDLE_TEXT = {name: build_bundle(sources) for name, sources in BUNDLES.items()} if STATIC_DIR.is_dir() else {}
BUNDLE_VERSIONS = {name: hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] for name, text in BUNDLE_TEXT.items()}
