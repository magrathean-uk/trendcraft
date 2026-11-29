# What it is for: open every portal page across a representative set of browsers, widths and themes and check layout, errors, motion and first clicks.
# What uses it: pytest, through ./check.sh (the full run, not --quick) and by hand with "pytest tests/browser".
# What would break without it: sideways scroll, clipped text, dead controls, layout shift or stray animation on any page would only be found by eye.

"""Each selected sweep case runs once, in parallel, with one browser per thread:
- Page: no sideways scroll, no clipped or shortened text (see CLIPPED_TEXT), no console or network error, no
  layout shift after load, text contrast at least 4.5:1 (3:1 for large text), and only transform and opacity
  animate. Saves a full-page screenshot of each.
  Layout shift is measured on every engine by comparing each element's layout box (ignoring transforms) at load and
  after all arrival motion; Chromium also reports the browser's own layout-shift score, which WebKit and Firefox lack.
- Controls: a real pointer click at the centre of every link, button and pointer-cursor
  element reaches that element and does something (a navigation, or a change on the page). Staff form posts are
  answered by the test, so the sweep never changes the database.
- Reduced motion: with reduced motion requested, nothing animates transform and nothing lasts
  longer than the 120ms fade, including while the account panel opens and the page's main control is used.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from playwright.sync_api import sync_playwright

from tests.browser.conftest import ENGINES, PAGES, SCREENSHOTS, THREADS_PER_ENGINE
from tests.browser.probes import check_controls, check_page, check_reduced_motion


# Every engine sees both themes, and every width is checked in both themes.
PAGE_CASES = (
    ("chromium", 390, "light"), ("chromium", 1440, "dark"),
    ("webkit", 390, "dark"), ("webkit", 820, "light"),
    ("firefox", 390, "light"), ("firefox", 820, "dark"), ("firefox", 1440, "light"),
)
CONTROL_CASES = (
    ("chromium", 390), ("chromium", 1440), ("webkit", 820),
    ("firefox", 390), ("firefox", 1440),
)


def sweep_jobs():
    for name in PAGES:
        for engine, width, theme in PAGE_CASES:
            yield pytest.param(("page", engine, name, width, theme), id=f"page-{name}-{engine}-{width}-{theme}")
        for engine, width in CONTROL_CASES:
            yield pytest.param(("controls", engine, name, width, None), id=f"controls-{name}-{engine}-{width}")
        for engine in ENGINES:
            yield pytest.param(("reduced", engine, name, 390, None), id=f"reduced-{name}-{engine}")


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
def sweep(portal, request):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    results = {}
    selected = [item.callspec.params["job"] for item in request.session.items if item.module.__name__ == __name__]
    chunks = []
    for engine in ENGINES:
        engine_jobs = [job for job in selected if job[1] == engine]
        for start in range(min(THREADS_PER_ENGINE, len(engine_jobs))):
            chunks.append((engine, engine_jobs[start::THREADS_PER_ENGINE]))
    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        for future in [pool.submit(run_jobs, portal, engine, jobs, results) for engine, jobs in chunks]:
            future.result()
    return results


@pytest.mark.parametrize("job", sweep_jobs())
def test_page_sweep(sweep, job):
    assert sweep[job] == []
