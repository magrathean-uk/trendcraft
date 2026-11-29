# What it is for: the background timer that copies the upstream snapshots into the customer tables every 30 minutes while the web app runs (never under the tests).
# What uses it: create_app in app/main.py starts it as the app's lifespan; the sync-timer tests drive it directly.
# What would break without it: the "last updated" stamp would stop moving and customer pages would go stale until someone pressed "update now".

import logging
import sys
import threading
from contextlib import asynccontextmanager

from app import db, sync

log = logging.getLogger("portal")

SYNC_INTERVAL_SECONDS = 30 * 60


@asynccontextmanager
async def run_sync_timer_while_app_runs(_web):
    """Starts one background thread with the app (not under the tests) and stops it on shutdown."""
    stop = threading.Event()
    timer = None
    if not running_under_tests():
        timer = threading.Thread(target=sync_every_half_hour, args=(stop,), name="sync-timer", daemon=True)
        timer.start()
    yield
    stop.set()
    if timer is not None:
        timer.join(timeout=10)  # let a sync in progress finish before its connections are closed
    db.close_pool()


def running_under_tests():
    return "pytest" in sys.modules


# Seconds to wait before trying again while no sync has yet finished since the app started (a database that was
# not up yet, or another copy still running one, for instance). The last delay repeats. After the first success the timer keeps to 30 minutes.
FIRST_SYNC_RETRY_SECONDS = (5, 15, 30, 60, 120, 300)


def sync_every_half_hour(stop):
    """Sync once at start, then every 30 minutes. Until the first success a failed run is tried again after a short
    wait. The advisory lock in app/sync.py makes a second copy wait its turn."""
    failures = 0
    synced_once = False
    while True:
        wait = SYNC_INTERVAL_SECONDS
        try:
            result = sync.run_scheduled_sync()
            log.info("scheduled sync: %s", sync.summarise(result))
            # "already running" means another copy holds the lock, not that a sync has finished.
            synced_once = synced_once or result["status"] == "done"
        except Exception as problem:
            log.error("scheduled sync failed: %s", type(problem).__name__)
        if not synced_once:
            wait = FIRST_SYNC_RETRY_SECONDS[min(failures, len(FIRST_SYNC_RETRY_SECONDS) - 1)]
            failures += 1
        if stop.wait(wait):
            return
