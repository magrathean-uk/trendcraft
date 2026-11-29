# What it is for: proves that a failed first background sync is tried again within seconds, then settles to the half-hour rhythm once a sync has finished.
# What uses it: pytest, through ./check.sh, on every commit.
# What would break without it: after a restart before the database answers, the pages could stay empty for half an hour.
import psycopg_pool

from app import sync, sync_timer


class Waits:
    """A stand-in stop event: records each wait and says stop after a set number of them."""

    def __init__(self, stop_after):
        self.stop_after = stop_after
        self.waits = []

    def wait(self, seconds):
        self.waits.append(seconds)
        return len(self.waits) >= self.stop_after


DONE = {"status": "done"}
RUNNING = {"status": "already running"}


def run_timer(monkeypatch, outcomes):
    results = iter(outcomes)

    def scheduled():
        outcome = next(results)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(sync, "run_scheduled_sync", scheduled)
    monkeypatch.setattr(sync, "summarise", lambda result: "ok")
    stop = Waits(len(outcomes))
    sync_timer.sync_every_half_hour(stop)
    return stop.waits


def test_a_failed_first_sync_is_retried_soon_then_the_half_hour_returns(monkeypatch):
    down = psycopg_pool.PoolTimeout("down")
    waits = run_timer(monkeypatch, [down, down, down, DONE, DONE])
    assert waits == [5, 15, 30, sync_timer.SYNC_INTERVAL_SECONDS, sync_timer.SYNC_INTERVAL_SECONDS]


def test_the_retry_wait_stops_growing_and_a_later_failure_keeps_the_half_hour(monkeypatch):
    down = psycopg_pool.PoolTimeout("down")
    waits = run_timer(monkeypatch, [down] * 8 + [DONE, down])
    assert waits == [5, 15, 30, 60, 120, 300, 300, 300, sync_timer.SYNC_INTERVAL_SECONDS, sync_timer.SYNC_INTERVAL_SECONDS]


def test_another_copy_already_running_a_sync_does_not_end_the_short_retry(monkeypatch):
    waits = run_timer(monkeypatch, [RUNNING, RUNNING, DONE, RUNNING])
    assert waits == [5, 15, sync_timer.SYNC_INTERVAL_SECONDS, sync_timer.SYNC_INTERVAL_SECONDS]
