# Browser design checks: every page of the real portal on Chromium, WebKit and Firefox, at phone, tablet and desktop widths, light and dark.
# Run by check.sh and by hand with "pytest tests/test_design_browser.py"; it starts the real app itself (ENV=local, the local identity shim, the throwaway database from conftest.py).
# Without it sideways scroll, dead controls, layout shift, stray animation, a dark-mode flash or a broken live staff page would only be found by eye.
"""What each test proves, and what an engine cannot do:

The sweep (run once, in parallel, one browser per thread) opens every page in every engine, width and theme:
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

Then, one at a time:
- test_dark_first_paint_is_dark: with the stylesheets held back, the first painted frame is already dark.
- test_page_transitions_run_both_ways: drilling in and going back run a cross-document view transition with the
  right direction and the travelling title, for an order and for the point of contact. Firefox 142 has no
  cross-document view transitions, so it navigates plainly and is skipped.
- test_theme_and_popover_motion: the account menu shows the real "who am I" values, both identifiers whole and
  unclipped, and switching theme works.
- test_staff_see_admin_and_members_do_not.
- test_how_it_works_steps and test_how_it_works_without_javascript: Next lights a node and draws its connector at the
  600ms showcase speed, Back reverses it, and with JavaScript off every step is on the page.
- test_charts_draw_once_and_follow_the_pointer: bars grow at 600ms once seen; the readout rule follows the pointer.
- test_admin_live_updates (last, because it changes data and resets it): assigning moves a row from "Waiting for
  access" to "With access", "Simulate upstream change" and "Sync now" swap to the activity bar and bring the page up
  to date in place, a new audit row slides in at the top on its own while the page is open, and the page after a
  sync (snapshot 2) still has no clipped or shortened text.

The one allowed exception to "only transform and opacity" is the browser's own view-transition group morph
(::view-transition-group, which also interpolates the width and height of the snapshot box, not of page layout).
A line chart's stroke would be the second; Reports has no line chart, because its data has no time series.
"""

import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from playwright.sync_api import sync_playwright

from app import cli, db, identity
from tests.conftest import as_ops, connect

REPO = pathlib.Path(__file__).resolve().parent.parent
SCREENSHOTS = pathlib.Path(os.environ.get("DESIGN_SCREENSHOTS", REPO / "artifacts" / "screenshots"))
ENGINES = ("chromium", "webkit", "firefox")
WIDTHS = {390: 844, 820: 1180, 1440: 900}
THEMES = ("light", "dark")
THREADS_PER_ENGINE = 2

ALLOWED_TENANT = str(uuid.uuid4())
OTHER_TENANT = str(uuid.uuid4())
# The invented people the local identity shim plays. Staff is listed first, so it is the default identity:
# a cross-site form post carries no cookie, and must still come from staff to reach the cross-site check.
PEOPLE = {"staff": "Tamsin", "a": "Maren", "newcomer": "Kit", "outsider": "Rory"}

# Every page: who opens it, how, and the status it must answer with.
#   who: a label from PEOPLE, None for nobody (public pages), or "plain" for the second app with no shim.
PAGES = {
    "overview": ("a", "/", 200),
    "orders": ("a", "/orders", 200),
    "order-detail": ("a", "{order}", 200),
    "products": ("a", "/products", 200),
    "people": ("a", "/people", 200),
    "reports": ("a", "/reports", 200),
    "contact": ("a", "/contact", 200),
    "who-am-i": ("a", "/me", 200),
    "admin": ("staff", "/admin", 200),
    "not-assigned": ("newcomer", "/", 200),
    "refused": ("outsider", "/", 403),
    "not-found": ("a", "/no-such-page", 404),
    "cross-site": ("staff", "cross-site:/admin/simulate-change", 403),
    "privacy": (None, "/privacy", 200),
    "how-it-works": (None, "/how-it-works", 200),
    "signed-out": (None, "/signed-out", 200),
    "sign-in-problem": ("plain", "/", 401),
    "error": ("plain-signed-in", "/", 500),
}

# Installed before any page script: records every animation's keyframe properties, layout boxes at load,
# page mutations and layout-shift entries, so the checks can read them afterwards.
WATCH_PAGE = """
(() => {
  window.__animations = [];
  window.__mutations = 0;
  window.__layoutShift = 0;
  const seen = new Set();
  const ignored = new Set(['offset', 'computedOffset', 'easing', 'composite']);
  function sample() {
    for (const animation of document.getAnimations()) {
      const effect = animation.effect;
      if (!effect || !effect.getKeyframes) continue;
      const name = animation.animationName || animation.transitionProperty || animation.constructor.name;
      const pseudo = effect.pseudoElement || '';
      const properties = [...new Set(effect.getKeyframes().flatMap(frame => Object.keys(frame).filter(key => !ignored.has(key))))];
      const duration = effect.getTiming().duration;
      const target = effect.target && effect.target.className ? String(effect.target.className.baseVal ?? effect.target.className) : '';
      const key = [name, pseudo, properties.join(','), duration, target].join('|');
      if (!seen.has(key)) { seen.add(key); window.__animations.push({ name, pseudo, properties, duration, target }); }
    }
  }
  window.__sampleAnimations = sample;
  let until = performance.now() + 4000;
  window.__watchMore = ms => { until = Math.max(until, performance.now() + ms); requestAnimationFrame(loop); };
  function loop() { sample(); if (performance.now() < until) requestAnimationFrame(loop); }
  requestAnimationFrame(loop);
  addEventListener('pagereveal', event => { if (event.viewTransition) event.viewTransition.ready.then(sample, () => {}); });
  function layoutBoxes() {
    const boxes = new Map();
    for (const element of document.querySelectorAll('.page *, .sidebar *, .tabbar *')) {
      let x = 0, y = 0, node = element;
      if (!(element instanceof HTMLElement)) continue;
      while (node) { x += node.offsetLeft; y += node.offsetTop; node = node.offsetParent; }
      boxes.set(element, [x, y, element.offsetWidth, element.offsetHeight].join(','));
    }
    return boxes;
  }
  window.__layoutBoxes = layoutBoxes;
  addEventListener('load', () => { window.__layoutAtLoad = layoutBoxes(); });
  document.addEventListener('DOMContentLoaded', () => {
    new MutationObserver(records => { window.__mutations += records.length; })
      .observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
  });
  try {
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) if (!entry.hadRecentInput) window.__layoutShift += entry.value;
    }).observe({ type: 'layout-shift', buffered: true });
  } catch (error) { window.__layoutShift = null; }
  window.__clickedLink = null;
  window.__holdLinks = false;
  addEventListener('click', event => {
    if (!window.__holdLinks) return;
    const link = event.target.closest && event.target.closest('a[href]');
    if (link) { window.__clickedLink = link.getAttribute('href'); event.preventDefault(); }
  }, true);
})();
"""

SETTLED = "() => document.getAnimations().every(animation => animation.playState !== 'running')"

LAYOUT_SHIFTS = """
(() => {
  const now = window.__layoutBoxes();
  const moved = [];
  for (const [element, box] of window.__layoutAtLoad || []) {
    if (!element.isConnected) continue;
    const after = now.get(element);
    if (after === box) continue;
    // Up to 2px is allowed: Chromium on Linux settles font fallback a moment after load and nudges a box by a
    // pixel or two, which no one can see; any real jump is larger.
    const before = box.split(',').map(Number), later = String(after).split(',').map(Number);
    if (later.length !== 4 || before.some((value, i) => Math.abs(value - later[i]) > 2)) {
      moved.push((element.className || element.tagName) + ' ' + box + ' -> ' + after);
    }
  }
  return moved.slice(0, 5);
})()
"""

SIDEWAYS_OVERFLOW = """
(() => {
  const width = document.documentElement.clientWidth;
  const offenders = [];
  if (document.documentElement.scrollWidth > width) offenders.push('document ' + document.documentElement.scrollWidth + ' > ' + width);
  for (const element of document.querySelectorAll('body *')) {
    if (element.closest('[inert], .sprite, .skip-link, .visually-hidden')) continue;
    const box = element.getBoundingClientRect();
    if (box.width && box.right > width + 1) offenders.push((element.className.baseVal ?? element.className ?? element.tagName) + ' right ' + Math.round(box.right));
  }
  return offenders.slice(0, 5);
})()
"""

# The truncation guard. Text must always be shown whole: wrapped or laid out to fit, never cut. This fails on
#   - a document that scrolls sideways;
#   - any visible element holding text whose content is wider than its box (scrollWidth > clientWidth + 1), which
#     is how clipping by overflow, a fixed width or nowrap shows up, or taller than a box that clips downwards;
#   - text-overflow: ellipsis or a line clamp on any visible element holding text, whether or not it is cutting now;
#   - an ellipsis written into the text itself, which is how a value shortened on the server shows up.
# A native <select> is left out: a browser draws its closed label itself and gives no way to measure it.
CLIPPED_TEXT = """
(() => {
  const found = [];
  const root = document.documentElement;
  if (root.scrollWidth > root.clientWidth + 1) found.push('document scrolls sideways: ' + root.scrollWidth + ' > ' + root.clientWidth);
  function nameOf(element) {
    const classes = String(element.className && element.className.baseVal !== undefined ? element.className.baseVal : element.className || '');
    return element.tagName.toLowerCase() + (classes.trim() ? '.' + classes.trim().split(/\\s+/).join('.') : '');
  }
  function isShown(element) {
    const box = element.getBoundingClientRect();
    if (!box.width || !box.height) return false;
    for (let node = element; node; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    }
    return true;
  }
  for (const element of document.querySelectorAll('body *')) {
    if (!(element instanceof HTMLElement)) continue;
    // .roll is the digit roll: each digit is a strip of 0 to 9 behind a one-digit window, clipped on purpose.
    if (element.closest('[inert], [hidden], .sprite, .skip-link, .visually-hidden, template, script, style, select, .roll')) continue;
    const text = (element.textContent || '').trim();
    if (!text || !isShown(element)) continue;
    const style = getComputedStyle(element);
    const label = nameOf(element) + ' "' + text.replace(/\\s+/g, ' ').slice(0, 40) + '"';
    if (style.textOverflow === 'ellipsis') found.push('text-overflow ellipsis: ' + label);
    const clamp = style.webkitLineClamp || style.getPropertyValue('-webkit-line-clamp') || style.getPropertyValue('line-clamp');
    if (clamp && clamp !== 'none') found.push('line clamp: ' + label);
    if (element.clientWidth && element.scrollWidth > element.clientWidth + 1) {
      found.push('wider than its box (' + element.scrollWidth + ' > ' + element.clientWidth + '): ' + label);
    }
    if (['hidden', 'clip'].includes(style.overflowY) && element.clientHeight && element.scrollHeight > element.clientHeight + 1) {
      found.push('taller than its clipped box (' + element.scrollHeight + ' > ' + element.clientHeight + '): ' + label);
    }
    for (const node of element.childNodes) {
      if (node.nodeType === 3 && /\\u2026|\\.\\.\\./.test(node.textContent)) found.push('text shortened with an ellipsis: ' + label);
    }
  }
  return found.slice(0, 8);
})()
"""

LOW_CONTRAST = """
(() => {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const context = canvas.getContext('2d', { willReadFrequently: true });
  function composite(layers) {
    context.clearRect(0, 0, 1, 1);
    for (const layer of layers) { context.fillStyle = 'rgba(0,0,0,0)'; context.fillStyle = layer; context.fillRect(0, 0, 1, 1); }
    return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3);
  }
  function luminance(rgb) {
    const [r, g, b] = rgb.map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  const failures = [];
  for (const element of document.querySelectorAll('body *')) {
    const ownText = [...element.childNodes].some(node => node.nodeType === 3 && node.textContent.trim());
    if (!ownText || element.closest('[aria-hidden="true"], [inert], .sprite, .skip-link, .visually-hidden')) continue;
    const box = element.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    let hidden = false;
    for (let node = element; node; node = node.parentElement) if (getComputedStyle(node).opacity === '0') hidden = true;
    if (hidden) continue;
    const backgrounds = [getComputedStyle(document.documentElement).backgroundColor];
    const chain = [];
    for (let node = element; node && node !== document.documentElement; node = node.parentElement) chain.unshift(node);
    for (const node of chain) backgrounds.push(getComputedStyle(node).backgroundColor);
    const background = composite(backgrounds);
    const text = composite([...backgrounds, getComputedStyle(element).color]);
    const [light, dark] = [luminance(background), luminance(text)].sort((a, b) => b - a);
    const ratio = (light + 0.05) / (dark + 0.05);
    const style = getComputedStyle(element);
    const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && Number(style.fontWeight) >= 700);
    if (ratio < (large ? 3 : 4.5)) failures.push(element.textContent.trim().slice(0, 30) + ' ' + ratio.toFixed(2));
  }
  return failures.slice(0, 5);
})()
"""

CLICKABLES = """
(() => {
  const found = [];
  const candidates = new Set(document.querySelectorAll('a[href], button, [role=button], summary, [tabindex]:not([tabindex="-1"])'));
  for (const element of document.querySelectorAll('body *')) {
    const inherited = element.parentElement && getComputedStyle(element.parentElement).cursor === 'pointer';
    if (getComputedStyle(element).cursor === 'pointer' && !inherited && !element.closest('a, button')) candidates.add(element);
  }
  let index = 0;
  for (const element of candidates) {
    if (element.closest('[inert], .sprite') || element.classList.contains('skip-link')) continue;
    const box = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    if (!box.width || !box.height || style.visibility === 'hidden' || style.display === 'none') continue;
    element.setAttribute('data-click-check', String(index));
    found.push({ index, tag: element.tagName, label: (element.getAttribute('aria-label') || element.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 30),
                 href: element.getAttribute('href'), disabled: element.disabled === true,
                 small: box.height < 44 });
    index += 1;
  }
  return found;
})()
"""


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
               PORTAL_NEXT_SESSION="", PORTAL_CONTACT_OVERRIDE="", PORTAL_EXPERIMENT="", **extra_env)
    log = open(log_path, "w")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
                               "--log-level", "warning"], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            urllib.request.urlopen(url + "/static/tokens.css", timeout=1)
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
    for label in ("staff", "a", "newcomer"):
        user_id = record_user(ALLOWED_TENANT, object_ids[label])
        with connect(urls["owner"]) as conn, as_ops(conn):
            if label in ("staff", "a"):
                db.assign_user_to_customer(conn, user_id, customers["A"])
            if label == "staff":
                conn.execute("UPDATE app_users SET is_staff = true WHERE user_id = %s", [user_id])
    with connect(urls["owner"]) as conn, as_ops(conn):
        order = conn.execute("SELECT order_id FROM orders WHERE customer_id = %s ORDER BY ordered_on DESC LIMIT 1",
                             [customers["A"]]).fetchone()["order_id"]
    shim = ";".join(f"{label}={OTHER_TENANT if label == 'outsider' else ALLOWED_TENANT}:{object_ids[label]}:{name}"
                    for label, name in PEOPLE.items())
    logs = pathlib.Path(tempfile.mkdtemp(prefix="design-suite-"))
    main_server, main_url = start_app({"PORTAL_LOCAL_IDENTITY": shim}, logs / "portal.log")
    plain_server, plain_url = start_app({"PORTAL_LOCAL_IDENTITY": "", "DATABASE_URL": "dbname=no_such_portal_database"},
                                        logs / "plain.log")
    yield {"url": main_url, "plain_url": plain_url, "order": f"/orders/{order}", "object_ids": object_ids,
           "header": principal_header(ALLOWED_TENANT, str(uuid.uuid4()), "Robin")}
    for server in (main_server, plain_server):
        server.terminate()
        server.wait(timeout=10)


# ---------------------------------------------------------------------------
# Opening a page in a browser
# ---------------------------------------------------------------------------

def new_context(browser, portal, who, width, theme="light", reduced_motion="no-preference", cookies=None,
                javascript=True):
    headers = {identity.PRINCIPAL_HEADER: portal["header"]} if who == "plain-signed-in" else None
    context = browser.new_context(viewport={"width": width, "height": WIDTHS.get(width, 900)}, color_scheme=theme,
                                  reduced_motion=reduced_motion, device_scale_factor=2 if width == 390 else 1,
                                  extra_http_headers=headers, java_script_enabled=javascript)
    context.add_init_script(WATCH_PAGE)
    base = portal["plain_url"] if who in ("plain", "plain-signed-in") else portal["url"]
    jar = dict(cookies or {})
    if who in PEOPLE:
        jar[identity.LOCAL_COOKIE] = who
    if jar:
        context.add_cookies([{"name": name, "value": value, "url": base} for name, value in jar.items()])
    return context, base


def open_page(context, base, portal, path):
    """Goes to the page and returns (page, response). A cross-site page is reached by posting a form from a blank page."""
    page = context.new_page()
    if path.startswith("cross-site:"):
        page.set_content(f'<form method="post" action="{base}{path.split(":", 1)[1]}"><button>Send</button></form>')
        with page.expect_navigation() as navigation:
            page.click("button")
        return page, navigation.value
    return page, page.goto(base + path.replace("{order}", portal["order"]))


def settle(page):
    page.wait_for_timeout(150)
    page.wait_for_function(SETTLED, timeout=8000)


def watch_for_errors(page, expected_status):
    errors = []
    page.on("console", lambda message: errors.append(f"console: {message.text}") if message.type == "error" else None)
    page.on("pageerror", lambda error: errors.append(f"page error: {error}"))
    page.on("requestfailed", lambda request: errors.append(f"request failed: {request.url}"))

    def check_response(response):
        if response.request.resource_type == "document" and response.status == expected_status:
            return
        if response.status >= 400:
            errors.append(f"HTTP {response.status}: {response.url}")

    page.on("response", check_response)
    return errors


def without_expected_status_notice(errors, expected_status):
    """Browsers log the page's own error status as a console error; that one is expected."""
    if expected_status < 400:
        return errors
    return [error for error in errors
            if not (error.startswith("console:") and str(expected_status) in error and "Failed to load resource" in error)]


def disallowed_animations(animations):
    """Anything animating a property other than transform or opacity, apart from the browser's own group morph
    and a line chart's stroke."""
    return [animation for animation in animations
            if not animation["name"].startswith("-ua-view-transition-group")
            and set(animation["properties"]) - {"transform", "opacity", "strokeDashoffset", "stroke-dashoffset"}]


def answer_staff_posts(context, base):
    """The sweep never changes data: staff forms sent in the background get an empty success, and the page then
    fetches /admin itself. A plain form navigation (the cross-site page) still goes to the server."""
    def answer(route):
        if route.request.method == "POST" and route.request.resource_type in ("fetch", "xhr"):
            route.fulfill(status=204)
        else:
            route.continue_()

    context.route(f"{base}/admin/**", answer)


# ---------------------------------------------------------------------------
# The three checks the sweep runs on every combination
# ---------------------------------------------------------------------------

def check_page(browser, portal, name, engine, width, theme):
    who, path, status = PAGES[name]
    context, base = new_context(browser, portal, who, width, theme)
    try:
        page, response = open_page(context, base, portal, path)
        errors = watch_for_errors(page, status)
        problems = []
        if response.status != status:
            problems.append(f"status {response.status}, expected {status}")
        settle(page)
        page.screenshot(path=SCREENSHOTS / f"{name}-{width}-{theme}-{engine}.png", full_page=True)
        overflow = page.evaluate(SIDEWAYS_OVERFLOW)
        if overflow:
            problems.append(f"sideways scroll: {overflow}")
        clipped = page.evaluate(CLIPPED_TEXT)
        if clipped:
            problems.append(f"clipped or shortened text: {clipped}")
        errors = without_expected_status_notice(errors, status)
        if errors:
            problems.append(f"errors: {errors}")
        moved = page.evaluate(LAYOUT_SHIFTS)
        if moved:
            problems.append(f"layout moved after load: {moved}")
        shift = page.evaluate("window.__layoutShift")
        if shift is not None and shift >= 0.01:
            problems.append(f"layout-shift score {shift}")
        contrast = page.evaluate(LOW_CONTRAST)
        if contrast:
            problems.append(f"text below contrast threshold: {contrast}")
        stray = disallowed_animations(page.evaluate("window.__animations"))
        if stray:
            problems.append(f"animates more than transform and opacity: {stray}")
        if page.evaluate("document.documentElement.dataset.theme") != "system":
            problems.append("theme is not the system default")
        return problems
    finally:
        context.close()


def check_controls(browser, portal, name, engine, width):
    who, path, _status = PAGES[name]
    context, base = new_context(browser, portal, who, width)
    answer_staff_posts(context, base)
    try:
        page, _ = open_page(context, base, portal, path)
        settle(page)
        controls = page.evaluate(CLICKABLES)
        if not controls:
            return ["no controls found"]
        dead = [f"{c['label']}: smaller than 44px" for c in controls if c["small"]]
        page.evaluate("window.__holdLinks = true")
        for control in [each for each in controls if each["href"] is not None]:
            if not control["href"] or control["href"] == "#":
                dead.append(f"{control['label']}: empty link")
                continue
            page.evaluate("window.__clickedLink = null")
            clicked = click_centre(page, control["index"])
            if clicked != "reached" or page.evaluate("window.__clickedLink") != control["href"]:
                dead.append(f"{control['label']}: click did not reach the link ({clicked})")
        for control in [each for each in controls if each["href"] is None]:
            page.close()
            page, _ = open_page(context, base, portal, path)
            settle(page)
            page.evaluate(CLICKABLES)
            before_url, before_mutations = page.url, page.evaluate("window.__mutations")
            clicked = click_centre(page, control["index"])
            page.wait_for_timeout(120)
            changed = page.url != before_url or page.evaluate("window.__mutations") > before_mutations
            if control["disabled"] or clicked != "reached" or not changed:
                dead.append(f"{control['label']}: nothing happened ({clicked})")
        return dead
    finally:
        context.close()


def click_centre(page, index):
    """Scroll the control into view, confirm nothing covers its centre, then click there with the mouse."""
    selector = f"[data-click-check='{index}']"
    page.locator(selector).scroll_into_view_if_needed()
    page.evaluate("""selector => {
        const element = document.querySelector(selector);
        const box = element.getBoundingClientRect();
        const bar = document.querySelector('.tabbar');
        const barTop = bar && getComputedStyle(bar).display !== 'none' && !element.closest('.tabbar') ? bar.getBoundingClientRect().top : innerHeight;
        if (box.top + box.height / 2 > barTop - 8) window.scrollBy(0, box.top + box.height / 2 - barTop / 2);
    }""", selector)
    point = page.evaluate("""selector => {
        const element = document.querySelector(selector);
        const box = element.getBoundingClientRect();
        const x = box.left + box.width / 2, y = box.top + box.height / 2;
        const hit = document.elementFromPoint(x, y);
        return { x, y, reached: !!hit && (hit === element || element.contains(hit)), hit: hit ? String(hit.className.baseVal ?? hit.className) || hit.tagName : null };
    }""", selector)
    if not point["reached"]:
        return f"covered by {point['hit']}"
    page.mouse.click(point["x"], point["y"])
    return "reached"


# The one control on each page whose motion matters most, used under reduced motion.
MAIN_CONTROL = {"orders": "a.row", "how-it-works": "[data-journey-next]", "admin": "form[action='/admin/sync'] button",
                "overview": "a.contact"}


def check_reduced_motion(browser, portal, name, engine):
    who, path, _status = PAGES[name]
    context, base = new_context(browser, portal, who, 390, reduced_motion="reduce")
    answer_staff_posts(context, base)
    try:
        page, _ = open_page(context, base, portal, path)
        settle(page)
        if page.locator(".account-button-compact").count():
            page.locator(".account-button-compact").click()
            page.wait_for_timeout(300)
            page.keyboard.press("Escape")
        if name in MAIN_CONTROL:
            page.evaluate("window.__watchMore(3000)")
            page.locator(MAIN_CONTROL[name]).first.click()
            page.wait_for_timeout(900)
        page.evaluate("window.__sampleAnimations()")
        animations = page.evaluate("window.__animations")
        problems = []
        moving = [each for each in animations
                  if "transform" in each["properties"] or each["name"].startswith("-ua-view-transition-group")]
        if moving:
            problems.append(f"something moved: {moving[:3]}")
        too_long = [each for each in animations if (each["duration"] or 0) > 120]
        if too_long:
            problems.append(f"longer than the 120ms fade: {too_long[:3]}")
        if page.evaluate("document.querySelectorAll('.roll').length"):
            problems.append("digits rolled")
        return problems
    finally:
        context.close()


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


# ---------------------------------------------------------------------------
# One at a time
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def browsers(sweep):
    """Shared browsers for the tests below, which run after the sweep."""
    with sync_playwright() as playwright:
        launched = {}

        def browser_for(engine):
            if engine not in launched:
                launched[engine] = getattr(playwright, engine).launch()
            return launched[engine]

        yield browser_for
        for browser in launched.values():
            browser.close()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("case", ("system-dark", "cookie-dark"))
def test_dark_first_paint_is_dark(portal, browsers, engine, case):
    scheme, cookies = ("dark", None) if case == "system-dark" else ("light", {"theme": "dark"})
    context, base = new_context(browsers(engine), portal, "a", 390, scheme, cookies=cookies)
    page = context.new_page()

    def hold_stylesheets(route):
        time.sleep(1.5)
        route.continue_()

    page.route("**/*.css", hold_stylesheets)
    page.goto(base + "/", wait_until="commit")
    page.wait_for_timeout(200)
    shot = page.screenshot(timeout=5000)
    assert first_pixel_is_dark(shot), "first paint was light"
    page.wait_for_load_state("load")
    assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor"))
    context.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("engine", ENGINES)
def test_text_under_the_tab_bar_cannot_be_read(portal, browsers, engine, theme):
    """The phone tab bar floats over the page; its background must hide what scrolls under it, blur or no blur."""
    context, base = new_context(browsers(engine), portal, "a", 390, theme)
    page = context.new_page()
    page.goto(base + "/")
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    colour = page.evaluate("getComputedStyle(document.querySelector('.tabbar')).backgroundColor")
    assert alpha_of(colour) >= 0.95, f"tab bar background is see-through: {colour}"
    context.close()


def alpha_of(css_colour):
    """The opacity of a computed colour: 1 for rgb(...), the fourth number for rgba(...) or color(... / a)."""
    if "/" in css_colour:
        return float(css_colour.rsplit("/", 1)[1].strip(" )"))
    parts = css_colour.replace("rgba(", "").replace("rgb(", "").replace(")", "").split(",")
    return float(parts[3]) if len(parts) == 4 else 1.0


def first_pixel_is_dark(png_bytes):
    import struct
    import zlib
    width, height = struct.unpack(">II", png_bytes[16:24])
    data, offset = b"", 8
    while offset < len(png_bytes):
        length = struct.unpack(">I", png_bytes[offset:offset + 4])[0]
        kind = png_bytes[offset + 4:offset + 8]
        if kind == b"IDAT":
            data += png_bytes[offset + 8:offset + 8 + length]
        offset += 12 + length
    raw = zlib.decompress(data)
    channels = (len(raw) // height - 1) // width
    row = raw[1:1 + width * channels]  # first row, filter byte skipped; filter type 0 or 1 keeps pixel 0 exact
    red, green, blue = row[0], row[1], row[2]
    return (red + green + blue) / 3 < 60


def is_dark(css_colour):
    numbers = [float(part) for part in css_colour.replace("rgba(", "").replace("rgb(", "").replace(")", "").split(",")[:3]]
    return sum(numbers) / 3 < 60


@pytest.mark.parametrize("engine", ENGINES)
def test_page_transitions_run_both_ways(portal, browsers, engine):
    if engine == "firefox":
        pytest.skip("Firefox 142 has no cross-document view transitions; it navigates without motion, as designed")
    context, base = new_context(browsers(engine), portal, "a", 390)
    page = context.new_page()
    page.goto(base + "/orders")
    page.wait_for_timeout(600)
    page.locator("a.row").first.click()
    page.wait_for_url("**/orders/*")
    page.wait_for_timeout(600)
    forward = page.evaluate("window.__lastViewTransition")
    pseudos = {each["pseudo"] for each in page.evaluate("window.__animations")}
    assert forward and forward["direction"] == "forward"
    assert "::view-transition-new(page)" in pseudos and "::view-transition-group(hero-title)" in pseudos
    page.locator("a.back-link").click()
    page.wait_for_url("**/orders")
    page.wait_for_timeout(600)
    back = page.evaluate("window.__lastViewTransition")
    pseudos = {each["pseudo"] for each in page.evaluate("window.__animations")}
    assert back and back["direction"] == "back"
    assert "::view-transition-group(hero-title)" in pseudos
    assert page.evaluate("[...document.querySelectorAll('[data-vt-title]')].every(e => !e.style.viewTransitionName)")
    page.locator(".tab").first.click()
    page.wait_for_url(base + "/")
    page.wait_for_timeout(600)
    assert page.evaluate("window.__lastViewTransition")["direction"] == "swap"
    page.locator("a.contact").click()
    page.wait_for_url("**/contact")
    page.wait_for_timeout(600)
    assert page.evaluate("window.__lastViewTransition")["direction"] == "forward"
    assert "::view-transition-group(hero-title)" in {each["pseudo"] for each in page.evaluate("window.__animations")}
    page.locator("a.back-link").click()
    page.wait_for_url(base + "/")
    page.wait_for_timeout(600)
    assert page.evaluate("window.__lastViewTransition")["direction"] == "back"
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("engine", ENGINES)
def test_theme_and_popover_motion(portal, browsers, engine, width):
    context, base = new_context(browsers(engine), portal, "a", width)
    page = context.new_page()
    page.goto(base + "/")
    settle(page)
    button = ".account-button-compact" if width < 768 else ".account-button-wide"
    page.locator(button).click()
    page.wait_for_timeout(400)
    assert page.locator("#account-popover").get_attribute("inert") is None
    assert page.locator(button).get_attribute("aria-expanded") == "true"
    facts = page.locator("#account-popover").inner_text().replace("\n", " ")
    ids_shown = [each.replace("\n", "") for each in page.locator("#account-popover .id").all_inner_texts()]
    assert ids_shown == [ALLOWED_TENANT, portal["object_ids"]["a"]], "the menu must show both identifiers whole"
    assert "Larkspur & Vane Logistics" in facts and "Customer member" in facts
    assert page.evaluate(CLIPPED_TEXT) == [], "text in the open account menu is clipped or shortened"
    page.locator("[data-theme-value='dark']").click()
    page.wait_for_timeout(600)
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert "theme=dark" in page.evaluate("document.cookie")
    assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor"))
    assert page.locator("[data-theme-value='dark']").get_attribute("aria-checked") == "true"
    page.screenshot(path=SCREENSHOTS / f"popover-{width}-dark-{engine}.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert page.locator("#account-popover").get_attribute("inert") == ""
    page.reload()
    assert page.evaluate("document.documentElement.dataset.theme") == "dark", "theme choice not kept by the server"
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_staff_see_admin_and_members_do_not(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    page.goto(base + "/")
    assert page.locator(".sidebar a[href='/admin']").is_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".account-button-compact").click()
    page.wait_for_timeout(400)
    assert page.locator("#account-popover a[href='/admin']").is_visible()
    page.screenshot(path=SCREENSHOTS / f"popover-staff-390-light-{engine}.png")
    context.close()
    context, base = new_context(browsers(engine), portal, "a", 1440)
    page = context.new_page()
    page.goto(base + "/")
    assert page.locator(".sidebar a[href='/admin']").count() == 0
    assert page.goto(base + "/admin").status == 404
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_how_it_works_steps(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, None, 1440)
    page = context.new_page()
    page.goto(base + "/how-it-works")
    settle(page)
    visible = "[...document.querySelectorAll('[data-journey-step]')].filter(s => getComputedStyle(s).opacity !== '0').length"
    assert page.evaluate(visible) == 1
    assert page.locator(".journey-stop.is-lit").count() == 1
    page.evaluate("window.__watchMore(2000)")
    page.locator("[data-journey-next]").click()
    page.wait_for_timeout(800)
    assert page.locator(".journey-stop.is-lit").count() == 2
    assert page.locator("[data-journey-step='1']").get_attribute("class").find("is-current") >= 0
    drawn = [a for a in page.evaluate("window.__animations") if a["duration"] == 600]
    assert {"transform"} <= {p for a in drawn for p in a["properties"]}, "connector did not draw at 600ms"
    assert {"opacity"} <= {p for a in drawn for p in a["properties"]}, "node did not light at 600ms"
    for _ in range(3):
        page.locator("[data-journey-next]").click()
    page.wait_for_timeout(700)
    assert page.locator(".journey-stop.is-lit").count() == 5
    assert page.locator("[data-journey-next]").inner_text().strip() == "Start again"
    page.locator("[data-journey-back]").click()
    page.wait_for_timeout(700)
    assert page.locator(".journey-stop.is-lit").count() == 4
    page.keyboard.press("ArrowLeft")
    page.wait_for_timeout(700)
    assert page.locator(".journey-stop.is-lit").count() == 3
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_how_it_works_without_javascript(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, None, 390, javascript=False)
    page = context.new_page()
    page.goto(base + "/how-it-works")
    page.wait_for_timeout(500)
    steps = page.locator("[data-journey-step]")
    assert steps.count() == 5
    for index in range(5):
        assert steps.nth(index).is_visible()
        assert page.evaluate(f"getComputedStyle(document.querySelectorAll('[data-journey-step]')[{index}]).opacity") == "1"
    assert not page.locator("[data-journey-controls]").is_visible()
    page.screenshot(path=SCREENSHOTS / f"how-it-works-no-javascript-390-light-{engine}.png", full_page=True)
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_charts_draw_once_and_follow_the_pointer(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    page = context.new_page()
    page.goto(base + "/reports")
    settle(page)
    grown = [a for a in page.evaluate("window.__animations") if a["name"] in ("grow-up", "grow-right")]
    assert grown and all(a["duration"] == 600 for a in grown), "bars did not grow at 600ms"
    assert page.evaluate("document.querySelectorAll('[data-chart].is-seen').length") == 2
    plot = page.locator("[data-chart-plot]").first.bounding_box()
    page.mouse.move(plot["x"] + plot["width"] * 0.25, plot["y"] + plot["height"] / 2)
    page.wait_for_timeout(50)
    first = page.locator("[data-chart-readout]").inner_text()
    page.mouse.move(plot["x"] + plot["width"] * 0.75, plot["y"] + plot["height"] / 2)
    page.wait_for_timeout(50)
    second = page.locator("[data-chart-readout]").inner_text()
    assert first != second and "Attendance" in first and "%" in second
    rule = page.locator("[data-chart-rule]")
    assert rule.evaluate("e => getComputedStyle(e).opacity") == "1"
    assert rule.evaluate("e => e.getAnimations().length") == 0, "the rule must follow the pointer without animating"
    context.close()


@pytest.mark.parametrize("engine", ("chromium", "webkit", "firefox"))
def test_admin_live_updates(portal, browsers, urls, customers, engine):
    """Changes data, so it runs last and puts snapshot 1 back afterwards."""
    newcomer = str(uuid.uuid4())
    user_id = str(record_user(ALLOWED_TENANT, newcomer))
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    try:
        page.goto(base + "/admin")
        settle(page)
        page.evaluate("window.__watchMore(15000)")

        # Assign: the row leaves "Waiting for access" and arrives in "With access".
        row = f"[data-key='{user_id}']"
        assert page.locator(f"[data-live='pending'] > {row}").count() == 1
        page.locator(f"[data-live='pending'] > {row} select").select_option(str(customers["B"]))
        page.locator(f"[data-live='pending'] > {row} button").click()
        page.wait_for_selector(f"[data-live='members'] > {row}", timeout=5000)
        assert page.locator(f"[data-live='pending'] > {row}").count() == 0
        page.wait_for_timeout(500)
        travelled = [a for a in page.evaluate("window.__animations") if a["name"] == "transform" and "live" in a["target"]]
        assert travelled, "the assigned row did not travel to its new place"

        # Simulate, then Sync now: busy bar, then the page updates in place.
        page.locator("form[action='/admin/simulate-change'] button").click()
        page.wait_for_function("document.querySelector(\"[data-swap='sync-upstream']\").textContent.includes('2')")
        sync_button = page.locator("form[action='/admin/sync'] button")
        sync_button.click()
        assert "is-busy" in sync_button.get_attribute("class")
        page.wait_for_function("document.querySelector(\"[data-swap='sync-applied']\").textContent.includes('2')",
                               timeout=8000)
        page.wait_for_timeout(200)
        assert "is-busy" not in sync_button.get_attribute("class")
        assert page.locator("[data-live='sync-counts'] > .live-flash").count() >= 1, "changed counts did not flash"
        assert page.locator("[data-live='sync-changes'] > .live-arrive").count() >= 1, "new changes did not slide in"
        assert page.locator("[data-swap='sync-updated'].swap-in").count() == 1, "the Updated stamp was not replaced"
        assert page.locator("[data-live='audit'] > [data-key] .audit-event").first.inner_text() == "Sync"

        # The audit list fills itself: another visitor's refusal arrives at the top within a few seconds.
        refused = urllib.request.Request(portal["url"] + "/", headers={"Cookie": f"{identity.LOCAL_COOKIE}=outsider"})
        with pytest.raises(urllib.error.HTTPError) as reply:
            urllib.request.urlopen(refused)
        assert reply.value.code == 403
        page.wait_for_function("document.querySelector(\"[data-live='audit'] > [data-key]\").textContent.includes('Tenant refused')",
                               timeout=12000)
        assert "live-arrive" in page.locator("[data-live='audit'] > [data-key]").first.get_attribute("class")
        assert disallowed_animations(page.evaluate("window.__animations")) == []
        # The newest row is still sliding in when it is first seen; photograph the list at rest.
        page.wait_for_function(SETTLED, timeout=5000)
        page.screenshot(path=SCREENSHOTS / f"admin-after-sync-1440-light-{engine}.png", full_page=True)
        assert page.evaluate(CLIPPED_TEXT) == [], "text on the staff page after a sync is clipped or shortened"
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(200)
        page.screenshot(path=SCREENSHOTS / f"admin-after-sync-390-light-{engine}.png", full_page=True)
        assert page.evaluate(CLIPPED_TEXT) == [], "text on the staff page after a sync is clipped on a phone"
    finally:
        context.close()
        cli.reset(urls["owner"])
