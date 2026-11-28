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
- test_first_paint_follows_the_stored_theme: with the stylesheets held back, a stored dark choice paints dark at
  once, and with nothing stored the page is light even when the system is dark.
- test_theme_control_switches_and_is_remembered: the Dark mode setting in My account is remembered.
- test_skeleton_holds_every_page_on_one_grid and test_narrow_skeleton_stacks_the_same_zones: the ruled sheet holds
  (outer lines and column divider at one x on every page and reaching the foot, figures ending on the band's edge,
  heading lines level, text 24px inside its line, the twelve-month chart in one row);
  test_small_capitals_are_readable: the small-capital labels reach 4.5:1 in both themes.
- test_page_transitions_run_both_ways: tab switches, record links and Back use the same cross-document fade.
  Firefox 142 has no cross-document view transitions, so it navigates plainly and is skipped.
- test_account_menu: the account menu and account page support keyboard navigation and keep identifiers private.
- test_staff_see_admin_and_members_do_not.
- test_contractor_word: a contractor holding two customers reads "Contractor" on the line under their name in the
  account menu and on My account, a member does not, and staff see the plain word and a ticked Contractor box beside
  that person's two ticked customers on Admin, every identifier whole on one line (three engines at 1440px).
- test_organisation_switcher: a person with two customers switches from the rail with the keyboard alone (three
  engines at 1440px, with and without JavaScript) and from the phone's account menu (three engines at 390px); the
  switcher sits above the account button at the account button's height, the current
  current organisation is bold, Escape closes it, and after the switch the organisation picker and
  the records are the other customer's, with nothing of the first left on the page. One customer: no switcher.
- test_faq: the FAQ is readable with and without JavaScript and retains help for accessing a shared link.
- test_every_choice_is_a_square_tick_box: each checkbox is square, inside a 44px label, and the exercise shows one
  selected answer at a time (three engines).
- test_charts_draw_once: stacked bars and meters grow at 600ms once seen.
- test_course_colours_reach_three_to_one: every course colour reaches 3:1 on the worksheet in both themes.
- test_a_year_of_records_holds_its_shape (its own app on a database reset with PORTAL_DEMO_HISTORY=1, Chromium at
  1440 and 390px): no sideways scroll, twelve-month charts in one row, money never wraps, side and main heading
  lines level, each stacked bar's parts add up to its printed total, one colour per course on every page.
- test_people_with_a_year_of_records (the same app, 1440 and 390px): no sideways scroll, learners grouped by role in
  alphabetical order, column labels on one line, every row one height whatever its Latest cell holds, and live search
  hides a role group whose rows all drop out.
- test_point_of_contact_returns_to_the_learner: from a learner's Point of contact (direct, or through Reports'
  in-progress and completed rosters) to the contact page and back by its back link and by browser Back, the learner
  page returns at #provider-contact with the link on screen and focused (three engines at 390px with JavaScript,
  Chromium at 320px without).
- test_admin_live_updates (last, because it changes data and resets it): assigning moves a row from "Waiting for
  access" to "With access", "Simulate a change" and "Update now" swap to the activity bar and bring the page up
  to date in place (the side panel's sync time with them), a new audit row slides in at the top
  on its own while the page is open, and the page after a sync (snapshot 2) still has no clipped or shortened text.

Browser-managed view-transition groups can interpolate their snapshot geometry. The short native Support details
fold can interpolate its own block size. Other interface motion stays on transform and opacity. The checker
also allows a line chart's stroke.
"""

import base64
import json
import os
import pathlib
import re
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
from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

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
PEOPLE = {"staff": "Tamsin", "staff_only": "Morgan", "a": "Maren", "newcomer": "Kit", "outsider": "Rory",
          "dual": "Ines", "contractor": "Noor"}  # dual holds customers A (granted first) and B; contractor holds A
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
    "signed-out": (None, "/signed-out", 200),
    "sign-in-problem": ("plain", "/orders", 401),
    "error": ("plain-signed-in", "/", 503),  # the database cannot be reached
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
  let pendingTransition = null;
  addEventListener('pagereveal', event => {
    const transition = event.viewTransition;
    pendingTransition = transition;
    window.__viewTransitionPending = Boolean(transition);
    if (transition) {
      // A restored page may have exhausted its initial sampling window. Start it again for this transition.
      window.__watchMore(1500);
      transition.ready.then(sample, () => {});
      const settled = () => {
        if (pendingTransition === transition) window.__viewTransitionPending = false;
      };
      transition.finished.then(settled, settled);
    }
  });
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

SETTLED = "() => !window.__viewTransitionPending && document.getAnimations().every(animation => animation.playState !== 'running')"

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

MISSING_ICON_DRAWINGS = """
() => [...document.querySelectorAll('svg.icon > use')].flatMap(use => {
  const source = use.getAttribute('href');
  if (!source || !document.getElementById(source.slice(1))) return [source || '(missing href)'];
  const icon = use.ownerSVGElement;
  if (!icon?.getClientRects().length) return [];
  const box = use.getBBox();
  return box.width && box.height ? [] : [source];
})
"""

HOVER_SURFACE = """
element => [element, element.parentElement].flatMap(node => [null, '::before', '::after'].map(part => {
  const style = getComputedStyle(node, part);
  return [style.backgroundColor, style.backgroundImage, style.boxShadow, style.opacity];
}))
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
      // Some responsive labels are visually hidden only where the heading row already supplies them.
      if (style.position === 'absolute' && style.clipPath === 'inset(50%)' && node.clientWidth <= 1 && node.clientHeight <= 1) return false;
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
  const compactRail = matchMedia('(hover: hover) and (pointer: fine)').matches && !matchMedia('(any-pointer: coarse)').matches;
  const found = [];
  const candidates = new Set(document.querySelectorAll('a[href], button, [role=button], summary, [tabindex]:not([tabindex="-1"])'));
  for (const element of document.querySelectorAll('body *')) {
    const inherited = element.parentElement && getComputedStyle(element.parentElement).cursor === 'pointer';
    if (getComputedStyle(element).cursor === 'pointer' && !inherited && !element.closest('a, button')) candidates.add(element);
  }
  let index = 0;
  for (const element of candidates) {
    if (element.closest('[inert], .sprite') || element.classList.contains('skip-link')) continue;
    // Closed details can report a box for their hidden content. Only their summary is clickable.
    if (element.closest('details:not([open]) > :not(summary)')) continue;
    const box = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    if (!box.width || !box.height || style.visibility === 'hidden' || style.display === 'none') continue;
    element.setAttribute('data-click-check', String(index));
    // The rail's rows (nav items, the organisation switcher, the account button) are 36px for a fine
    // pointer, 44px for touch.
    const minimumHeight = compactRail && element.matches('.sidebar :is(.nav-item, .theme-button, .org-button, .org-option, .account-button-wide)') ? 36 : 44;
    found.push({ index, tag: element.tagName, label: (element.getAttribute('aria-label') || element.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 30),
                 href: element.getAttribute('href'), disabled: element.disabled === true,
                 minimumHeight, small: box.height < minimumHeight });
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
               PORTAL_NEXT_SESSION="", PORTAL_CONTACT_OVERRIDE="", **extra_env)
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
    for label in ("staff", "staff_only", "a", "newcomer", "dual", "contractor"):
        user_id = record_user(ALLOWED_TENANT, object_ids[label])
        with connect(urls["owner"]) as conn, as_ops(conn):
            if label in ("staff", "a", "dual", "contractor"):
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
    main_server, main_url = start_app({"PORTAL_LOCAL_IDENTITY": shim}, logs / "portal.log")
    plain_server, plain_url = start_app({"PORTAL_LOCAL_IDENTITY": "", "DATABASE_URL": "dbname=no_such_portal_database"},
                                        logs / "plain.log")
    yield {"url": main_url, "plain_url": plain_url, "order": f"/orders/{order}", "object_ids": object_ids,
           "contact": f"/people/{contact}", "learner": f"/people/{learner}",
           "programme": f"/programmes/{programme}", "course": f"/products/{course}",
           "header": principal_header(ALLOWED_TENANT, str(uuid.uuid4()), "Robin")}
    for server in (main_server, plain_server):
        server.terminate()
        server.wait(timeout=10)


# ---------------------------------------------------------------------------
# Opening a page in a browser
# ---------------------------------------------------------------------------

def new_context(browser, portal, who, width, theme="light", reduced_motion="no-preference", cookies=None,
                javascript=True, bypass_csp=False):
    headers = {identity.PRINCIPAL_HEADER: portal["header"]} if who == "plain-signed-in" else None
    context = browser.new_context(viewport={"width": width, "height": WIDTHS.get(width, 900)}, color_scheme=theme,
                                  reduced_motion=reduced_motion, device_scale_factor=2 if width == 390 else 1,
                                  extra_http_headers=headers, java_script_enabled=javascript,
                                  bypass_csp=bypass_csp)
    context.add_init_script(WATCH_PAGE)
    base = portal["plain_url"] if who in ("plain", "plain-signed-in") else portal["url"]
    # The theme is the person's stored choice (light when none is stored), read by the server from this cookie.
    jar = {"theme": theme} if theme in ("light", "dark") else {}
    jar.update(cookies or {})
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
    for key in ("order", "contact", "learner", "programme", "course"):
        path = path.replace("{" + key + "}", portal[key])
    return page, page.goto(base + path)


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
    """Keep animation on the compositor except for the short native fold, browser morphs and chart strokes."""
    stray = []
    for animation in animations:
        if animation["name"].startswith("-ua-view-transition-group"):
            continue
        allowed = {"transform", "opacity", "strokeDashoffset", "stroke-dashoffset"}
        if (animation["pseudo"] == "::details-content"
                and "service-account-identifiers" in animation["target"].split()):
            allowed.update(("blockSize", "block-size", "contentVisibility", "content-visibility"))
        if set(animation["properties"]) - allowed:
            stray.append(animation)
    return stray


def answer_staff_posts(context, base):
    """The sweep never changes data: staff forms sent in the background get an empty success, and the page then
    fetches /admin itself. A plain form navigation (the cross-site page) still goes to the server."""
    def answer(route):
        if route.request.method == "POST" and route.request.resource_type in ("fetch", "xhr"):
            route.fulfill(status=204)
        else:
            route.continue_()

    context.route(f"{base}/admin/**", answer)
    # A switch is answered as the server answers one, without storing the choice.
    context.route(f"{base}/switch", lambda route: route.fulfill(status=303, headers={"Location": "/"})
                  if route.request.method == "POST" else route.continue_())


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
        if page.locator("a[href^='/local/switch/']").count():
            problems.append("local identity switch exposed in page UI")
        settle(page)
        page.screenshot(path=SCREENSHOTS / f"{name}-{width}-{theme}-{engine}.png", full_page=True)
        overflow = page.evaluate(SIDEWAYS_OVERFLOW)
        if overflow:
            problems.append(f"sideways scroll: {overflow}")
        clipped = page.evaluate(CLIPPED_TEXT)
        if clipped:
            problems.append(f"clipped or shortened text: {clipped}")
        missing_icons = page.evaluate(MISSING_ICON_DRAWINGS)
        if missing_icons:
            problems.append(f"icons without a drawing: {sorted(set(missing_icons))}")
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
        if page.evaluate("document.documentElement.dataset.theme") != theme:
            problems.append(f"theme is not the stored choice ({theme})")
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
        dead = [f"{c['label']}: smaller than {c['minimumHeight']}px" for c in controls if c["small"]]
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
            search = page.get_by_role("search", name="People")
            if name == "people" and search.locator(f"button[data-click-check='{control['index']}']").count():
                search.get_by_role("searchbox").fill("learner")
                search_url = base + "/people?q=learner"
                with page.expect_request(search_url, timeout=5000) as submission:
                    clicked = click_centre(page, control["index"])
                page.wait_for_url(search_url, wait_until="commit", timeout=5000)
                changed = submission.value.method == "GET"
            else:
                before_url, before_mutations = page.url, page.evaluate("window.__mutations")
                selector = f"[data-click-check='{control['index']}']"
                before_checked = page.locator(selector).evaluate("""element => {
                    const input = element instanceof HTMLLabelElement ? element.control : element;
                    return input instanceof HTMLInputElement && ['checkbox', 'radio'].includes(input.type) ? input.checked : null;
                }""")
                clicked = click_centre(page, control["index"])
                page.wait_for_timeout(120)
                changed = page.url != before_url or page.evaluate("window.__mutations") > before_mutations
                if not changed and before_checked is not None:
                    after_checked = page.locator(selector).evaluate("""element => {
                        const input = element instanceof HTMLLabelElement ? element.control : element;
                        return input instanceof HTMLInputElement && ['checkbox', 'radio'].includes(input.type) ? input.checked : null;
                    }""")
                    changed = before_checked != after_checked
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
MAIN_CONTROL = {"orders": "a.row", "admin": "form[action='/admin/sync'] button",
                "overview": ".overview-contact a.sheet-list-link"}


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


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("case", ("cookie-dark", "nothing-stored"))
def test_first_paint_follows_the_stored_theme(portal, browsers, engine, case):
    """Light is the default even when the system is dark; a stored dark choice paints dark before any stylesheet."""
    if case == "cookie-dark":
        context, base = new_context(browsers(engine), portal, "a", 390, "light", cookies={"theme": "dark"})
    else:
        context, base = new_context(browsers(engine), portal, "a", 390, "dark", cookies={"theme": "unset"})
    try:
        page = context.new_page()

        def is_stylesheet(url):
            return url.split("?", 1)[0].endswith(".css")

        def withhold_stylesheet(route):
            route.fulfill(content_type="text/css", body="")

        # An empty response lets every engine capture the page without waiting for CSS or fonts.
        page.route(is_stylesheet, withhold_stylesheet)
        page.goto(base + "/")
        # Sample the viewport canvas above the unstyled body, inside the device-resolution edge.
        # Device-scaled WebKit captures can lighten the outermost pixel.
        shot = page.screenshot(clip={"x": 16, "y": 4, "width": 4, "height": 4}, timeout=5000)
        assert first_pixel_is_dark(shot) == (case == "cookie-dark"), "first paint did not follow the stored theme"

        page.unroute(is_stylesheet, withhold_stylesheet)
        page.reload()
        assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor")) == (case == "cookie-dark")
        expected = "dark" if case == "cookie-dark" else "light"
        assert page.evaluate("document.documentElement.dataset.theme") == expected
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_theme_control_switches_and_is_remembered(portal, browsers, engine):
    """My account is the only place to change the theme, and the choice follows navigation."""
    context, base = new_context(browsers(engine), portal, "a", 1440, "light", reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
        page.locator(".account-button-wide").click()
        page.locator("#account-popover .menu-head").click()
        page.wait_for_url("**/me?from=orders")
        appearance = page.get_by_role("region", name="Appearance", exact=True)
        expect(appearance.get_by_text("Dark mode", exact=True)).to_be_visible()
        switch = appearance.get_by_role("switch", name="Dark mode")
        expect(page.locator("[data-theme-toggle]")).to_have_count(1)
        assert switch.bounding_box()["height"] >= 43.95
        expect(switch).to_have_attribute("aria-checked", "false")
        # Delay a transition callback until two clicks have selected dark, then light again.
        # The delayed callback must apply the latest selection rather than the old one.
        rapid = page.evaluate("""() => {
          const original = document.startViewTransition;
          const callbacks = [];
          document.startViewTransition = callback => { callbacks.push(callback); };
          const button = document.querySelector('main [data-theme-toggle]');
          button.click();
          button.click();
          callbacks.forEach(callback => callback());
          document.startViewTransition = original;
          return {
            callbacks: callbacks.length,
            theme: document.documentElement.dataset.theme,
            controls: [...document.querySelectorAll('[data-theme-toggle]')].map(item => item.getAttribute('aria-checked')),
            cookie: document.cookie.split('; ').find(item => item.startsWith('theme=')),
            scheme: document.querySelector('meta[name="color-scheme"]').content,
            colour: document.querySelector('meta[name="theme-color"]').content,
            expectedColour: getComputedStyle(document.documentElement).getPropertyValue('--chrome-light').trim(),
          };
        }""")
        assert rapid["callbacks"] == 1
        assert rapid["theme"] == rapid["scheme"] == "light"
        assert rapid["controls"] and all(value == "false" for value in rapid["controls"])
        assert rapid["cookie"] == "theme=light"
        assert rapid["colour"] == rapid["expectedColour"]
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")  # applied as the crossfade runs
        page.goto(base + "/")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert is_dark(page.evaluate("getComputedStyle(document.querySelector('.worksheet')).backgroundColor"))
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
        page.goto(base + "/me")
        expect(switch).to_have_attribute("aria-checked", "true")
        switch.focus()
        page.keyboard.press("Space")
        expect(switch).to_have_attribute("aria-checked", "false")
        page.goto(base + "/me")
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
    finally:
        context.close()
    phone, base = new_context(browsers(engine), portal, "a", 390, "light", reduced_motion="reduce")
    try:
        page = phone.new_page()
        page.goto(base + "/me")
        appearance = page.get_by_role("region", name="Appearance", exact=True)
        switch = appearance.get_by_role("switch", name="Dark mode")
        expect(switch).to_be_visible()
        expect(page.locator("[data-theme-toggle]")).to_have_count(1)
        assert switch.bounding_box()["height"] >= 43.95
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        page.goto(base + "/orders")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
    finally:
        phone.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("engine", ENGINES)
def test_text_under_the_tab_bar_cannot_be_read(portal, browsers, engine, theme):
    """The frosted bar should hide high-contrast detail scrolling under it in either appearance."""
    # The page's Content-Security-Policy allows images from the site only; the test decodes its own data: screenshots in the page.
    context, base = new_context(browsers(engine), portal, "a", 390, theme, reduced_motion="reduce", bypass_csp=True)
    try:
        page = context.new_page()
        page.goto(base + "/")
        settle(page)
        tabbar = page.locator(".tabbar")
        tabbar.evaluate('''bar => {
            const backing = document.createElement('div');
            backing.id = 'tabbar-detail-sample';
            backing.style.cssText = 'position:fixed; inset:auto 0 0; height:180px; pointer-events:none';
            bar.before(backing);
        }''')
        box = tabbar.bounding_box()
        clip = dict(x=32, y=box["y"] + 8, width=326, height=box["height"] - 16)
        samples = []
        for backing in (
            "repeating-linear-gradient(90deg, black 0 3px, white 3px 6px)",
            "repeating-linear-gradient(90deg, white 0 3px, black 3px 6px)",
        ):
            page.locator("#tabbar-detail-sample").evaluate("(element, colour) => element.style.background = colour", backing)
            samples.append(base64.b64encode(page.screenshot(clip=clip)).decode())
        largest_difference = page.evaluate('''async samples => {
            async function pixels(sample) {
                const image = new Image();
                image.src = 'data:image/png;base64,' + sample;
                await image.decode();
                const canvas = document.createElement('canvas');
                canvas.width = image.width;
                canvas.height = image.height;
                const context = canvas.getContext('2d');
                context.drawImage(image, 0, 0);
                return context.getImageData(0, 0, image.width, image.height).data;
            }
            const [first, shifted] = await Promise.all(samples.map(pixels));
            return first.reduce((peak, channel, index) => Math.max(peak, Math.abs(channel - shifted[index])), 0);
        }''', samples)
        assert largest_difference <= 12, f"detail shows through the navigation: {largest_difference}/255"
    finally:
        context.close()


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
    context, base = new_context(browsers(engine), portal, "a", 390)
    page = context.new_page()
    page.add_init_script("""(() => {
      window.__rollingOccurred = false;
      new MutationObserver(() => {
        if (document.querySelector('.roll-strip')) window.__rollingOccurred = true;
      }).observe(document, {childList: true, subtree: true});
    })();""")
    page.goto(base + "/")
    settle(page)
    page.get_by_role("link", name="Orders", exact=True).first.click()
    page.wait_for_url(base + "/orders")
    settle(page)
    assert not page.evaluate("window.__rollingOccurred"), "Orders metrics rolled after arriving from Overview"

    def fade_signature():
        animations = page.evaluate("window.__animations")
        page_fades = {
            (entry["pseudo"], entry["name"], entry["duration"])
            for entry in animations
            if entry["pseudo"] in ("::view-transition-old(root)", "::view-transition-new(root)")
        }
        shared = {
            entry["pseudo"] for entry in animations
            if entry["pseudo"] in {
                "::view-transition-group(hero-title)", "::view-transition-group(course-cover)",
                "::view-transition-group(order-cover)", "::view-transition-group(learner-attendance)",
                "::view-transition-group(completion-result)",
            }
        }
        assert not shared
        geometry_layers = {"::view-transition-group(root)", "::view-transition-group(page)"}
        assert not any(entry["pseudo"] in geometry_layers for entry in animations)
        arrival_effects = {"rise", "settle-detail", "settle-course-preview", "progress-fill", "register-mark-in"}
        assert not any(not entry["pseudo"] and entry["name"] in arrival_effects for entry in animations)
        expected_layers = set() if engine == "firefox" else {
            "::view-transition-old(root)", "::view-transition-new(root)",
        }
        assert {pseudo for pseudo, _, _ in page_fades} == expected_layers
        return page_fades

    standard_fade = fade_signature()
    order = page.locator("a.catalogue-order-row").first
    order_id = order.get_attribute("id")
    order.click()
    page.wait_for_url("**/orders/*")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").click()
    page.wait_for_url(f"**/orders#{order_id}")
    settle(page)
    assert fade_signature() == standard_fade
    expect(order).to_be_focused()
    page.locator(".tab").first.click()
    page.wait_for_url(base + "/")
    settle(page)
    assert fade_signature() == standard_fade
    assert not any(each["name"] == "rise" for each in page.evaluate("window.__animations"))
    page.locator(".overview-contact a.sheet-list-link").click()
    page.wait_for_url("**/contact")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").click()
    page.wait_for_url(base + "/")
    settle(page)
    assert fade_signature() == standard_fade
    assert disallowed_animations(page.evaluate("window.__animations")) == []

    page.goto(base + "/products")
    source = page.locator(".register-products a.register-row").first
    title = source.locator(".sheet-row-title").inner_text()
    settle(page)
    source.press("Enter")
    page.wait_for_url("**/products/*")
    settle(page)
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    assert fade_signature() == standard_fade
    page.go_back()
    page.wait_for_url(base + "/products")
    settle(page)
    assert fade_signature() == standard_fade
    expect(source).to_be_focused()

    page.goto(base + "/reports")
    page.get_by_role("link", name="Review 7 learners in progress in Accounting Fundamentals 2026").click()
    page.wait_for_url("**#roster-in-progress")
    settle(page)
    expect(page.locator("#roster-in-progress")).to_be_focused()
    assert page.evaluate("scrollY") > 0
    assert fade_signature() == standard_fade
    row = page.locator('[aria-labelledby="roster-in-progress"] .learning-roster-row:has(.meter-fill)').first
    row_id = row.get_attribute("id")
    attendance_style = row.locator(".meter-fill").evaluate("mark => mark.style.getPropertyValue('--meter').trim()")
    row.press("Enter")
    page.wait_for_url("**/people/*")
    mark = page.locator(".learning-selected-enrolment .meter-fill")
    assert mark.evaluate("mark => mark.style.getPropertyValue('--meter').trim()") == attendance_style
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").press("Enter")
    page.wait_for_url(f"**#{row_id}")
    expect(row).to_be_focused()
    settle(page)
    assert fade_signature() == standard_fade

    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(base + "/orders")
    settle(page)
    order.press("Enter")
    page.wait_for_url("**/orders/*")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").press("Enter")
    page.wait_for_url(f"**/orders#{order_id}")
    expect(order).to_be_focused()
    settle(page)
    assert fade_signature() == standard_fade
    context.close()


# Every choice on a page as drawn: corners, box size, whether it is native-drawn and whether its tick shows.
TICK_BOXES = """() => [...document.querySelectorAll('input[type=radio], input[type=checkbox]')].map(input => {
  const style = getComputedStyle(input), box = input.getBoundingClientRect(), label = input.closest('label');
  return {type: input.type, checked: input.checked, appearance: style.appearance,
          corners: [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomRightRadius,
                    style.borderBottomLeftRadius],
          width: box.width, height: box.height, tick: getComputedStyle(input, '::before').visibility,
          target: label ? label.getBoundingClientRect().height : 0};
})"""


@pytest.mark.parametrize("engine", ENGINES)
def test_every_choice_is_a_square_tick_box(portal, browsers, engine):
    """Choices are square tick boxes in 44px labels, and the exercise shows one selected answer at a time."""
    sample = next(item for item in json.loads((REPO / "app" / "course-sample-exercises.json").read_text())["samples"]
                  if (item.get("worked") or {}).get("choices"))
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")

    def boxes(page, path):
        drawn = page.evaluate(TICK_BOXES)
        for box in drawn:
            assert box["appearance"] == "none" and box["corners"] == ["0px"] * 4, (path, box)
            assert box["width"] == box["height"] == 16 and box["target"] >= 44, (path, box)
            assert box["tick"] == ("visible" if box["checked"] else "hidden"), (path, box)
        return drawn

    try:
        page = context.new_page()
        page.goto(base + f"/products/{sample['product_id']}")
        assert [box["type"] for box in boxes(page, "course")] == ["checkbox", "checkbox"]
        page.locator(".course-decision-choice").first.click()
        assert [box["checked"] for box in boxes(page, "course")] == [True, False]
        expect(page.locator("#handoff-result-1")).to_be_visible()
        expect(page.locator("#handoff-result-2")).to_be_hidden()
        page.locator(".course-decision-choice").nth(1).click()
        assert [box["checked"] for box in boxes(page, "course")] == [False, True]
        expect(page.locator("#handoff-result-2")).to_be_visible()
        page.goto(base + "/orders")
        assert [box["type"] for box in boxes(page, "orders")] == ["checkbox"]
        page.locator(".catalogue-price-control").click()
        assert [box["checked"] for box in boxes(page, "orders")] == [True]
    finally:
        context.close()


@pytest.mark.parametrize("engine", ("chromium", "webkit"))
def test_browser_back_during_order_transition_keeps_the_page_usable(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        order = page.locator("a.catalogue-order-row").first
        order_id = order.get_attribute("id")
        settle(page)
        order.press("Enter")
        page.wait_for_url("**/orders/*")
        page.wait_for_function(
            "() => window.__viewTransitionPending && "
            "window.__animations.some(entry => entry.pseudo === '::view-transition-new(root)')"
        )
        page.go_back()
        page.wait_for_url(base + "/orders")
        expect(page.locator(f"#{order_id}")).to_be_focused()
        settle(page)
        expect(page.locator(f"#{order_id}")).to_be_visible()
    finally:
        context.close()


@pytest.mark.parametrize(("engine", "width", "javascript"), (
    ("chromium", 320, False), ("chromium", 390, True), ("chromium", 1440, True), ("firefox", 1440, True),
    ("firefox", 390, False),
))
def test_customer_record_links_keep_the_path_and_restore_the_selected_row(portal, browsers, engine, width, javascript):
    motion = "no-preference" if engine == "firefox" else "reduce"
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion=motion, javascript=javascript)
    try:
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(base + "/people")
        views = page.get_by_role("navigation", name="People views")
        expect(views.locator('[aria-current="page"]')).to_contain_text("All people")
        assert page.evaluate("document.documentElement.scrollWidth") == width
        assert len({round(link.bounding_box()["y"]) for link in views.get_by_role("link").all()}) == 1
        views.get_by_role("link", name="Learners").click(no_wait_after=True)
        page.wait_for_url("**/people?view=learners", wait_until="commit")
        expect(views.locator('[aria-current="page"]')).to_contain_text("Learners")
        assert page.locator(".people-group-title").count() == 0

        for root, first, deep in (
            ("/orders", "a.catalogue-order-row", "a.catalogue-receipt-line"),
            ("/reports", ".report-programme a.report-programme-link",
             '[aria-labelledby="roster-in-progress"] a.learning-roster-row'),
        ):
            page.goto(base + root)
            if root == "/reports":
                # Each running programme's View programme ends on one edge (finished ones are register rows).
                arrow_edges = page.locator(first).evaluate_all(
                    "links => links.map(link => link.getBoundingClientRect().right)"
                )
                assert arrow_edges and max(arrow_edges) - min(arrow_edges) < 1
            parent = page.locator(first).first
            parent_url = base + parent.get_attribute("href")
            parent.click()
            page.wait_for_url(parent_url)
            row = page.locator(deep).last
            target = row.get_attribute("id")
            name = row.locator("[data-vt-title]").inner_text()
            record_url = base + row.get_attribute("href")
            parent_name = page.locator("h1 [data-vt-title]").inner_text()
            if javascript:
                settle(page)
                row.evaluate("link => link.scrollIntoView({block: 'center'})")
                row.focus()
                row.press("Enter")
            else:
                row.press("Enter")
            page.wait_for_url(record_url)
            back = page.locator("[data-page-header] .back-link")
            expect(page.locator("h1 [data-vt-title]")).to_have_text(name)
            if not javascript and root == "/reports":
                effects = page.locator(".head, .learning-selected-enrolment .record-status")
                assert effects.count() >= 2
                assert set(effects.evaluate_all("elements => elements.map(el => getComputedStyle(el).animationName)")) == {"none"}
            expect(back).to_have_text(parent_name)
            expect(back).to_have_count(1)
            main_nav = page.get_by_role("navigation", name="Main", exact=True)
            expect(main_nav.locator(f'a[href="{root}"]')).to_have_attribute("aria-current", "page")

            page.go_back()
            assert page.url == parent_url
            if javascript:
                expect(page.locator(f'[id="{target}"]')).to_be_focused()
            page.go_forward()
            assert page.url == record_url
            back.press("Enter")
            return_url = parent_url + "#" + target
            page.wait_for_url(return_url)
            selected = page.locator(":target")
            expect(selected).to_have_attribute("id", target)
            expect(selected).to_be_focused()
            expect(selected).to_be_in_viewport()

            page.go_back()
            assert page.url == record_url
            page.go_forward()
            assert page.url == return_url
            expect(selected).to_have_attribute("id", target)
            expect(selected).to_be_in_viewport()
            # The explicit return link focuses the row in both modes. On history replay, pageshow
            # restores focus with JavaScript; native history still restores the fragment and scroll.
            if javascript:
                expect(selected).to_be_focused()
                if root == "/reports":
                    another_learner = page.locator(deep).first
                    assert another_learner.get_attribute("id") != target
                    next_url = base + another_learner.get_attribute("href")
                    another_learner.press("Enter")
                    page.wait_for_url(next_url)
                    page.go_back()
                    assert page.url == return_url
                    expect(another_learner).to_be_focused()
                    expect(another_learner).to_be_in_viewport()
            elif page.evaluate("document.activeElement === document.body"):
                page.keyboard.press("Tab")
                expect(page.locator("a[href]:focus, button:focus")).to_be_in_viewport()
    finally:
        context.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("who", ("a", "staff", "staff_only", "newcomer"))
def test_account_menu(portal, browsers, engine, width, who):
    context, base = new_context(browsers(engine), portal, who, width, cookies={"theme": "dark"})
    page = context.new_page()
    page.goto(base + ("/admin" if who in ("staff", "staff_only") else "/orders"))
    if who == "newcomer":
        page.get_by_role("link", name="My account").click()
        page.wait_for_url("**/me")
    settle(page)
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"  # the stored choice, read by the server
    assert page.locator("footer").count() == 0
    button = page.locator(".account-button-compact" if width < 768 else ".account-button-wide")
    button.focus()
    page.keyboard.press("Enter")
    menu = page.locator("#account-popover")
    account = menu.get_by_role("link", name="My account", exact=False)
    assert menu.get_attribute("inert") is None
    assert button.get_attribute("aria-expanded") == "true"
    assert account.evaluate("el => document.activeElement === el")
    facts = menu.inner_text()
    assert ALLOWED_TENANT not in facts and portal["object_ids"][who] not in facts
    assert "Appearance" not in facts and "Who am I" not in facts
    assert page.evaluate(CLIPPED_TEXT) == []
    page.keyboard.press("Escape")
    assert menu.get_attribute("inert") == ""
    assert button.evaluate("el => document.activeElement === el")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    # Opened from a section, My account keeps it; the newcomer opened it from the not-assigned page, which is in none.
    section = "admin" if who in ("staff", "staff_only") else None if who == "newcomer" else "orders"
    from_section = "?from=" + section if section else ""
    page.wait_for_url("**/me" + from_section)
    expect(page.get_by_role("heading", level=1)).to_have_text("My account")
    if who in ("newcomer", "staff_only"):
        assert page.locator(".tabbar, .sidebar-list a[href='/orders']").count() == 0
    assert page.get_by_role("region", name="Account details").get_by_text(PEOPLE[who], exact=True).is_visible()
    support = page.locator(".service-account-identifiers")
    tenant = support.get_by_text(ALLOWED_TENANT)
    expect(tenant).to_have_count(1)
    expect(tenant).to_be_hidden()
    support.locator("summary").click()
    expect(support).to_have_attribute("open", "")
    expect(tenant).to_be_visible()
    for label, path in (("Privacy", "/privacy"), ("FAQ", "/faq")):
        page.get_by_role("link", name=label).click()
        page.wait_for_url("**" + path + "?from=account" + ("&section=" + section if section else ""))
        page.get_by_role("link", name="My account").click()
        page.wait_for_url("**/me" + from_section)
        expect(page.get_by_role("heading", level=1)).to_have_text("My account")
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


def test_account_support_details_copy_and_fallback(portal, browsers):
    context, base = new_context(browsers("chromium"), portal, "a", 390)
    try:
        page = context.new_page()
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
          writeText: text => { window.copiedSupport = text; return Promise.resolve(); }
        }});""")
        page.goto(base + "/me")
        support = page.locator(".service-account-identifiers")
        copy = support.get_by_role("button", name="Copy support details", include_hidden=True)
        expect(copy).to_be_hidden()
        assert page.evaluate("window.copiedSupport") is None
        support.locator("summary").click()
        copy.click()
        expect(support.get_by_role("status")).to_have_text("Support details copied.")
        assert page.evaluate("window.copiedSupport") == (
            f"Organisation ID: {ALLOWED_TENANT}\nAccount ID: {portal['object_ids']['a']}"
        )
        page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); }")
        copy.click()
        expect(support.get_by_role("status")).to_contain_text("Select the details above")
        page.evaluate("Object.defineProperty(navigator, 'clipboard', { value: undefined })")
        copy.click()
        expect(support.get_by_role("status")).to_contain_text("Select the details above")
        support.locator("summary").click()
        expect(copy).to_be_hidden()
    finally:
        context.close()

    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce", javascript=False)
    try:
        page = context.new_page()
        page.goto(base + "/me")
        support = page.locator(".service-account-identifiers")
        support.locator("summary").click()
        expect(support.get_by_text(ALLOWED_TENANT)).to_be_visible()
        expect(support.locator("[data-copy-support]")).to_be_hidden()
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_account_photo_load_keeps_the_fallback_safe(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        photo = '<img class="account-avatar-photo" src="/photo-fixture" alt="" hidden>'
        fallback = '<span class="account-avatar-fallback">M</span>'
        missing_photo = photo.replace("/photo-fixture", "/missing-photo-fixture")
        avatars = (
            f'<div id="loaded-avatar">{fallback}{photo}</div>'
            f'<div id="broken-avatar">{fallback}{missing_photo}</div>'
            f'<div id="standalone-avatar">{photo}</div>'
        )

        def add_avatars(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace("</main>", avatars + "</main>", 1))

        page.route(base + "/me", add_avatars)
        page.route(base + "/photo-fixture", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>',
        ))
        page.route(base + "/missing-photo-fixture", lambda route: route.fulfill(status=404))
        page.goto(base + "/me")
        expect(page.locator("#loaded-avatar img")).to_be_visible()
        expect(page.locator("#loaded-avatar .account-avatar-fallback")).to_be_hidden()
        expect(page.locator("#broken-avatar img")).to_be_hidden()
        expect(page.locator("#broken-avatar .account-avatar-fallback")).to_be_visible()
        expect(page.locator("#standalone-avatar img")).to_be_visible()
        assert not errors
    finally:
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


ONE_LINE_IDS = """
row => [...row.querySelectorAll('.def-v')].filter(v => /^[0-9a-f-]{36}$/.test(v.textContent.trim()))
  .map(v => { const r = document.createRange(); r.selectNodeContents(v);
              return new Set([...r.getClientRects()].filter(x => x.width).map(x => Math.round(x.top))).size; })
"""


@pytest.mark.parametrize("engine", ENGINES)
def test_contractor_word(portal, browsers, engine, customers):
    for who, line in (("contractor", "Contractor"), ("a", "Customer member")):
        context, base = new_context(browsers(engine), portal, who, 1440)
        page = context.new_page()
        page.goto(base + "/")
        page.locator(".account-button-wide").click()
        name, role = page.locator("#account-popover .menu-name"), page.locator("#account-popover .menu-role")
        expect(role).to_have_text(line)
        name_box, role_box = name.bounding_box(), role.bounding_box()
        assert role_box["y"] > name_box["y"] + name_box["height"] / 2 and abs(role_box["x"] - name_box["x"]) < 1, \
            "the word sits on the line under the name, at its left edge"
        assert page.evaluate(CLIPPED_TEXT) == []
        page.goto(base + "/me")
        expect(page.get_by_role("heading", level=1)).to_have_text("My account")
        access = page.get_by_role("region", name="Account details").locator("dt:has(span:text-is('Access')) + dd")
        expect(access).to_have_text(line)
        assert ("Contractor" in page.locator("body").inner_text()) is (who == "contractor")
        context.close()
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    page.goto(base + "/admin")
    row = page.locator("#members .access-row", has_text=portal["object_ids"]["contractor"])
    expect(row.locator(".access-kind")).to_have_text("Contractor")
    assert row.locator(".access-kind").evaluate("el => getComputedStyle(el).color") == \
        page.locator("body").evaluate("el => getComputedStyle(el).color"), "the word is plain text, no colour"
    expect(row.locator("input[name='kind']")).to_be_checked()
    ticked = row.locator("input[name='customer_id']:checked")
    assert sorted(ticked.evaluate_all("els => els.map(e => e.value)")) == sorted([str(customers["A"]), str(customers["B"])])
    row.locator("details.access-details summary").click()
    expect(row.get_by_text(portal["object_ids"]["contractor"], exact=True)).to_be_visible()
    expect(row.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
    assert row.evaluate(ONE_LINE_IDS) == [1, 1], "the object and tenant IDs each stay whole on one line"
    member = page.locator("#members .access-row", has_text=portal["object_ids"]["a"])
    expect(member.locator(".access-kind")).to_have_count(0)
    expect(member.locator("input[name='kind']")).not_to_be_checked()
    assert page.evaluate(CLIPPED_TEXT) == []
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("javascript", (False, True))
def test_admin_access_details_are_independent_and_keyboard_accessible(portal, browsers, engine, javascript):
    context, base = new_context(browsers(engine), portal, "staff", 1440, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        waiting = page.locator("[data-live='pending'] > .access-row", has_text=portal["object_ids"]["newcomer"])
        member = page.locator("[data-live='members'] > .access-row", has_text=portal["object_ids"]["a"])
        for row, who in ((waiting, "newcomer"), (member, "a")):
            details = row.locator("details.access-details")
            summary = details.locator("summary")
            expect(summary).to_have_text("Details")
            expect(details).not_to_have_attribute("open", "")
            expect(row.get_by_text(portal["object_ids"][who], exact=True)).to_be_hidden()
            expect(row.get_by_text(ALLOWED_TENANT, exact=True)).to_be_hidden()

        waiting.locator("summary").focus()
        waiting.locator("summary").press("Enter")
        expect(waiting.locator("details.access-details")).to_have_attribute("open", "")
        expect(waiting.get_by_text(portal["object_ids"]["newcomer"], exact=True)).to_be_visible()
        expect(waiting.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
        expect(member.locator("details.access-details")).not_to_have_attribute("open", "")
        member.locator("summary").click()
        expect(member.get_by_text(portal["object_ids"]["a"], exact=True)).to_be_visible()
        expect(member.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
        waiting.locator("summary").press("Enter")
        expect(waiting.locator("details.access-details")).not_to_have_attribute("open", "")
        expect(member.locator("details.access-details")).to_have_attribute("open", "")
    finally:
        context.close()


def dual_starts_in_customer_a(urls, portal):
    with connect(urls["owner"]) as conn, as_ops(conn):
        conn.execute("UPDATE app_users SET chosen_customer_id = NULL WHERE object_id = %s", [portal["object_ids"]["dual"]])


def tab_key(engine, back=False):
    """WebKit on macOS tabs only to text fields unless full keyboard access is on; Option+Tab reaches every control."""
    return ("Alt+" if engine == "webkit" else "") + ("Shift+Tab" if back else "Tab")


def focus_option_named(page, name, step):
    """Move the keyboard focus among the open list's options with the given key until it is on the named one."""
    for _ in range(6):
        if page.evaluate("n => (document.activeElement.textContent || '').trim() === n", name):
            return
        page.keyboard.press(step)
    raise AssertionError(f"the keyboard never reached {name}")


@pytest.mark.parametrize(("engine", "width", "javascript"),
                         [(engine, 1440, True) for engine in ENGINES] + [(engine, 1440, False) for engine in ENGINES]
                         + [(engine, 390, True) for engine in ENGINES])
def test_organisation_switcher(portal, browsers, urls, customers, engine, width, javascript):
    dual_starts_in_customer_a(urls, portal)
    with connect(urls["owner"]) as conn, as_ops(conn):
        names = {letter: conn.execute("SELECT name FROM customers WHERE customer_id = %s",
                                      [customers[letter]]).fetchone()["name"] for letter in "AB"}
        refs = {letter: [r["reference"] for r in conn.execute("SELECT reference FROM orders WHERE customer_id = %s",
                                                              [customers[letter]])] for letter in "AB"}
    context, base = new_context(browsers(engine), portal, "dual", width, cookies={"theme": "dark"}, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        if javascript:
            settle(page)
        main = page.locator("main")
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        assert any(ref in main.text_content() for ref in refs["A"])
        if width >= 768:
            switcher = page.locator(".org-switch-rail")
            summary = switcher.locator("summary")
            account = page.locator(".account-button-wide")
            boxes = [each.bounding_box() for each in (summary, account)]
            assert boxes[0]["y"] < boxes[1]["y"], "the switcher sits above the account"
            # The account button's row: the same minimum height and type; a name too long for one line wraps to two,
            # as the account button's own name does.
            row = "el => getComputedStyle(el).minHeight"
            text = "el => { const s = getComputedStyle(el); return [s.fontSize, s.fontWeight, s.lineHeight]; }"
            assert summary.evaluate(row) == account.evaluate(row), "the switcher is one rail row, as the account button is"
            assert summary.locator(".org-text").evaluate(text) == account.locator(".account-text").evaluate(text)
            line = float(summary.evaluate("el => getComputedStyle(el.querySelector('.org-text')).lineHeight").removesuffix("px"))
            assert boxes[0]["height"] >= boxes[1]["height"] - 0.5 and boxes[0]["height"] <= boxes[1]["height"] + 2 * line
            assert abs(boxes[0]["x"] - boxes[1]["x"]) < 1 and abs(boxes[0]["width"] - boxes[1]["width"]) < 1
            assert summary.get_attribute("aria-label") == f"Organisation: {names['A']}"
            summary.focus()
            page.keyboard.press("Enter")
            expect(switcher).to_have_attribute("open", "")
            if javascript:
                expect(switcher.locator(".org-option[aria-current='true']")).to_be_focused()
                page.keyboard.press("Escape")
                expect(switcher).not_to_have_attribute("open", "")
                expect(summary).to_be_focused()
                page.keyboard.press("Enter")
                expect(switcher).to_have_attribute("open", "")
        else:
            page.locator(".account-button-compact").focus()
            page.keyboard.press("Enter")
            menu = page.locator("#account-popover")
            assert menu.get_attribute("inert") is None
            switcher = menu.locator(".org-switch-menu")
            summary = switcher.locator("summary")
            assert menu.locator(".menu-facts").is_hidden(), "on a phone the switcher stands in for the customer fact"
            for _ in range(4):
                if summary.evaluate("el => document.activeElement === el"):
                    break
                page.keyboard.press(tab_key(engine))
            expect(summary).to_be_focused()
            assert summary.evaluate("el => el.offsetHeight") >= 44
            page.keyboard.press("Enter")
            expect(switcher).to_have_attribute("open", "")
            expect(switcher.locator(".org-option[aria-current='true']")).to_be_focused()
        options = switcher.locator(".org-option")
        expect(options).to_have_count(2)
        for index in range(2):
            option = options.nth(index)
            current = option.get_attribute("aria-current") == "true"
            # One square tick box per row, ticked on the current organisation only; the name is not bold as well.
            tick = option.locator(".org-tick")
            assert tick.evaluate("el => el.offsetWidth") == 16
            assert tick.evaluate("el => getComputedStyle(el, '::before').visibility") == ("visible" if current else "hidden")
            assert int(option.locator(".org-option-name").evaluate("el => getComputedStyle(el).fontWeight")) < 600
            assert option.evaluate("el => el.offsetHeight") >= (44 if width < 768 else 36)
            assert (option.text_content().strip() == names["A"]) == current
        if javascript:
            assert page.evaluate(CLIPPED_TEXT) == []
        # The other organisation, chosen with the keyboard alone.
        if javascript:  # the arrow keys move within the open list
            focus_option_named(page, names["B"], "ArrowUp" if names["B"] < names["A"] else "ArrowDown")
        else:  # without JavaScript the focus is still on the summary, and Tab walks the list in order
            focus_option_named(page, names["B"], tab_key(engine))
        with page.expect_navigation():
            page.keyboard.press("Enter")
        assert page.url == base + "/orders"
        if javascript:
            settle(page)
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["B"]
        shown = main.text_content()
        assert any(ref in shown for ref in refs["B"]), "the other customer's orders"
        assert not any(ref in shown for ref in refs["A"]), "an order of the first customer is still on the page"
        assert names["A"] not in shown, "the first customer's name is still on the page"
        assert summary.get_attribute("aria-label") == f"Organisation: {names['B']}"
        page.screenshot(path=SCREENSHOTS / f"switched-{width}-dark-{engine}{'' if javascript else '-no-js'}.png")
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_one_customer_has_no_switcher(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        page.goto(base + "/")
        assert page.locator("[data-org-switch]").count() == 0
        foot = page.locator(".sidebar .rail-foot")
        expect(foot.locator(":scope > *")).to_have_count(1)
        expect(foot.locator(".account-button-wide")).to_be_visible()
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("javascript", (True, False))
def test_faq(portal, browsers, engine, javascript):
    """The FAQ and its helpdesk action are available with or without JavaScript."""
    context, base = new_context(browsers(engine), portal, None, 390, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/faq")
        expect(page.get_by_role("heading", level=1)).to_have_text("FAQ")
        for heading in ("Signing in and access", "Finding records", "Privacy and security", "Need more help?"):
            expect(page.get_by_role("heading", name=heading)).to_be_visible()
        expect(page.locator(".journey-track, [data-journey]")).to_have_count(0)
        questions = page.locator(".faq-question")
        assert questions.count() == 8
        expect(page.locator(".faq-question[open]")).to_have_count(0)
        question = questions.first
        summary = question.locator("summary")
        summary.focus()
        page.keyboard.press("Enter")
        expect(question).to_have_attribute("open", "")
        expect(question.locator(".sheet-prose")).to_be_visible()
        page.keyboard.press("Enter")
        expect(question).not_to_have_attribute("open", "")
        helpdesk = page.get_by_role("link", name="Email IT helpdesk")
        expect(helpdesk).to_have_attribute("href", re.compile(r"^mailto:"))
        page.goto(base + "/how-it-works#training-link-example")
        expect(page.locator("#training-link-example")).to_be_visible()
        privacy_link = page.get_by_role("link", name="privacy page", exact=True)
        expect(privacy_link).to_be_hidden()
        page.locator("#hiw-audit-section .faq-question > summary").click()
        expect(privacy_link).to_be_visible()
        privacy_link.click()
        expect(page.get_by_role("heading", level=1)).to_have_text("Privacy")
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_learner_profile_shows_recorded_progress(portal, browsers, urls, customers, engine):
    """The Enrolments register is the one place a learner's stored attendance and scores appear."""
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        learner_id = portal["learner"].rsplit("/", 1)[1]
        with connect(urls["owner"]) as conn, as_ops(conn):
            recorded = conn.execute(
                """SELECT g.name, e.attendance_pct, e.score
                   FROM enrolments e JOIN programmes g USING (programme_id)
                   WHERE e.person_id = %s AND e.customer_id = %s
                   ORDER BY g.starts_on DESC, g.reference""",
                [learner_id, customers["A"]],
            ).fetchall()
        page = context.new_page()
        page.goto(base + portal["learner"])
        expect(page.get_by_role("heading", name="Enrolments")).to_be_visible()
        expect(page.get_by_role("heading", name="Attendance by programme")).to_have_count(0)
        expect(page.get_by_role("heading", name="Assessment results")).to_have_count(0)
        for row in recorded:
            enrolment = page.locator(".enrolment-row").filter(has_text=row["name"])
            expect(enrolment).to_have_count(1)
            if row["attendance_pct"] is not None:
                expect(enrolment.locator(".roster-figure")).to_contain_text(f'{row["attendance_pct"]}%')
            if row["score"] is not None:
                expect(enrolment.locator(".roster-score")).to_contain_text(f'{row["score"]}%')
        expect(page.locator(".person-record-foot .learning-sync-status")).to_have_count(0)
        page.goto(base + "/me")
        expect(page.get_by_role("region", name="Account details").locator(".learning-sync-status")).to_be_visible()
        expect(page.locator(".learning-sync-status")).to_have_count(1)
        page.goto(base + portal["contact"])
        expect(page.locator("#person-attendance-heading, #person-assessments-heading")).to_have_count(0)
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_charts_draw_once(portal, browsers, engine):
    """The course-stacked completions chart grows from its baseline and the finished programmes' attendance meters
    from the left, once each, at the 600ms showcase speed, when first seen."""
    context, base = new_context(browsers(engine), portal, "a", 1440)
    page = context.new_page()
    page.goto(base + "/reports")
    page.get_by_role("link", name=re.compile(r"^(View|Compare) results$")).click()
    expect(page.locator("[data-chart].is-seen")).to_have_count(2)
    settle(page)
    grown = [a for a in page.evaluate("window.__animations") if a["name"] in ("grow-up", "grow-right")]
    assert {a["name"] for a in grown} == {"grow-up", "grow-right"}, grown
    assert all(a["duration"] == 600 for a in grown), "bars did not grow at 600ms"
    finished = page.get_by_role("list", name=re.compile(r"^Finished programmes"))
    assert finished.locator("a.register-row").count() >= 1
    context.close()


@pytest.mark.parametrize("engine,width,javascript", (
    ("chromium", 1440, True), ("webkit", 390, True), ("firefox", 320, False),
))
def test_learner_review_follows_a_sync_to_the_completed_row(portal, browsers, urls, engine, width, javascript):
    browser = browsers(engine)
    context, base = new_context(browser, portal, "a", width, reduced_motion="reduce", javascript=javascript)
    staff, _ = new_context(browser, portal, "staff", 1440, reduced_motion="reduce")
    captures = SCREENSHOTS / f"status-review-{width}"
    captures.mkdir(parents=True, exist_ok=True)
    try:
        page = context.new_page()
        page.goto(base + "/")
        overview_latest = page.locator(".overview-latest-link").first
        expect(overview_latest).to_contain_text("Isla Cole")
        expect(page.locator(".overview-programme .sheet-foot time").first).to_have_attribute("datetime", "2026-10-16")
        page.screenshot(path=captures / "overview-before.png", animations="disabled")
        page.goto(base + "/reports")
        with connect(urls["owner"]) as conn, as_ops(conn):
            first_sync = conn.execute("SELECT synced_at FROM sync_status").fetchone()["synced_at"].isoformat(timespec="seconds")
        latest = page.locator(".report-programme--priority .report-latest-link")
        expect(latest).to_contain_text("Isla Cole")
        expect(latest.locator("time")).to_have_attribute("datetime", "2026-10-16")
        page.screenshot(path=captures / "reports-before.png", animations="disabled")
        page.get_by_role("link", name="Review 7 learners in progress in Accounting Fundamentals 2026").press("Enter")

        roster = page.locator('[aria-labelledby="roster-in-progress"]')
        selected = roster.locator(".learning-roster-row", has_text="Jack Jennings")
        target = selected.get_attribute("id")
        selected.press("Enter")
        learner_url = page.url
        expect(page.get_by_role("heading", level=1)).to_have_text("Jack Jennings")
        expect(page.locator(".learning-selected-enrolment .record-status")).to_have_text("In progress")
        completion = page.get_by_role("region", name="Completion record")
        completion_date = completion.get_by_text("Recorded completion date", exact=True).locator("xpath=ancestor::dt/following-sibling::dd")
        expect(completion_date).to_have_text("Not recorded")
        provider = context.new_page()
        provider_href = page.get_by_role("link", name="Contact Priya Raman").get_attribute("href")
        provider.goto(base + provider_href)
        provider_record = provider.get_by_role("region", name="Your question")
        provider_date = provider_record.get_by_text("Recorded completion date", exact=True).locator("xpath=ancestor::dt/following-sibling::dd")
        expect(provider_date).to_have_text("Not recorded")
        expect(provider_record.locator("dd.status-accent")).to_have_text("In progress")
        expect(provider_record.locator(".learning-sync-time")).to_have_attribute("datetime", first_sync)
        expect(completion.locator(".learning-sync-time")).to_have_count(0)
        account = context.new_page()
        account.goto(base + "/me?from=reports")
        expect(account.locator(".learning-sync-time")).to_have_attribute("datetime", first_sync)
        page.screenshot(path=captures / "learner-before.png", animations="disabled")
        notice = completion.locator("[role=status]")
        page.get_by_role("link", name="Check for updates", exact=True).click()
        expect(notice).to_have_text("")
        if javascript:
            page.evaluate("""() => sessionStorage.setItem('portal-completion-check', JSON.stringify({
                url: location.href + '&other=1', expires: Date.now() + 15000
            }))""")
            page.reload()
            expect(notice).to_have_text("")
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None
            page.route(learner_url, lambda route: route.abort())
            try:
                page.get_by_role("link", name="Check for updates", exact=True).click(timeout=3000)
            except PlaywrightError:
                pass  # Browser engines differ in how an aborted navigation reports the failure.
            page.unroute(learner_url)
            page.goto(learner_url)
            expect(notice).to_have_text("")
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None

        admin = staff.new_page()
        admin.goto(base + "/admin")
        admin.locator("form[action='/admin/simulate-change'] button").click()
        expect(admin.locator("[data-swap='sync-upstream']")).to_contain_text("2")
        admin.locator("form[action='/admin/sync'] button").click()
        expect(admin.locator("[data-swap='sync-applied']")).to_contain_text("2")

        with page.expect_response(lambda response: response.url == learner_url
                                  and response.request.is_navigation_request()) as refreshed:
            page.get_by_role("link", name="Check for updates", exact=True).press("Enter")
        assert refreshed.value.status == 200
        expect(page.locator(".learning-selected-enrolment .record-status")).to_have_text("Completed")
        expect(page.get_by_role("link", name="Check for updates", exact=True)).to_have_count(0)
        with connect(urls["owner"]) as conn, as_ops(conn):
            applied = conn.execute("SELECT synced_at FROM sync_status").fetchone()["synced_at"]
        applied_iso = applied.isoformat(timespec="seconds")
        assert applied_iso >= first_sync
        expect(page.locator(".learning-sync-time")).to_have_count(0)
        account.reload()
        expect(account.locator(".learning-sync-time")).to_have_attribute("datetime", applied_iso)
        expect(completion_date).to_have_text("26 Nov 2026")
        expect(notice).to_have_text("Completion now recorded" if javascript else "")
        if javascript:
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None
            page.screenshot(path=captures / "learner-confirmed.png", animations="disabled")
            page.reload()
            expect(notice).to_have_text("")
        provider.reload()
        expect(provider_date).to_have_text("26 Nov 2026")
        expect(provider_record.locator("dd.status-success")).to_have_text("Completed")
        expect(provider_record.locator(".learning-sync-time")).to_have_attribute("datetime", applied_iso)
        provider.close()
        account.close()
        page.screenshot(path=captures / "learner-after.png", animations="disabled")

        page.get_by_role("link", name="Return to Jack Jennings in Completed", exact=True).press("Enter")
        completed = page.locator(f'[aria-labelledby="roster-completed"] [id="{target}"]')
        expect(completed).to_be_focused()
        expect(completed.locator("time")).to_have_attribute("datetime", "2026-11-26")
        if width <= 390:
            # The group row stays in view on its own words, on an opaque ground nothing shows through.
            sticky = page.locator("#roster-completed")
            expect(sticky).to_contain_text("Completed")
            assert sticky.evaluate("el => getComputedStyle(el).position") == "sticky"
            assert sticky.evaluate("el => getComputedStyle(el).backgroundColor").startswith("rgb(")
        page.screenshot(path=captures / "completed-row.png", animations="disabled")
        page.goto(base + "/reports")
        expect(page.get_by_role("link", name="Review 6 learners in progress in Accounting Fundamentals 2026")).to_be_visible()
        expect(latest).to_contain_text("Jack Jennings")
        expect(latest.locator("time")).to_have_attribute("datetime", "2026-11-26")
        page.screenshot(path=captures / "reports-after.png", animations="disabled")
        latest.press("Enter")
        expect(completed).to_be_focused()
        programme_id = page.url.split("#", 1)[0].rsplit("/", 1)[-1]
        page.goto(base + "/")
        expect(page.get_by_role("link", name="Review 6 learners in progress in Accounting Fundamentals 2026")).to_be_visible()
        expect(overview_latest).to_contain_text("Jack Jennings")
        expect(page.locator(".overview-programme .sheet-foot time").first).to_have_attribute("datetime", "2026-11-26")
        expect(overview_latest).to_have_attribute("href", f"/programmes/{programme_id}?from=overview#{target}")
        page.screenshot(path=captures / "overview-after.png", animations="disabled")
        overview_latest.press("Enter")
        expect(completed).to_be_focused()
        with connect(urls["owner"]) as conn, as_ops(conn):
            conn.execute(
                """UPDATE enrolments SET status = 'completed', completed_on = '2026-11-27'
                   WHERE programme_id = %s AND status = 'in progress'""", [programme_id])
        page.goto(base + "/reports")
        closed = page.locator(".report-programme").filter(
            has=page.get_by_role("heading", name="Accounting Fundamentals 2026", exact=True))
        expect(closed.get_by_role("link", name=re.compile(r"^Review "))).to_have_count(0)
        closed_completion = closed.locator(".report-latest-link")
        expect(closed_completion.locator("time")).to_have_attribute("datetime", "2026-11-27")
        closed_target = closed_completion.get_attribute("href").split("#", 1)[-1]
        closed_completion.press("Enter")
        expect(page.locator(f'[aria-labelledby="roster-completed"] [id="{closed_target}"]')).to_be_focused()
    finally:
        staff.close()
        context.close()
        cli.reset(urls["owner"])


@pytest.mark.parametrize("engine,width", (("chromium", 1440), ("chromium", 955), ("webkit", 390), ("firefox", 320)))
def test_report_check_compares_recorded_completion(portal, browsers, urls, engine, width):
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion="reduce")
    staff, _ = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        check = page.get_by_role("link", name="Check for updates", exact=True)
        assert check.bounding_box()["height"] >= 44
        status = page.locator("[data-report-check-status]")
        role_changes = page.locator("[data-report-role-changes]")
        expect(role_changes).to_be_hidden()
        page.route("**/reports", lambda route: route.abort())
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        expect(page.get_by_role("link", name="Reload Reports")).to_be_visible()
        page.unroute("**/reports")
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(role_changes).to_be_hidden()
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html",
                                                             body="<main>Programme unavailable</main>"))
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        page.unroute("**/reports")
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        if engine == "chromium":
            redirects = []
            page.route("**/sign-in-test", lambda route: redirects.append(route.request.url) or route.abort())
            page.route("**/reports", lambda route: route.fulfill(status=302, headers={"Location": "/sign-in-test"}))
            check.press("Enter")
            expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
            assert redirects == []
            page.unroute("**/reports")
            page.unroute("**/sign-in-test")
            check.press("Enter")
            expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(page.get_by_role("link", name="Show updated report")).to_be_hidden()
        no_script, _ = new_context(browsers(engine), portal, "a", width, javascript=False)
        try:
            fallback = no_script.new_page()
            fallback.goto(base + "/reports")
            for _ in range(2):
                with fallback.expect_navigation():
                    fallback.get_by_role("link", name="Check for updates", exact=True).press("Enter")
                expect(fallback.get_by_role("heading", name="Accounting Fundamentals 2026", exact=True)).to_be_visible()
        finally:
            no_script.close()
        admin = staff.new_page()
        admin.goto(base + "/admin")
        admin.locator("form[action='/admin/simulate-change'] button").click()
        expect(admin.locator("[data-swap='sync-upstream']")).to_contain_text("2")
        admin.locator("form[action='/admin/sync'] button").click()
        expect(admin.locator("[data-swap='sync-applied']")).to_contain_text("2")
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        table = page.get_by_role("table", name=re.compile(r"^Follow-up by role"))
        expect(table).to_be_visible()
        expect(table.get_by_role("columnheader")).to_have_text(["Role", "When opened", "Now"])
        expect(table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Finance Manager")).get_by_role("cell")).to_have_text(["1", "0"])
        recorded = page.get_by_role("link", name="Jack Jennings · completed 26 Nov 2026", exact=True)
        expect(recorded).to_be_visible()
        assert recorded.bounding_box()["height"] >= 44
        recorded_href = recorded.get_attribute("href")
        assert re.search(r"/programmes/[a-f0-9-]+#learner-[a-f0-9-]+$", recorded_href)
        result = context.new_page()
        result.goto(base + recorded_href)
        target = result.locator("#" + recorded_href.split("#", 1)[1])
        expect(target).to_be_focused()
        expect(target).to_contain_text("Jack Jennings")
        expect(target.locator("time")).to_have_attribute("datetime", "2026-11-26")
        result.close()
        previous = page.locator(".report-worklist-person").filter(has_text="Jack Jennings")
        previous_href = previous.get_attribute("href")
        previous.evaluate("link => link.setAttribute('href', '/people/00000000-0000-0000-0000-000000000000')")
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(recorded).to_have_count(0)
        previous.evaluate("(link, href) => link.setAttribute('href', href)", previous_href)
        check.press("Enter")
        expect(recorded).to_be_visible()
        fresh_html = page.request.get(base + "/reports").text()
        invalid_roles = page.evaluate("""html => {
            const document = new DOMParser().parseFromString(html, 'text/html');
            document.querySelector('.report-programme--priority')
              .setAttribute('data-report-role-counts', 'invalid');
            return '<!doctype html>' + document.documentElement.outerHTML;
        }""", fresh_html)
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html", body=invalid_roles))
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(role_changes).to_be_hidden()
        page.unroute("**/reports")
        check.press("Enter")
        expect(table).to_be_visible()

        forged_html = page.evaluate("""html => {
            const document = new DOMParser().parseFromString(html, 'text/html');
            document.querySelector('.report-programme--priority .report-latest-link')
              .setAttribute('href', 'https://example.invalid/record');
            return '<!doctype html>' + document.documentElement.outerHTML;
        }""", fresh_html)
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html", body=forged_html))
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(recorded).to_have_count(0)
        page.unroute("**/reports")
        check.press("Enter")
        expect(recorded).to_be_visible()
        expect(page.locator(".report-programme--priority .report-latest-link")).to_contain_text("Isla Cole")
        updated = page.get_by_role("link", name="Show updated report")
        assert updated.bounding_box()["height"] >= 43.95
        assert updated.evaluate("link => link.scrollWidth <= link.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth") == width
        page.screenshot(path=SCREENSHOTS / f"report-check-{width}-{engine}.png", full_page=True)
        updated.press("Enter")
        expect(page.locator(".report-programme--priority .report-latest-link")).to_contain_text("Jack Jennings")
        expect(role_changes).to_be_hidden()
    finally:
        staff.close()
        context.close()
        cli.reset(urls["owner"])


def test_report_check_shows_role_changes_when_completion_total_is_unchanged(portal, browsers, urls):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce")
    programme_id = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    jack_id = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    femi_id = "e7c99e14-703c-4848-8b7d-359c924db775"
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        check = page.get_by_role("link", name="Check for updates", exact=True)
        role_changes = page.locator("[data-report-role-changes]")
        expect(role_changes).to_be_hidden()

        # Jack finishes and Femi returns to training. The overall completion count stays seven.
        with connect(urls["owner"]) as conn, as_ops(conn):
            updated = conn.execute(
                """UPDATE enrolments SET
                     status = CASE WHEN person_id = %s THEN 'completed' ELSE 'in progress' END,
                     completed_on = CASE WHEN person_id = %s THEN DATE '2026-11-26' ELSE NULL END
                   WHERE programme_id = %s AND person_id IN (%s, %s)""",
                [jack_id, jack_id, programme_id, jack_id, femi_id],
            )
            assert updated.rowcount == 2

        check.press("Enter")
        status = page.locator("[data-report-check-status]")
        expect(status).to_have_text("Overall completion is unchanged. Follow-up changed by role.")
        table = page.get_by_role("table", name=re.compile(r"^Follow-up by role"))
        expect(table).to_be_visible()
        expect(table.get_by_role("columnheader")).to_have_text(["Role", "When opened", "Now"])
        manager = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Finance Manager"))
        trainee = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Trainee Solicitor"))
        expect(manager.get_by_role("cell")).to_have_text(["1", "0"])
        expect(trainee.get_by_role("cell")).to_have_text(["0", "1"])
        expect(page.get_by_role("link", name="Show updated report")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == 390

        # A failed retry must not leave an earlier comparison on screen.
        page.route("**/reports", lambda route: route.abort())
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        expect(role_changes).to_be_hidden()
        expect(page.locator("[data-report-opened-roles]")).to_be_visible()
        page.unroute("**/reports")
        check.press("Enter")
        expect(table).to_be_visible()

        fresh_html = page.request.get(base + "/reports").text()
        incomplete_html = re.sub(r' data-report-role-counts="[^"]+"', "", fresh_html)
        assert incomplete_html != fresh_html
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html",
                                                             body=incomplete_html))
        check.press("Enter")
        expect(status).to_have_text("Overall completion is unchanged. Current follow-up counts could not be checked.")
        expect(role_changes).to_be_hidden()
        expect(page.locator("[data-report-opened-roles]")).to_be_visible()
        expect(page.locator("[data-report-opened-figures]")).to_be_visible()
        page.unroute("**/reports")

        page.get_by_role("link", name="Show updated report").press("Enter")
        expect(role_changes).to_be_hidden()
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(role_changes).to_be_hidden()
    finally:
        context.close()
        cli.reset(urls["owner"])


@pytest.mark.parametrize("engine,width,javascript", [(engine, 390, True) for engine in ENGINES] + [("chromium", 320, False)])
@pytest.mark.parametrize("group", ("in-progress", "completed", "direct"))
def test_point_of_contact_returns_to_the_learner(portal, browsers, engine, width, javascript, group):
    """From a learner's Point of contact to the contact page and back, by its back link and by browser Back: the
    learner page comes back at #provider-contact with that link focused (on screen, without JavaScript)."""
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion="reduce", javascript=javascript)
    try:
        page = context.new_page()
        if group == "direct":
            page.goto(base + portal["learner"] + "?view=learners")
        else:
            page.goto(base + "/reports")
            page.locator(f'a[href$="#roster-{group}"]').first.press("Enter")
            page.locator(f'[aria-labelledby="roster-{group}"] a.learning-roster-row').first.press("Enter")
        trigger = page.locator("#provider-contact")
        expect(page.get_by_role("region", name="Point of contact").locator("#provider-contact")).to_have_count(1)
        expect(trigger).to_have_attribute("aria-label", re.compile(r"^Contact \S"))
        return_url = page.url.split("#", 1)[0] + "#provider-contact"
        provider_url = base + trigger.get_attribute("href")
        trigger.press("Enter")
        expect(page).to_have_url(provider_url)
        page.locator("a.back-link").press("Enter")
        expect(page).to_have_url(return_url)
        expect(trigger).to_be_in_viewport()
        if javascript:
            expect(trigger).to_be_focused()

        trigger.press("Enter")
        expect(page).to_have_url(provider_url)
        page.go_back()
        expect(page).to_have_url(return_url)
        expect(trigger).to_be_in_viewport()
        if javascript:
            expect(trigger).to_be_focused()
    finally:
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
        member = page.locator(f"[data-live='members'] > {row}")
        expect(member.locator("details.access-details")).not_to_have_attribute("open", "")
        member.locator("summary").click()
        member.locator("input[name='kind']").check()
        member.evaluate("el => window.__savedAccessRow = el")
        member.get_by_role("button", name=f"Save access for object ID {newcomer}").click()
        page.wait_for_function("key => document.querySelector(`[data-live='members'] > [data-key='${key}']`) !== window.__savedAccessRow", arg=user_id, timeout=5000)
        expect(member.locator("details.access-details")).to_have_attribute("open", "")
        expect(member.get_by_text(newcomer, exact=True)).to_be_visible()
        expect(member.locator("input[name='kind']")).to_be_checked()
        page.wait_for_timeout(500)
        travelled = [a for a in page.evaluate("window.__animations") if a["name"] == "transform" and "live" in a["target"]]
        assert travelled, "the assigned row did not travel to its new place"

        # Simulate, then Sync now: busy bar, then the page updates in place.
        page.locator("form[action='/admin/simulate-change'] button").click()
        page.wait_for_function("() => document.querySelector(\"[data-swap='sync-upstream']\").textContent.includes('2')")
        sync_button = page.locator("form[action='/admin/sync'] button")
        side_time = page.locator("[data-swap='sync-updated'] time")
        side_before = side_time.get_attribute("datetime")
        page.wait_for_timeout(1100)  # stamps are to the second: make sure the sync's is a later one
        sync_button.click()
        assert "is-busy" in sync_button.get_attribute("class")
        page.wait_for_function("() => document.querySelector(\"[data-swap='sync-applied']\").textContent.includes('2')",
                               timeout=8000)
        page.wait_for_timeout(200)
        assert "is-busy" not in sync_button.get_attribute("class")
        assert page.locator("[data-live='sync-counts'] > .live-flash").count() >= 1, "changed counts did not flash"
        assert page.locator("[data-live='sync-changes'] > .live-arrive").count() >= 1, "new changes did not slide in"
        assert page.locator("[data-swap='sync-updated'].swap-in").count() == 1, "the Updated stamp was not replaced"
        assert side_time.get_attribute("datetime") > side_before, "the sync time did not advance"
        assert page.locator("[data-live='audit'] > [data-key] .audit-event").first.inner_text() == "Data update"

        # The audit list fills itself: another visitor's refusal arrives at the top within a few seconds.
        refused = urllib.request.Request(portal["url"] + "/", headers={"Cookie": f"{identity.LOCAL_COOKIE}=outsider"})
        with pytest.raises(urllib.error.HTTPError) as reply:
            urllib.request.urlopen(refused)
        assert reply.value.code == 403
        page.wait_for_function("() => document.querySelector(\"[data-live='audit'] > [data-key]\").textContent.includes('Tenant refused')",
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


@pytest.mark.parametrize("width", (390, 806, 1440))
def test_order_references_and_dates_share_columns(portal, browsers, width):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        for path in ("/", "/orders"):
            page.goto(base + path)
            rows = page.locator(".catalogue-order-row")
            assert rows.count() >= 3
            for field in ("reference", "date"):
                positions = rows.locator(f".catalogue-order-{field}").evaluate_all(
                    """fields => fields.map(field => {
                        const content = [...field.childNodes].findLast(
                            node => node.nodeType === Node.TEXT_NODE && node.textContent.trim() ||
                                    node.nodeType === Node.ELEMENT_NODE && !node.matches('.visually-hidden')
                        );
                        const range = document.createRange();
                        range.selectNodeContents(content);
                        return range.getClientRects()[0].left;
                    })"""
                )
                assert len(positions) == rows.count()
                assert max(positions) - min(positions) < 1, (path, width, field, positions)
            assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()


# The lattice as drawn: the sheet (the wrap the band and the worksheet share), its two outer lines (drawn 1px outside
# it), the column divider (the main cell's right border), and where the page ends.
LATTICE = """
(() => {
  const box = node => node.getBoundingClientRect();
  const band = document.querySelector('.band'), bandWrap = document.querySelector('.band > .wrap');
  const sheet = document.querySelector('.worksheet > .wrap'), main = document.querySelector('.sheet-main');
  const figures = document.querySelector('.figures'), head = document.querySelector('.head');
  const heads = ['.sheet-main', '.sheet-aside'].map(column => {
    const head = document.querySelector(column + ' > .sheet-section .sheet-head');
    return head ? [box(head).top, box(head).bottom] : null;
  });
  return {
    pageBottom: document.documentElement.scrollHeight - scrollY,
    bandTop: box(bandWrap).top, bandBottom: box(band).bottom, bandWrapBottom: box(bandWrap).bottom,
    bandLeft: box(bandWrap).left, bandRight: box(bandWrap).right, bandLines: getComputedStyle(bandWrap).boxShadow,
    sheetLeft: box(sheet).left, sheetRight: box(sheet).right, sheetTop: box(sheet).top, sheetBottom: box(sheet).bottom,
    sheetLines: getComputedStyle(sheet).boxShadow,
    divider: main ? box(main).right : null, dividerWidth: main ? parseFloat(getComputedStyle(main).borderRightWidth) : 0,
    mainBottom: main ? box(main).bottom : null,
    asideLeft: document.querySelector('.sheet-aside') ? box(document.querySelector('.sheet-aside')).left : null,
    figuresLeft: figures ? box(figures).left : null, figuresRight: figures ? box(figures).right : null,
    figuresBottom: figures ? box(figures).bottom : null, figureCount: document.querySelectorAll('.figures .figure').length,
    headHeight: box(head).height, headBottom: box(head).bottom, headAlone: head.classList.contains('head-alone'),
    scrollWidth: document.documentElement.scrollWidth,
    heads,
  };
})()
"""

# Contrast of the small capitals (parent line, column labels, group rows, month letters) on what is behind them.
KICKER_CONTRAST = """
(selector => {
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
  return [...document.querySelectorAll(selector)].filter(node => node.getBoundingClientRect().width).map(node => {
    const target = node.querySelector('a') || node;
    const backgrounds = [getComputedStyle(document.documentElement).backgroundColor];
    const chain = [];
    for (let up = target; up && up !== document.documentElement; up = up.parentElement) chain.unshift(up);
    for (const up of chain) backgrounds.push(getComputedStyle(up).backgroundColor);
    const [light, dark] = [luminance(composite(backgrounds)), luminance(composite([...backgrounds, getComputedStyle(target).color]))]
      .sort((a, b) => b - a);
    const style = getComputedStyle(node);
    return { text: node.textContent.trim().slice(0, 20), ratio: (light + 0.05) / (dark + 0.05),
             caps: style.textTransform, size: parseFloat(style.fontSize),
             family: style.fontFamily, bodyFamily: getComputedStyle(document.body).fontFamily };
  });
})
"""


@pytest.mark.parametrize("width", (1440, 1920))
def test_skeleton_holds_every_page_on_one_grid(portal, browsers, width):
    """The page is one ruled sheet. No page head carries a data stamp. The band is one height on the five root pages and on every record page (order,
    programme, learner); an organisation contact's profile has the head alone in its band, as a service page does. The two outer lines are at the same x on every page, run from the top
    of the page through the band to its foot, and sit 12px outside the 1128px grid; the column divider is at the same
    x on every page on the skeleton and reaches the foot; the four figures end on the band's edge with their rule
    from line to line; main and side heading lines start directly under the band at one y; every text edge is 24px
    inside its line; every twelve-month chart is one row; the sheet is centred beside the rail."""
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + portal["programme"])
        programme_learner = page.locator(".learning-roster-row").first.get_attribute("href")
        bands, lines, dividers = set(), set(), set()
        paths = ("/", "/orders", "/products", "/people", "/reports", portal["order"], portal["programme"],
                 programme_learner, portal["learner"], portal["contact"], portal["course"])
        skeleton_pages = ("/", "/orders", "/products", "/people", "/reports", portal["order"], portal["programme"],
                          programme_learner, portal["learner"], portal["contact"], portal["course"])
        left_text = lambda selector: page.locator(selector).evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().left)")
        for path in paths:
            page.goto(base + path)
            assert page.evaluate(CLIPPED_TEXT) == [], path
            # The head has no data stamp beside or under the title.
            assert page.locator(".head > :not(.head-text)").count() == 0, path
            assert not re.search(r"Connected|synced|last updated|out of date", page.locator(".head").inner_text()), path
            if path in ("/", "/orders", "/products", "/people", "/reports"):
                expect(page.locator(".head-parent")).to_have_count(0)
            sheet = page.evaluate(LATTICE)
            head_alone = path == portal["contact"]
            if head_alone:
                # A contact is not in training: the band holds the head alone, its edge 20px under the head.
                assert sheet["figureCount"] == 0 and sheet["headAlone"], path
                assert abs(sheet["bandWrapBottom"] - sheet["headBottom"] - 20) < 1, (path, sheet)
            else:
                bands.add(round(page.locator(".band").bounding_box()["height"], 1))
                assert sheet["figureCount"] == 4 and not sheet["headAlone"], path
            # The outer lines: one x through band and worksheet, drawn from the top of the page to its foot.
            assert abs(sheet["bandLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["bandRight"] - sheet["sheetRight"]) < 1, path
            assert sheet["bandLines"] != "none" and sheet["sheetLines"] != "none", path
            assert abs(sheet["bandTop"]) < 1 and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, (path, sheet)
            lines.add((round(sheet["sheetLeft"], 1), round(sheet["sheetRight"], 1)))
            # The figures: their rule runs from line to line and the row ends on the band's edge.
            if not head_alone:
                assert abs(sheet["figuresLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["figuresRight"] - sheet["sheetRight"]) < 1, path
                assert abs(sheet["figuresBottom"] - sheet["bandWrapBottom"]) < 1, (path, sheet)
            # Text 24px inside the line: page head and every figure's label.
            for selector in (".head-parent", ".head-title", ".figure:first-child .figure-label"):
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in left_text(selector)), (path, selector)
            figure_labels = left_text(".figure .figure-label")
            figure_cells = page.locator(".figure").evaluate_all("nodes => nodes.map(node => node.getBoundingClientRect().left)")
            assert all(abs(label - cell - 24) < 1 for label, cell in zip(figure_labels, figure_cells)), path
            if path in skeleton_pages:
                # The divider: one x, reaching the foot; the side column starts on its far side.
                assert sheet["dividerWidth"] == 1 and abs(sheet["mainBottom"] - sheet["sheetBottom"]) < 1, path
                dividers.add(round(sheet["divider"], 1))
                assert abs(sheet["asideLeft"] - sheet["divider"]) < 1, path
                # Heading lines start directly under the band, at one y in both columns.
                (main_top, main_bottom), (aside_top, aside_bottom) = sheet["heads"]
                assert abs(main_top - sheet["sheetTop"]) < 1 and abs(main_top - aside_top) < 1, (path, sheet["heads"])
                assert abs(main_bottom - aside_bottom) < 1, (path, sheet["heads"])
                # Section rules run from line to line; every heading is 24px inside its line.
                assert all(abs(x - sheet["sheetLeft"]) < 1 for x in left_text(".sheet-main > .sheet-section")), path
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in left_text(".sheet-main .sheet-title")), path
                aside_titles = left_text(".sheet-aside > .sheet-section .sheet-title")
                assert aside_titles and all(abs(x - sheet["divider"] - 24) < 1 for x in aside_titles), (path, aside_titles)
                # Register cells: the first column's text (inside the cell's own padding) is on the same edge.
                cells = page.locator(".sheet-main :is(.register-head, .register a.register-row) > :first-child").evaluate_all(
                    "nodes => nodes.filter(node => node.getBoundingClientRect().width)"
                    ".map(node => node.getBoundingClientRect().left + parseFloat(getComputedStyle(node).paddingLeft))")
                # A role's learners sit one step (24px) further in, under the role's own row.
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 or abs(x - sheet["sheetLeft"] - 48) < 1 for x in cells), (path, cells)
            for chart in page.locator(".activity-months").all():
                assert chart.locator(".activity-month").count() == 12, path
                assert len({round(y) for y in chart.locator(".activity-month").evaluate_all(
                    "nodes => nodes.map(node => node.getBoundingClientRect().top)")}) == 1, path
            if path == "/reports":
                programme = page.locator("a.report-programme-link").first
                expect(programme).to_have_accessible_name("View programme")
                expect(programme).to_have_accessible_description(re.compile(r"\S"))
                assert page.locator(".activity-months").count() == 2
            if path == "/":
                attendance = page.locator(".figure-linked .figure-link")
                expect(attendance).to_have_attribute("href", "/reports#attendance")
                figure_box = page.locator(".figure-linked").bounding_box()
                link_box = attendance.bounding_box()
                # The link covers the whole figure inside the divider on its right.
                assert abs(figure_box["width"] - 1 - link_box["width"]) < 1 and abs(figure_box["height"] - link_box["height"]) < 1
        assert len(bands) == 1, bands
        assert len(lines) == 1, lines
        assert len(dividers) == 1, dividers
        left, right = lines.pop()
        # The grid's columns do not move: the main cell is eight columns plus half a gutter and the 12px to the line.
        assert abs(dividers.pop() - left - (8 * 72 + 7 * 24 + 12 + 12)) < 1
        rail_right = page.locator(".sidebar").bounding_box()["width"]
        assert abs((left - rail_right) - (width - right)) < 1
        assert right - left <= 1128 + 24
    finally:
        context.close()


# The two band forms. Data pages carry the head and four figures; service pages carry the head alone.
# An organisation contact's profile is the person page without figures: a contact is not in training.
DATA_PAGES = ("overview", "overview-two-customers", "orders", "order-detail", "learner-detail", "programme-detail",
              "course-detail", "products", "people", "reports", "admin")
SERVICE_PAGES = tuple(name for name in PAGES if name not in DATA_PAGES)


@pytest.mark.parametrize("width", (1440,))
def test_every_page_is_one_ruled_sheet(portal, browsers, width):
    """Every page on the site, signed in or not, with the rail or without it, is the same ruled sheet: two outer lines
    1152px apart that run from the top of the page to its foot through the band, one head height, the column divider
    eight columns in and reaching the foot, text 24px inside its line, and exactly one of the two band forms (head and
    four figures ending on the band's edge, or the head alone with the band's edge 20px under it)."""
    heights, widths, rail_lines, public_lines = set(), set(), set(), set()
    for name, (who, path, _status) in PAGES.items():
        context, base = new_context(browsers("chromium"), portal, who, width, reduced_motion="reduce")
        try:
            page, _response = open_page(context, base, portal, path)
            settle(page)
            sheet = page.evaluate(LATTICE)
            # A status page is one narrow column, sheet and band, centred; it has no side column and no divider.
            narrow = page.locator(".sheet-grid-single").count() > 0
            # The outer lines: drawn on band and worksheet at one x, from the top of the page to its foot.
            assert sheet["bandLines"] != "none" and sheet["sheetLines"] != "none", name
            assert abs(sheet["bandLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["bandRight"] - sheet["sheetRight"]) < 1, name
            assert abs(sheet["bandTop"]) < 1 and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, (name, sheet)
            if narrow:
                assert sheet["sheetRight"] - sheet["sheetLeft"] < 1152 - 24, name
                if not page.locator(".sidebar").count():
                    assert abs(sheet["sheetLeft"] - (width - sheet["sheetRight"])) < 1, name
            else:
                widths.add(round(sheet["sheetRight"] - sheet["sheetLeft"], 1))
                (rail_lines if page.locator(".sidebar").count() else public_lines).add((round(sheet["sheetLeft"], 1), round(sheet["sheetRight"], 1)))
            heights.add(round(sheet["headHeight"], 1))
            # The band form.
            if name in DATA_PAGES:
                assert sheet["figureCount"] == 4 and not sheet["headAlone"], name
                assert abs(sheet["figuresBottom"] - sheet["bandWrapBottom"]) < 1, (name, sheet)
            else:
                assert sheet["figureCount"] == 0 and sheet["headAlone"], name
                assert abs(sheet["bandWrapBottom"] - sheet["headBottom"] - 20) < 1, (name, sheet)
            # The divider: eight columns plus half a gutter and the 12px to the line, reaching the foot.
            assert (narrow or sheet["dividerWidth"] == 1) and abs(sheet["mainBottom"] - sheet["sheetBottom"]) < 1, name
            assert narrow or abs(sheet["divider"] - sheet["sheetLeft"] - (8 * 72 + 7 * 24 + 12 + 12)) < 1, name
            # Text 24px inside its line: the head, every main heading, every side heading inside the divider.
            lefts = lambda selector: page.locator(selector).evaluate_all(
                "nodes => nodes.filter(node => node.getBoundingClientRect().width).map(node => node.getBoundingClientRect().left)")
            for selector in (".head-parent", ".head-title", ".sheet-main > .sheet-section .sheet-title"):
                found = lefts(selector)
                assert (found or selector == ".head-parent" or narrow) and all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in found), (name, selector, found)
            assert all(abs(x - sheet["divider"] - 24) < 1 for x in lefts(".sheet-aside > .sheet-section .sheet-title")), name
            # Main and side heading lines start directly under the band.
            main_head, aside_head = sheet["heads"]
            assert narrow or abs(main_head[0] - sheet["sheetTop"]) < 1, name  # a status page opens with prose, not a heading
            if aside_head:
                assert abs(aside_head[0] - main_head[0]) < 1 and abs(aside_head[1] - main_head[1]) < 1, name
            assert sheet["scrollWidth"] == width, name
            # Images are limited to account photos and the assigned People portraits.
            assert page.locator("img:not(.account-avatar-photo):not(.people-portrait-photo), picture, video").count() == 0, name
            assert page.evaluate(CLIPPED_TEXT) == [], name
        finally:
            context.close()
    assert len(heights) == 1, heights
    assert len(widths) == 1 and widths.pop() <= 1128 + 24 + 1
    assert len(rail_lines) == 1 and len(public_lines) == 1, (rail_lines, public_lines)
    left, right = public_lines.pop()
    assert abs(left - (width - right)) < 1  # without the rail the sheet is centred


@pytest.mark.parametrize("width", (390, 320))
def test_every_page_fits_a_phone(portal, browsers, width):
    """On a phone every page is one column with no sideways scrolling, its text 16px from the screen edge, and the
    service pages keep the head alone in the band."""
    for name, (who, path, _status) in PAGES.items():
        context, base = new_context(browsers("chromium"), portal, who, width, reduced_motion="reduce")
        try:
            page, _response = open_page(context, base, portal, path)
            settle(page)
            sheet = page.evaluate(LATTICE)
            assert sheet["scrollWidth"] == width, name
            assert abs(page.locator(".head-title").bounding_box()["x"] - 16) < 1, name
            titles = page.locator(".sheet-title").evaluate_all(
                "nodes => nodes.filter(node => node.getBoundingClientRect().width).map(node => node.getBoundingClientRect().left)")
            # A status page is a short prose section with no heading of its own.
            assert (titles or name in SERVICE_PAGES) and all(abs(x - 16) < 1 for x in titles), (name, titles)
            assert (sheet["figureCount"] == 4) == (name in DATA_PAGES) and sheet["headAlone"] == (name in SERVICE_PAGES), name
            assert page.evaluate(CLIPPED_TEXT) == [], name
        finally:
            context.close()


@pytest.mark.parametrize("theme", THEMES)
def test_small_capitals_are_readable(portal, browsers, theme):
    """Small capitals use the body font at 12px, upper case, and reach 4.5:1 in both themes."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        selector = ".head-parent, .register-head > span, .register-group, .month-bars .activity-month-name"
        seen = set()
        for path in ("/", "/orders", "/people", portal["order"], portal["programme"]):
            page.goto(base + path)
            styles = page.evaluate("""() => {
              const family = getComputedStyle(document.body).fontFamily;
              const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              const mismatches = [];
              const combinations = new Set();
              for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (!node.textContent.trim()) continue;
                const element = node.parentElement;
                if (!element || element.closest('script, style, svg, [hidden], [inert], .visually-hidden, .skip-link')) continue;
                if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
                const range = document.createRange();
                range.selectNode(node);
                if (![...range.getClientRects()].some(rect => rect.width > 0 && rect.height > 0)) continue;
                const style = getComputedStyle(element);
                const size = parseFloat(style.fontSize);
                const weight = Number(style.fontWeight);
                combinations.add(`${size}/${weight}`);
                if (style.fontFamily !== family || ![400, 600].includes(weight)
                    || ![12, 14, 22, 28].includes(size)) {
                  mismatches.push({text: node.textContent.trim().slice(0, 40),
                    family: style.fontFamily, size: style.fontSize, weight: style.fontWeight});
                }
              }
              return {mismatches, combinations: [...combinations]};
            }""")
            assert not styles["mismatches"], (path, styles["mismatches"])
            if path == "/":
                assert set(styles["combinations"]) == {"12/400", "12/600", "14/400", "14/600", "22/600", "28/600"}
            for kicker in page.evaluate(KICKER_CONTRAST + f"({json.dumps(selector)})"):
                if not kicker["text"]:
                    continue
                assert kicker["caps"] == "uppercase" and kicker["size"] == 12, (path, kicker)
                assert kicker["family"] == kicker["bodyFamily"], (path, kicker)
                assert kicker["ratio"] >= 4.5, (path, theme, kicker)
                seen.add(kicker["text"][:6])
        assert len(seen) >= 6, seen
    finally:
        context.close()


@pytest.mark.parametrize("width", (390, 768, 820))
def test_narrow_skeleton_stacks_the_same_zones(portal, browsers, width):
    """Below 1024px one column, the side column opened by its own rule; below 768px the figures go two by two, there
    are no outer lines (the screen edges are the lines) and text sits 16px in."""
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        for path in ("/", "/orders", portal["order"], "/reports", "/people", portal["programme"], portal["learner"],
                     portal["contact"]):
            page.goto(base + path)
            figures = page.locator(".figures .figure").evaluate_all(
                "nodes => nodes.map(node => [node.getBoundingClientRect().left, node.getBoundingClientRect().top])")
            rows = {round(top) for _left, top in figures}
            head_alone = path == portal["contact"]  # a contact is not in training: the head alone, no figures
            assert len(rows) == (0 if head_alone else 2 if width < 768 else 1), (path, figures)
            assert page.evaluate(LATTICE)["headAlone"] == head_alone, path
            assert page.locator(".figure-label").evaluate_all(
                "labels => labels.every(label => label.scrollWidth <= label.clientWidth + 1)"
            ), path
            main = page.locator(".sheet-main").bounding_box()
            aside = page.locator(".sheet-aside").bounding_box()
            assert abs(main["x"] - aside["x"]) < 1 and aside["y"] > main["y"], path
            assert page.locator(".sheet-aside").evaluate("node => parseFloat(getComputedStyle(node).borderTopWidth)") == 1, path
            sheet = page.evaluate(LATTICE)
            if width < 768:
                assert (head_alone or abs(sheet["figuresLeft"]) < 1) and sheet["sheetLines"] == "none", path
                assert abs(page.locator(".head-title").bounding_box()["x"] - 16) < 1, path
            else:
                assert sheet["sheetLines"] != "none" and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, path
                assert abs(page.locator(".head-title").bounding_box()["x"] - sheet["sheetLeft"] - 24) < 1, path
            for chart in page.locator(".activity-months").all():
                assert len({round(y) for y in chart.locator(".activity-month").evaluate_all(
                    "nodes => nodes.map(node => node.getBoundingClientRect().top)")}) == 1, path
            assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()


@pytest.mark.parametrize("preference", ("no-preference", "reduce"))
def test_support_details_keyboard_fold_respects_motion_preference(portal, browsers, preference):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion=preference)
    try:
        page = context.new_page()
        page.goto(base + "/me")
        disclosure = page.locator(".service-account-identifiers")
        summary = disclosure.locator("summary")
        settle(page)
        summary.focus()
        closed = disclosure.bounding_box()["height"]

        def sample_toggle():
            disclosure.evaluate("""details => {
                window.foldHeights = new Promise(resolve => {
                    details.querySelector('summary').addEventListener('click', () => {
                        const end = performance.now() + 380;
                        const heights = [];
                        function frame() {
                            heights.push(details.getBoundingClientRect().height);
                            if (performance.now() < end) requestAnimationFrame(frame);
                            else resolve(heights);
                        }
                        requestAnimationFrame(frame);
                    }, {once: true});
                });
            }""")
            summary.press("Enter")
            return page.evaluate("window.foldHeights")

        opening = sample_toggle()
        opened = opening[-1]
        assert opened > closed
        expect(disclosure.locator("dl")).to_be_visible()
        expect(summary).to_be_focused()
        closing = sample_toggle()
        assert closing[-1] == closed
        assert not disclosure.evaluate("details => details.open")
        if preference == "reduce":
            assert set(opening) == {opened} and set(closing) == {closed}
        else:
            assert any(closed < height < opened for height in opening)
            assert any(closed < height < opened for height in closing)
    finally:
        context.close()


@pytest.mark.parametrize("width", (320, 955))
def test_roster_columns_align_across_groups(portal, browsers, width):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        programme = page.locator("a.report-programme-link").first.get_attribute("href")
        page.goto(base + programme)
        groups = page.locator(".roster-group")
        assert groups.count() >= 2
        rows = groups.locator(".learning-roster-row").count()
        # Attendance and Score keep one right edge on every row of every group (and under the column labels).
        for cell, label in ((".roster-attendance", 4), (".roster-score", 5)):
            positions = groups.locator(cell).evaluate_all(
                "cells => cells.map(cell => cell.getBoundingClientRect().right)"
            )
            if width >= 1024:
                positions += page.locator(f".roster-head > span:nth-child({label})").evaluate_all(
                    "cells => cells.map(cell => cell.getBoundingClientRect().right)")
            assert len(positions) == rows + (1 if width >= 1024 else 0)
            assert max(positions) - min(positions) < 1, (width, cell, positions)
        arrows = groups.locator(".learning-roster-row .record-chevron").evaluate_all(
            "icons => icons.map(icon => icon.getBoundingClientRect().right)"
        )
        assert len(arrows) == rows and max(arrows) - min(arrows) < 1
        assert page.evaluate("document.documentElement.scrollWidth") == width
        if width == 320:
            scroll, shift = groups.locator(".learning-roster-row").first.evaluate("""async row => {
                const offset = () => row.getBoundingClientRect().top + window.scrollY;
                const before = offset();
                window.scrollTo(0, before - 100);
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return [window.scrollY, offset() - before];
            }""")
            assert scroll > 0 and abs(shift) < 1, (scroll, shift)
    finally:
        context.close()


@pytest.mark.parametrize("width", (320, 955, 1440))
def test_detail_values_follow_fixed_columns(portal, browsers, width):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + portal["order"])
        # The line amounts share one right edge at every width (the fixture order has two lines), and a long amount
        # stays on one line at the edge the other line's amount keeps.
        amounts = page.locator(".catalogue-line-amount")
        amount_edges = amounts.evaluate_all("cells => cells.map(cell => cell.getBoundingClientRect().right)")
        assert len(amount_edges) >= 2
        assert max(amount_edges) - min(amount_edges) < 1, (width, amount_edges)
        long_amount = amounts.first.evaluate(
            """value => {
                value.textContent = '£1,234,567';
                const range = document.createRange();
                range.selectNodeContents(value);
                return { lines: range.getClientRects().length, right: value.getBoundingClientRect().right };
            }"""
        )
        assert long_amount["lines"] == 1
        assert abs(long_amount["right"] - amount_edges[-1]) < 1
        assert page.evaluate("document.documentElement.scrollWidth") == width

        page.goto(base + "/me")
        page.get_by_text("Support details", exact=True).click()
        # The account's facts and its support details share one value column, and the disclosure's chevron sits on
        # the section's right text edge like every action row's.
        identity = page.get_by_role("region", name="Account details")
        values = identity.locator(".sheet-facts dd")
        value_edges = values.evaluate_all("cells => cells.map(cell => cell.getBoundingClientRect().left)")
        assert len(value_edges) == 4  # name, access and the two IDs: the organisation is named in the page head
        assert max(value_edges) - min(value_edges) < 1, (width, value_edges)
        section = identity.bounding_box()
        disclosure = page.locator(".service-account-identifiers summary .record-chevron").bounding_box()
        pad = 16 if width < 768 else 24
        assert abs(section["x"] + section["width"] - pad - disclosure["x"] - disclosure["width"]) < 1
        expect(identity.locator(".account-photo")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_interactive_surfaces_share_the_hover_feedback(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        probes = {
            "/admin": ('.nav-item[href="/orders"]', ".access-details > summary", ".access-choice", ".sheet-button"),
            "/people": (".people-view", ".register-people .register-row"),
            "/products": (".register-products a.register-row",),
            portal["programme"]: (".roster-views a",),
            "/faq": (".faq-question > summary",),
            "/": (".figure-link", ".sheet-link"),
        }
        for path, selectors in probes.items():
            page.goto(base + path)
            for selector in selectors:
                control = page.locator(selector).first
                control.scroll_into_view_if_needed()
                page.mouse.move(1, 1)
                bounds = control.bounding_box()
                resting = control.evaluate(HOVER_SURFACE)
                control.hover()
                page.wait_for_function(
                    f"([target, resting]) => JSON.stringify(({HOVER_SURFACE})(target)) !== JSON.stringify(resting)",
                    arg=[control.element_handle(), resting],
                    timeout=1200,
                )
                assert control.bounding_box() == bounds, (path, selector)
                if selector == ".roster-views a":
                    spacing = control.evaluate("""link => {
                        const bounds = link.getBoundingClientRect();
                        const range = document.createRange();
                        range.selectNodeContents(link);
                        const label = range.getBoundingClientRect();
                        const wash = getComputedStyle(link, "::after");
                        const outline = parseFloat(wash.outlineWidth);
                        return {
                            left: label.left - bounds.left - parseFloat(wash.left) + outline,
                            right: bounds.right - parseFloat(wash.right) + outline - label.right,
                            top: label.top - bounds.top - parseFloat(wash.top) + outline,
                            bottom: bounds.bottom - parseFloat(wash.bottom) + outline - label.bottom,
                            trimmed: parseFloat(wash.top) > outline && parseFloat(wash.bottom) > outline,
                        };
                    }""")
                    assert spacing.pop("trimmed") and min(spacing.values()) >= 4, spacing

        page.goto(base + "/people")
        search = page.locator("#people-search")
        page.mouse.move(1, 1)
        resting = search.evaluate(HOVER_SURFACE)
        search.hover()
        assert search.evaluate(HOVER_SURFACE) == resting
        search.focus()
        assert search.evaluate("""field => {
            const neutral = document.createElement('span');
            neutral.style.color = 'var(--text-2)';
            field.parentElement.append(neutral);
            const outline = getComputedStyle(field);
            const result = [outline.outlineColor === getComputedStyle(neutral).color, outline.outlineWidth];
            neutral.remove();
            return result;
        }""") == [True, "1px"]
    finally:
        context.close()


@pytest.mark.parametrize("theme", THEMES)
def test_order_hover_has_space_and_soft_corners_without_moving_content(portal, browsers, theme):
    """The hover tint stops 12px short of the lattice lines yet is wider than the words, with the 10px corners, and
    moves nothing; the row's hairline still reaches the lines."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        row = page.locator(".catalogue-order-row").first
        settle(page)
        title = row.locator(".catalogue-order-course")
        original_box = title.bounding_box()

        row.hover()
        settle(page)
        hover = row.evaluate("""row => {
            const paint = getComputedStyle(row, '::after');
            return { opacity: paint.opacity, radius: parseFloat(paint.borderTopLeftRadius),
                     left: parseFloat(paint.left), right: parseFloat(paint.right), top: parseFloat(paint.top) };
        }""")
        assert hover["opacity"] == "1"
        # The tint stops 12px short of the lines on both sides, and is still 12px wider than the words.
        assert hover["radius"] == 10 and hover["left"] == hover["right"] == 12 and hover["top"] == 0
        row_box = row.bounding_box()
        sheet = page.evaluate(LATTICE)
        assert abs(row_box["x"] - sheet["sheetLeft"]) < 1 and abs(row_box["x"] + row_box["width"] - (sheet["divider"] - 1)) < 1
        text_left = title.evaluate("cell => cell.getBoundingClientRect().left + parseFloat(getComputedStyle(cell).paddingLeft)")
        assert abs(text_left - (row_box["x"] + 12) - 12) < 1
        assert title.bounding_box() == original_box

        page.mouse.move(0, 0)
        settle(page)
        assert row.evaluate("row => getComputedStyle(row, '::after').opacity") == "0"
        assert page.evaluate("document.documentElement.scrollWidth") == 1440
    finally:
        context.close()


@pytest.mark.parametrize("engine,javascript", [(engine, True) for engine in ENGINES] + [("chromium", False)])
def test_paid_order_recorded_prices_and_return(portal, browsers, engine, javascript):
    context, base = new_context(browsers(engine), portal, "a", 390, reduced_motion="reduce", javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        toggle = page.get_by_role("checkbox", name="Show recorded unit prices")
        expect(toggle).not_to_be_checked()
        paid_order = page.locator(".catalogue-order-row").filter(has_text="SO-AAYVVX")
        values = paid_order.locator(".catalogue-purchase-unit-price")
        expect(values).to_have_count(2)
        assert all(not value.is_visible() for value in values.all())
        toggle.focus()
        page.keyboard.press("Space")
        expect(toggle).to_be_checked()
        assert sorted(value.inner_text() for value in values.all()) == ["£725 each", "£96 each · £1,728 line total"]
        order_url = base + paid_order.get_attribute("href")
        paid_order.focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(order_url)
        page.go_back()
        expect(page).to_have_url(base + "/orders")
        if javascript:
            expect(toggle).to_be_checked()
            expect(paid_order).to_be_focused()
        toggle.focus()
        if toggle.is_checked():
            page.keyboard.press("Space")
        assert all(not value.is_visible() for value in values.all())
    finally:
        context.close()


def test_paid_order_price_toggle_when_storage_is_unavailable(portal, browsers):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce")
    context.add_init_script("""Object.defineProperty(window, 'sessionStorage', {
        get() { throw new DOMException('Storage unavailable', 'SecurityError'); }
    });""")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        toggle = page.get_by_role("checkbox", name="Show recorded unit prices")
        toggle.focus()
        page.keyboard.press("Space")
        expect(toggle).to_be_checked()
        paid_order = page.locator(".catalogue-order-row").filter(has_text="SO-AAYVVX")
        prices = paid_order.locator(".catalogue-purchase-unit-price")
        assert sorted(price.inner_text() for price in prices.all()) == ["£725 each", "£96 each · £1,728 line total"]
        assert all(price.is_visible() for price in prices.all())
        page.keyboard.press("Space")
        assert all(not price.is_visible() for price in prices.all())
    finally:
        context.close()


COURSE_TOKENS = [f"--course-{n}" for n in range(1, 7)] + ["--course-other"]


@pytest.mark.parametrize("theme", THEMES)
def test_course_colours_reach_three_to_one(portal, browsers, theme):
    """Each course colour (a chart mark, never text) reaches 3:1 against the worksheet in both themes."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/")
        ratios = page.evaluate("""tokens => {
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 1;
          const context = canvas.getContext('2d', { willReadFrequently: true });
          const rgb = colour => { context.clearRect(0, 0, 1, 1); context.fillStyle = colour; context.fillRect(0, 0, 1, 1);
                                  return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3); };
          const luminance = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
                                   return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
          const probe = document.createElement('span');
          document.body.append(probe);
          const read = name => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
          const sheet = luminance(rgb(read('--worksheet')));
          return Object.fromEntries(tokens.map(name => {
            const [hi, lo] = [luminance(rgb(read(name))), sheet].sort((a, b) => b - a);
            return [name, (hi + 0.05) / (lo + 0.05)];
          }));
        }""", COURSE_TOKENS)
        assert len(set(page.evaluate("tokens => tokens.map(n => getComputedStyle(document.documentElement).getPropertyValue(n))",
                                     COURSE_TOKENS))) == len(COURSE_TOKENS), "course colours must differ"
        assert all(ratio >= 3 for ratio in ratios.values()), (theme, ratios)
    finally:
        context.close()


@pytest.fixture(scope="module")
def history_portal(urls, customers):
    """A second app on its own database, reset with PORTAL_DEMO_HISTORY=1 (a year of programmes, learners and
    orders on top of snapshot 1), with Maren as a member of customer A. Dropped afterwards."""
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    name = conninfo_to_dict(urls["app"])["dbname"] + "_year"
    app_url = make_conninfo(urls["app"], dbname=name)
    owner_url = make_conninfo(urls["owner"], dbname=name)

    def drop():
        with connect(urls["admin"]) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))

    drop()
    cli.bootstrap(urls["admin"], app_url, owner_url)
    cli.migrate(owner_url)
    before = os.environ.get("PORTAL_DEMO_HISTORY")
    os.environ["PORTAL_DEMO_HISTORY"] = "1"
    try:
        cli.reset(owner_url)
    finally:
        if before is None:
            os.environ.pop("PORTAL_DEMO_HISTORY")
        else:
            os.environ["PORTAL_DEMO_HISTORY"] = before
    object_id = str(uuid.uuid4())
    logs = pathlib.Path(tempfile.mkdtemp(prefix="design-year-"))
    server, url = start_app({"PORTAL_LOCAL_IDENTITY": f"a={ALLOWED_TENANT}:{object_id}:Maren",
                             "DATABASE_URL": app_url, "OWNER_DATABASE_URL": owner_url,
                             "PORTAL_DEMO_HISTORY": "1"}, logs / "portal.log")  # its own sync keeps the year
    try:
        request = urllib.request.Request(url + "/me", headers={"Cookie": f"{identity.LOCAL_COOKIE}=a"})
        try:
            urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError:
            pass  # not assigned yet: the visit has recorded the user, which is all it is for
        with connect(owner_url) as conn, as_ops(conn):
            customer = conn.execute("SELECT customer_id FROM customers WHERE name = %s",
                                    ["Larkspur & Vane LLP"]).fetchone()["customer_id"]
            user_id = conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [object_id]).fetchone()["user_id"]
            db.assign_user_to_customer(conn, user_id, customer)
        yield {"url": url, "header": principal_header(ALLOWED_TENANT, str(uuid.uuid4()), "Robin")}
    finally:
        server.terminate()
        server.wait(timeout=10)
        drop()


YEAR_SHAPE = """
() => {
  const box = node => node.getBoundingClientRect();
  // The lines a value's visible text takes (text for assistive technology only is left out).
  const lines = node => {
    const tops = new Set();
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = walker.nextNode(); text; text = walker.nextNode()) {
      if (!text.textContent.trim() || text.parentElement.closest('.visually-hidden')) continue;
      const range = document.createRange(); range.selectNodeContents(text);
      // A line is told by its baseline, so a figure's small unit beside its large number is still one line.
      const size = parseFloat(getComputedStyle(text.parentElement).fontSize);
      for (const rect of range.getClientRects()) if (rect.width) tops.add(Math.round((rect.bottom - 0.25 * size) / 4));
    }
    return tops.size;
  };
  const money = [...document.querySelectorAll('.sheet-split > strong, .figure-value, .catalogue-order-amount, .product-price, .sheet-meta')]
    .filter(node => node.textContent.includes('£') && box(node).width)
    .map(node => ({ text: node.textContent.trim(), lines: lines(node) }));
  const charts = [...document.querySelectorAll('.activity-months')].map(chart => {
    const months = [...chart.querySelectorAll(':scope > .activity-month')];
    return { months: months.length, rows: new Set(months.map(m => Math.round(box(m).top))).size };
  });
  const stacks = [...document.querySelectorAll('.course-bars .activity-month')].filter(m => m.querySelector('.activity-value')).map(m => ({
    printed: Number(m.querySelector('.activity-value').textContent.replace(/,/g, '')),
    parts: [...m.querySelectorAll('.course-part')].reduce((sum, part) => sum + Number(part.dataset.value), 0),
  }));
  const firstHead = column => { const head = document.querySelector(`${column} > .sheet-section:first-child .sheet-head`); return head ? box(head).bottom : null; };
  const heads = [...document.querySelectorAll('.sheet-head')].filter(h => box(h).width).map(h => Math.round(box(h).height));
  const courses = {};
  for (const node of document.querySelectorAll('.course-legend li[data-course], [data-course-name][data-course]')) {
    const name = node.dataset.courseName || node.textContent.trim();
    (courses[name] ||= new Set()).add(node.dataset.course);
  }
  return { scroll: document.documentElement.scrollWidth - innerWidth, money, charts, stacks, heads,
           main: firstHead('.sheet-main'), aside: firstHead('.sheet-aside'),
           courses: Object.fromEntries(Object.entries(courses).map(([k, v]) => [k, [...v]])) };
}
"""


@pytest.mark.parametrize("width", (1440, 390))
def test_a_year_of_records_holds_its_shape(history_portal, browsers, width):
    """With a year of records the pages keep their shape: no sideways scroll, every twelve-month chart is one row,
    no amount of money wraps, the side and main heading lines are level (desktop) and every heading is one line,
    each stacked bar's parts add up to the total printed over it, and a course has one colour on every page."""
    context, base = new_context(browsers("chromium"), history_portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        colours = {}
        for path in ("/", "/orders", "/products", "/reports"):
            page.goto(base + path)
            shape = page.evaluate(YEAR_SHAPE)
            assert shape["scroll"] <= 0, (path, width, shape["scroll"])
            # The completions chart lives on Reports only; Overview and Courses draw none.
            assert all(c["months"] == 12 and c["rows"] == 1 for c in shape["charts"]), (path, shape["charts"])
            assert shape["charts"] or path in ("/", "/products"), (path, shape["charts"])
            assert all(m["lines"] == 1 for m in shape["money"]), (path, width, shape["money"])
            assert all(s["printed"] == s["parts"] for s in shape["stacks"]), (path, shape["stacks"])
            if path not in ("/", "/products"):
                assert len(shape["stacks"]) >= 6, (path, "the year should fill the chart", shape["stacks"])
            if width >= 1024:
                assert shape["main"] is not None and shape["aside"] is not None, path
                assert abs(shape["main"] - shape["aside"]) < 1, (path, shape["main"], shape["aside"])
                assert all(height == 48 for height in shape["heads"]), (path, shape["heads"])
            for name, tokens in shape["courses"].items():
                colours.setdefault(name, {})[path] = tokens
        assert colours, "no course colours found"
        for name, by_page in colours.items():
            assert len({token for tokens in by_page.values() for token in tokens}) == 1, (name, by_page)
        shared = [name for name, by_page in colours.items() if len(by_page) == 3]  # Overview draws no course colours
        assert len(shared) >= 3, colours
    finally:
        context.close()


PEOPLE_SHAPE = """
() => {
  const visible = node => node.getClientRects().length > 0;
  const groups = [...document.querySelectorAll('.people-group-title')].filter(visible)
    .map(node => node.firstChild.textContent.trim());
  const heads = [...document.querySelectorAll('.register-people .register-head > span')].filter(visible)
    .map(node => { const range = document.createRange(); range.selectNodeContents(node);
                   return [...range.getClientRects()].filter(rect => rect.width).length <= 1; });
  const rows = [...document.querySelectorAll('.register-people .register-row')].filter(visible);
  const heights = rows.filter(row => !row.querySelector('.people-role'))
    .map(row => Math.round(row.getBoundingClientRect().height));
  return { scroll: document.documentElement.scrollWidth - innerWidth, groups, heads, heights, rows: rows.length };
}
"""


@pytest.mark.parametrize("width", (1440, 390))
def test_people_with_a_year_of_records(history_portal, browsers, width):
    """People with a year of records: learners split by role, alphabetical, under the contacts; nothing scrolls
    sideways; column labels stay on one line; a status in Latest does not make its row taller than a date does; live
    search leaves only the groups that still have rows."""
    context, base = new_context(browsers("chromium"), history_portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        shape = page.evaluate(PEOPLE_SHAPE)
        assert shape["scroll"] <= 0, shape["scroll"]
        assert shape["groups"][0] == "Organisation contacts", shape["groups"]
        roles = shape["groups"][1:]
        assert len(roles) >= 5 and roles == sorted(roles, key=str.casefold), roles
        assert all(shape["heads"]), shape["heads"]
        assert len(set(shape["heights"])) == 1, sorted(set(shape["heights"]))
        page.fill("#people-search", roles[0])
        page.wait_for_function("name => [...document.querySelectorAll('.people-group-title')]"
                               ".map(n => n.firstChild.textContent.trim()).join('|') === name",
                               arg=roles[0])  # the contacts group has no row for a role, so it goes too
        assert page.evaluate(PEOPLE_SHAPE)["rows"] >= 1
    finally:
        context.close()


# ---------------------------------------------------------------------------
# One customer per page: nothing a background request or a restored page brings may belong to another customer
# ---------------------------------------------------------------------------

def customer_names(urls, customers):
    with connect(urls["owner"]) as conn, as_ops(conn):
        return {letter: conn.execute("SELECT name FROM customers WHERE customer_id = %s",
                                     [customers[letter]]).fetchone()["name"] for letter in "AB"}


def switch_elsewhere(context, base, customer_id):
    """The same person switches in another tab: the same sign-in, a same-origin form post."""
    reply = context.request.post(base + "/switch", form={"customer_id": str(customer_id), "return_to": "/"},
                                 headers={"Origin": base}, max_redirects=0)
    assert reply.status == 303


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_status_counts_the_rows_left(portal, browsers, engine):
    """The status read to screen readers counts the rows the live search left, not the rows it moved out of its
    reply (which always came to none)."""
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        page.locator("#people-search").press_sequentially("an")
        status = page.locator("[data-people-search-status]")
        expect(status).to_have_text(re.compile(r"^[1-9][0-9]* results?$"))
        shown = page.locator(".learning-person-row").count()
        expect(status).to_have_text(f"{shown} result" + ("" if shown == 1 else "s"))
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_after_a_switch_in_another_tab_reloads_the_whole_page(portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        settle(page)
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        switch_elsewhere(context, base, customers["B"])
        page.locator("#people-search").press_sequentially("a")
        # The results now come from B, so the heading, the figures and everything else must be B's too.
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"], timeout=8000)
        assert names["A"] not in page.locator("main").text_content()
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_reports_check_for_updates_after_a_switch_in_another_tab_reloads_the_whole_page(
        portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        settle(page)
        check = page.locator("[data-report-check]")
        if check.count() == 0:
            pytest.skip("customer A has no running programme to check")
        switch_elsewhere(context, base, customers["B"])
        check.click()
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"], timeout=8000)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


RESTORE = """persisted => {
  window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
  if (persisted) window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
}"""
SHOWN = "() => getComputedStyle(document.querySelector('main')).visibility === 'visible'"


@pytest.mark.parametrize("engine", ENGINES)
def test_a_page_restored_from_the_back_forward_cache_shows_nothing_until_confirmed(
        portal, browsers, urls, customers, engine):
    """The browser's own back/forward cache cannot be forced in every engine, so its two events are sent by hand:
    the page as the cache keeps it after pagehide, then as it comes back with pageshow."""
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        settle(page)
        # Still A's: hidden while it is in the cache, shown again once a fresh request confirms A, with no reload.
        page.evaluate("window.__sameDocument = true")
        page.evaluate(RESTORE, False)
        assert not page.evaluate(SHOWN), "a page put into the cache keeps its customer's records visible"
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        page.wait_for_function(SHOWN, timeout=8000)
        assert page.evaluate("window.__sameDocument === true"), "an unchanged customer must not reload the page"
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        # Switched to B in another tab while the page was cached: it reloads and shows B, never A's orders.
        page.evaluate(RESTORE, False)
        switch_elsewhere(context, base, customers["B"])
        with page.expect_navigation():
            page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"])
        assert page.evaluate(SHOWN)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_admin_waits_for_a_save_before_accepting_another(portal, browsers, urls, customers, engine):
    object_id = str(uuid.uuid4())
    user_id = record_user(ALLOWED_TENANT, object_id)
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    context.add_init_script("""(() => {
        const send = window.fetch.bind(window);
        window.adminPosts = 0;
        const held = new Promise(resolve => { window.releaseAdminSave = resolve; });
        window.fetch = (url, options) => {
            if (String(url).endsWith('/admin/access') && options?.method === 'POST') {
                window.adminPosts += 1;
                return held.then(() => send(url, options));
            }
            return send(url, options);
        };
    })();""")
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        row = page.locator("#members .access-row", has_text=object_id)
        choice = row.locator(f"input[name='customer_id'][value='{customers['B']}']")
        save = row.get_by_role("button", name=f"Save access for object ID {object_id}")
        choice.check()
        save.click()
        row.locator("form").evaluate("(form) => form.requestSubmit()")
        assert page.evaluate("window.adminPosts") == 1
        expect(choice).to_be_disabled()
        expect(save).to_be_disabled()
        page.evaluate("window.releaseAdminSave()")
        expect(save).to_be_enabled()
        page.reload()
        expect(choice).to_be_checked()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id)


@pytest.mark.parametrize("engine", ENGINES)
def test_an_admin_save_keeps_the_focus_and_other_rows_unsaved_ticks(portal, browsers, urls, customers, engine):
    """Saving one row from the keyboard leaves the focus on that row's Save button, even when the row is drawn again,
    and a tick not yet saved in another row is still there afterwards (and still unsaved)."""
    saved_object, other_object = str(uuid.uuid4()), str(uuid.uuid4())
    saved_user, other_user = record_user(ALLOWED_TENANT, saved_object), record_user(ALLOWED_TENANT, other_object)
    with connect(urls["owner"]) as conn, as_ops(conn):
        for user_id in (saved_user, other_user):
            db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        settle(page)
        saved = page.locator("#members .access-row", has_text=saved_object)
        other = page.locator("#members .access-row", has_text=other_object)
        unsaved = other.locator(f"input[name='customer_id'][value='{customers['B']}']")
        unsaved.check()
        saved.locator("input[name='kind']").check()  # the role line changes, so the saved row is drawn again
        save = saved.get_by_role("button", name=f"Save access for object ID {saved_object}")
        save.focus()
        page.keyboard.press("Enter")
        expect(saved.locator(".access-kind")).to_have_text("Contractor")
        expect(saved.locator("input[name='kind']")).to_be_enabled()
        focused = page.evaluate("""() => { const el = document.activeElement;
            return [el.tagName, el.getAttribute('type'), el.closest('[data-key]')?.getAttribute('data-key')]; }""")
        assert focused == ["BUTTON", "submit", str(saved_user)], focused
        expect(unsaved).to_be_checked()
        page.reload()
        expect(page.locator("#members .access-row", has_text=other_object)
               .locator(f"input[name='customer_id'][value='{customers['B']}']")).not_to_be_checked()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            for user_id in (saved_user, other_user):
                db.remove_membership(conn, user_id)
            db.set_user_kind(conn, saved_user, "member")


@pytest.mark.parametrize("engine", ENGINES)
def test_an_admin_save_with_an_unknown_outcome_is_never_sent_again(portal, browsers, urls, customers, engine):
    object_id = str(uuid.uuid4())
    user_id = record_user(ALLOWED_TENANT, object_id)
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    posts = []

    def committed_but_lost(route):
        # The first save reaches the server and commits, but the browser never hears back. Any later one goes through.
        posts.append(route.request.method)
        if len(posts) > 1:
            route.continue_()
            return
        route.fetch()
        route.abort()

    try:
        page = context.new_page()
        page.goto(base + "/admin")
        settle(page)
        page.route(base + "/admin/access", committed_but_lost)
        row = page.locator("#members .access-row", has_text=object_id)
        row.locator(f"input[name='customer_id'][value='{customers['B']}']").check()
        with page.expect_navigation(url=base + "/admin"):
            row.get_by_role("button", name=f"Save access for object ID {object_id}").click()
        settle(page)
        assert posts == ["POST"], "the save was sent again by itself"
        row = page.locator("#members .access-row", has_text=object_id)
        expect(row.locator(f"input[name='customer_id'][value='{customers['B']}']")).to_be_checked()
        expect(page.locator("[data-admin-unconfirmed]")).to_be_visible()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id)


REVEAL_OUTCOME = """
addEventListener('pagereveal', event => {
  const transition = event.viewTransition;
  window.__reveal = transition ? 'pending' : 'none';
  if (transition) transition.ready.then(() => { window.__reveal = 'ran'; }, () => { window.__reveal = 'skipped'; });
});
"""


@pytest.mark.parametrize("engine", ENGINES)
def test_no_view_transition_runs_across_a_switch(portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440)
    context.add_init_script(REVEAL_OUTCOME)
    try:
        page = context.new_page()
        page.goto(base + "/")
        settle(page)
        page.get_by_role("link", name="Orders", exact=True).first.click()
        page.wait_for_url(base + "/orders")
        settle(page)
        native_transition = page.evaluate("window.__reveal") == "ran"
        fallback_class = re.compile(r"\borders-fade-in\b")
        if not native_transition:
            expect(page.locator("html")).to_have_class(fallback_class)
        switcher = page.locator(".org-switch-rail")
        switcher.locator("summary").click()
        if native_transition:
            # While the list is open, CSS prevents the capture even without scripting.
            assert page.evaluate("""() => [document.documentElement, document.querySelector('.sidebar')]
                .map(el => getComputedStyle(el).viewTransitionName)""") == ["none", "none"]
        with page.expect_navigation():
            switcher.locator(".org-option", has_text=names["B"]).click()
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"])
        if native_transition:
            page.wait_for_function("() => window.__reveal !== 'pending'")
            assert page.evaluate("window.__reveal") in ("none", "skipped"), "A's page crossfaded into B's"
        else:
            expect(page.locator("html")).not_to_have_class(fallback_class)
            page.locator(".sidebar").get_by_role("link", name="Overview", exact=True).click()
            page.wait_for_url(base + "/")
            page.locator(".sidebar").get_by_role("link", name="Orders", exact=True).click()
            page.wait_for_url(base + "/orders")
            expect(page.locator("html")).to_have_class(fallback_class)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)
