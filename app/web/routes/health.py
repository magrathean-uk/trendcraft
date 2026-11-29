# What it is for: the health check: 200 only when the database answers and the last sync is recent, and the short commit of the code that is actually running.
# What uses it: the platform's health probe and infra/ scripts (/healthz), and the request-flow tests.
# What would break without it: the platform could not tell a working app from a broken one, and a deploy could not confirm which commit is running.

import logging
import os
import re

from fastapi.responses import JSONResponse

from app import db
from app.paths import REPO_ROOT
from app.web.render import NO_STORE

log = logging.getLogger("portal")

HEALTHY_SYNC_AGE_SECONDS = 2 * 60 * 60


# infra/build-zip.sh writes the full commit SHA of the files it packs here, inside the zip only (git ignores it).
# It is read once, at start: the version /healthz reports then comes from the code that is actually running,
# so no app setting can make old code look new.
BUILD_COMMIT_FILE = REPO_ROOT / "build-commit.txt"


def read_build_commit(path):
    """The commit SHA in the build file; None when there is no file (local runs, tests); "unknown" when it holds no SHA."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return "unknown"
    # A damaged file must not fall back to APP_VERSION, which could then hide old code.
    return text if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", text) else "unknown"


BUILD_COMMIT = read_build_commit(BUILD_COMMIT_FILE)


def app_version():
    """The short commit the running code was built from, for /healthz: the build file's, else APP_VERSION (local runs)."""
    if BUILD_COMMIT is not None:
        return BUILD_COMMIT[:7]
    return (os.environ.get("APP_VERSION", "") or "unknown")[:7]


def healthz():
    """200 only when the database answers within 3 seconds and the last sync is under 2 hours old."""
    try:
        age = db.read_sync_age_seconds()
    except Exception as problem:  # a missing setting or a pool that cannot open is just "degraded"
        log.warning("health check could not read the database: %s", type(problem).__name__)
        age = None
    if age is None or age >= HEALTHY_SYNC_AGE_SECONDS:
        return JSONResponse({"status": "degraded"}, status_code=503, headers=NO_STORE)
    return JSONResponse({"status": "ok", "sync_age_s": age, "version": app_version()}, headers=NO_STORE)
