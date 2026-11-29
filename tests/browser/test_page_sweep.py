# What it is for: the sweep: every page of the real portal opened once in every engine, width and theme, with the layout, error, motion and first-click checks run on each.
# What uses it: pytest, through ./check.sh (the full run, not --quick) and by hand with "pytest tests/browser".
# What would break without it: sideways scroll, clipped text, dead controls, layout shift or stray animation on any page would only be found by eye.

"""The sweep (run once, in parallel, one browser per thread) opens every page in every engine, width and theme:
- test_page: no sideways scroll, no clipped or shortened text (see CLIPPED_TEXT), no console or network error, no
  layout shift after load, text contrast at least 4.5:1 (3:1 for large text), and only transform and opacity
  animate. Saves a full-page screenshot of each.
  Layout shift is measured on every engine by comparing each element's layout box (ignoring transforms) at load and
  after all arrival motion; Chromium also reports the browser's own layout-shift score, which WebKit and Firefox lack.
- test_controls_respond_to_first_click: a real pointer click at the centre of every link, button and pointer-cursor
  element reaches that element and does something (a navigation, or a change on the page). Staff form posts are
  answered by the test, so the sweep never changes the database.
- test_reduced_motion_nothing_moves: with reduced motion requested, nothing animates transform and nothing lasts
  longer than the 120ms fade, including while the account panel opens and the page's main control is used.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from playwright.sync_api import sync_playwright

from tests.browser.conftest import ENGINES, PAGES, SCREENSHOTS, THEMES, THREADS_PER_ENGINE, WIDTHS
from tests.browser.probes import check_controls, check_page, check_reduced_motion


# ---------------------------------------------------------------------------
# The sweep: every check above for every combination, run once, one browser per thread
# ---------------------------------------------------------------------------

def sweep_jobs():
    jobs = []
    for engine in ENGINES:
        for name in PAGES:
            for width in WIDTHS:
                for theme in THEMES:
                    jobs.append(("page", engine, name, width, theme))
                jobs.append(("controls", engine, name, width, None))
            jobs.append(("reduced", engine, name, 390, None))
    return jobs


def run_jobs(portal, engine, jobs, results):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch()
        try:
            for job in jobs:
                kind, _engine, name, width, theme = job
                try:
                    if kind == "page":
                        results[job] = check_page(browser, portal, name, engine, width, theme)
                    elif kind == "controls":
                        results[job] = check_controls(browser, portal, name, engine, width)
                    else:
                        results[job] = check_reduced_motion(browser, portal, name, engine)
                except Exception as problem:  # recorded against this one combination, the rest carry on
                    results[job] = [f"check crashed: {type(problem).__name__}: {problem}"[:600]]
        finally:
            browser.close()


@pytest.fixture(scope="session")
def sweep(portal):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    results = {}
    chunks = []
    for engine in ENGINES:
        mine = [job for job in sweep_jobs() if job[1] == engine]
        chunks += [(engine, mine[start::THREADS_PER_ENGINE]) for start in range(THREADS_PER_ENGINE)]
    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        for future in [pool.submit(run_jobs, portal, engine, jobs, results) for engine, jobs in chunks]:
            future.result()
    return results


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", PAGES)
def test_page(sweep, name, engine, width, theme):
    assert sweep[("page", engine, name, width, theme)] == []


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", PAGES)
def test_controls_respond_to_first_click(sweep, name, engine, width):
    assert sweep[("controls", engine, name, width, None)] == []


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", PAGES)
def test_reduced_motion_nothing_moves(sweep, name, engine):
    assert sweep[("reduced", engine, name, 390, None)] == []
