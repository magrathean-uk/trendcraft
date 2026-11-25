# Browser design checks: every screen on Chromium, WebKit and Firefox, at phone, tablet and desktop widths, light and dark.
# Run by check.sh and by hand with "pytest tests/test_design_browser.py"; it starts the design preview on a spare port itself.
# Without it sideways scroll, dead controls, layout shift, stray animation or a dark-mode flash would only be found by eye.
"""What each test proves, and what an engine cannot do:

- test_screen: no sideways scroll, no console or network error, no layout shift after load, text contrast at least
  4.5:1 (3:1 for large text), and only transform and opacity animate. Saves a full-page screenshot of every combination.
  Layout shift is measured on every engine by comparing each element's layout box (ignoring transforms) at load and
  after all arrival motion; Chromium also reports the browser's own layout-shift score, which WebKit and Firefox lack.
- test_controls_respond_to_first_click: a real pointer click at the centre of every link, button and pointer-cursor
  element reaches that element and does something (a navigation or a change on the page).
- test_reduced_motion_nothing_moves: with reduced motion requested no animation touches transform and none lasts
  longer than the 120ms fade, including during a page-to-page transition and while the popover opens.
- test_dark_first_paint_is_dark: with the stylesheet held back, the first painted frame is already dark.
- test_page_transitions_run_both_ways: drilling in and going back run a cross-document view transition with the
  right direction and the travelling title. Firefox 142 has no cross-document view transitions, so it is skipped there.
- test_theme_and_popover_motion: opening the account popover and switching theme change the page and animate only
  transform and opacity. Firefox 142 has no same-document view transitions either, so its theme change is instant.
- test_staff_variant_shows_admin: staff see Admin in the sidebar on wide screens and under the account button on phones.

The one allowed exception to "only transform and opacity" is the browser's own view-transition group morph
(::view-transition-group, which also interpolates width and height of the snapshot box, not of page layout).
A line chart stroke will be the second exception once Reports exists.
"""

import importlib.util
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

REPO = pathlib.Path(__file__).resolve().parent.parent
SCREENSHOTS = pathlib.Path(os.environ.get("DESIGN_SCREENSHOTS", REPO / "artifacts" / "screenshots"))
ENGINES = ("chromium", "webkit", "firefox")
WIDTHS = {390: 844, 820: 1180, 1440: 900}
THEMES = ("light", "dark")
ANIMATION_SETTLE_MS = 1400


def load_preview_module():
    spec = importlib.util.spec_from_file_location("design_preview", REPO / "tools" / "design_preview.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FIRST_ORDER_ID = load_preview_module().ORDERS[0][0]
SCREENS = {
    "overview": ("/", 200),
    "orders": ("/orders", 200),
    "orders-empty": ("/orders?empty=1", 200),
    "order-detail": (f"/orders/{FIRST_ORDER_ID}", 200),
    "not-found": ("/no-such-page", 404),
}

# Installed before any page script: records every animation's keyframe properties, layout boxes at load,
# page mutations and layout-shift entries, so the tests can read them afterwards.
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
      const key = [name, pseudo, properties.join(','), duration].join('|');
      if (!seen.has(key)) { seen.add(key); window.__animations.push({ name, pseudo, properties, duration }); }
    }
  }
  window.__sampleAnimations = sample;
  const started = performance.now();
  (function loop() { sample(); if (performance.now() - started < 4000) requestAnimationFrame(loop); })();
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

LAYOUT_SHIFTS = """
(() => {
  const now = window.__layoutBoxes();
  const moved = [];
  for (const [element, box] of window.__layoutAtLoad || []) {
    if (!element.isConnected) continue;
    if (now.get(element) !== box) moved.push((element.className || element.tagName) + ' ' + box + ' -> ' + now.get(element));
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
    if (element.closest('[inert], .sprite, .skip-link')) continue;
    const box = element.getBoundingClientRect();
    if (box.width && box.right > width + 1) offenders.push((element.className || element.tagName) + ' right ' + Math.round(box.right));
  }
  return offenders.slice(0, 5);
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
    if (!ownText || element.closest('[aria-hidden="true"], [inert], .sprite, .skip-link')) continue;
    const box = element.getBoundingClientRect();
    if (!box.width || !box.height) continue;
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
    found.push({ index, tag: element.tagName, label: (element.getAttribute('aria-label') || element.textContent || '').trim().slice(0, 30),
                 href: element.getAttribute('href'), disabled: element.disabled === true });
    index += 1;
  }
  return found;
})()
"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="session")
def preview_url():
    port = free_port()
    server = subprocess.Popen([sys.executable, str(REPO / "tools" / "design_preview.py"), "--port", str(port)], cwd=REPO)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/static/tokens.css", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    else:
        server.terminate()
        pytest.fail("design preview did not start")
    yield url
    server.terminate()
    server.wait(timeout=10)


@pytest.fixture(scope="session")
def browsers():
    with sync_playwright() as playwright:
        launched = {}

        def browser_for(engine):
            if engine not in launched:
                launched[engine] = getattr(playwright, engine).launch()
            return launched[engine]

        yield browser_for
        for browser in launched.values():
            browser.close()


def open_context(browsers, engine, width, theme="light", reduced_motion="no-preference", cookies=None, base_url=None):
    context = browsers(engine).new_context(
        viewport={"width": width, "height": WIDTHS.get(width, 900)},
        color_scheme=theme, reduced_motion=reduced_motion, device_scale_factor=2 if width == 390 else 1,
    )
    context.add_init_script(WATCH_PAGE)
    if cookies:
        context.add_cookies([{"name": name, "value": value, "url": base_url} for name, value in cookies.items()])
    return context


def watch_for_errors(page, expected_document_status, document_url):
    errors = []
    page.on("console", lambda message: errors.append(f"console: {message.text}") if message.type == "error" else None)
    page.on("pageerror", lambda error: errors.append(f"page error: {error}"))
    page.on("requestfailed", lambda request: errors.append(f"request failed: {request.url}"))

    def check_response(response):
        if response.url == document_url and response.status == expected_document_status:
            return
        if response.status >= 400:
            errors.append(f"HTTP {response.status}: {response.url}")

    page.on("response", check_response)
    return errors


def without_expected_404_notice(errors, expected_status):
    if expected_status != 404:
        return errors
    return [error for error in errors if not (error.startswith("console:") and "404" in error and "Failed to load resource" in error)]


def disallowed_animations(animations):
    """Anything animating a property other than transform or opacity, apart from the browser's own group morph."""
    return [animation for animation in animations
            if not animation["name"].startswith("-ua-view-transition-group")
            and set(animation["properties"]) - {"transform", "opacity"}]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("screen", SCREENS)
def test_screen(preview_url, browsers, screen, engine, width, theme):
    path, status = SCREENS[screen]
    context = open_context(browsers, engine, width, theme)
    page = context.new_page()
    errors = watch_for_errors(page, status, preview_url + path)
    response = page.goto(preview_url + path)
    assert response.status == status
    page.wait_for_timeout(ANIMATION_SETTLE_MS)
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SCREENSHOTS / f"{screen}-{width}-{theme}-{engine}.png", full_page=True)

    assert page.evaluate(SIDEWAYS_OVERFLOW) == [], "sideways scroll"
    assert without_expected_404_notice(errors, status) == []
    assert page.evaluate(LAYOUT_SHIFTS) == [], "layout moved after load"
    shift = page.evaluate("window.__layoutShift")
    if shift is not None:
        assert shift < 0.01, f"layout-shift score {shift}"
    assert page.evaluate(LOW_CONTRAST) == [], "text below contrast threshold"
    animations = page.evaluate("window.__animations")
    assert disallowed_animations(animations) == []
    assert page.evaluate("document.documentElement.dataset.theme") == "system"
    context.close()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("screen", SCREENS)
def test_controls_respond_to_first_click(preview_url, browsers, screen, engine, width):
    path, _ = SCREENS[screen]
    context = open_context(browsers, engine, width)
    page = context.new_page()
    page.goto(preview_url + path)
    page.wait_for_timeout(ANIMATION_SETTLE_MS)
    controls = page.evaluate(CLICKABLES)
    assert controls, "no controls found"
    dead = []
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
        page.goto(preview_url + path)
        page.wait_for_timeout(ANIMATION_SETTLE_MS)
        page.evaluate(CLICKABLES)
        before_url, before_mutations = page.url, page.evaluate("window.__mutations")
        clicked = click_centre(page, control["index"])
        page.wait_for_timeout(100)
        changed = page.url != before_url or page.evaluate("window.__mutations") > before_mutations
        if control["disabled"] or clicked != "reached" or not changed:
            dead.append(f"{control['label']}: nothing happened ({clicked})")
    assert dead == []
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
        return { x, y, reached: !!hit && (hit === element || element.contains(hit)), hit: hit ? hit.className || hit.tagName : null };
    }""", selector)
    if not point["reached"]:
        return f"covered by {point['hit']}"
    page.mouse.click(point["x"], point["y"])
    return "reached"


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("screen", SCREENS)
def test_reduced_motion_nothing_moves(preview_url, browsers, screen, engine):
    path, _ = SCREENS[screen]
    context = open_context(browsers, engine, 390, reduced_motion="reduce")
    page = context.new_page()
    page.goto(preview_url + path)
    page.wait_for_timeout(ANIMATION_SETTLE_MS)
    page.locator(".account-button-compact").click()
    page.wait_for_timeout(400)
    page.keyboard.press("Escape")
    if screen == "orders":
        page.locator("a.row").first.click()
        page.wait_for_url("**/orders/*")
        page.wait_for_timeout(ANIMATION_SETTLE_MS)
    animations = page.evaluate("window.__animations")
    moving = [each for each in animations if "transform" in each["properties"] or each["name"].startswith("-ua-view-transition-group")]
    too_long = [each for each in animations if (each["duration"] or 0) > 120]
    assert moving == [], "something moved under reduced motion"
    assert too_long == [], "an animation was longer than the 120ms fade"
    assert page.evaluate("document.querySelectorAll('.roll').length") == 0, "digits rolled under reduced motion"
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("case", ("system-dark", "cookie-dark"))
def test_dark_first_paint_is_dark(preview_url, browsers, engine, case):
    scheme, cookies = ("dark", None) if case == "system-dark" else ("light", {"theme": "dark"})
    context = open_context(browsers, engine, 390, scheme, cookies=cookies, base_url=preview_url)
    page = context.new_page()

    def hold_stylesheets(route):
        time.sleep(1.5)
        route.continue_()

    page.route("**/*.css", hold_stylesheets)
    page.goto(preview_url + "/", wait_until="commit")
    page.wait_for_timeout(200)
    shot = page.screenshot(timeout=5000)
    assert first_pixel_is_dark(shot), "first paint was light"
    page.wait_for_load_state("load")
    assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor"))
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
def test_page_transitions_run_both_ways(preview_url, browsers, engine):
    if engine == "firefox":
        pytest.skip("Firefox 142 has no cross-document view transitions; it navigates without motion, as designed")
    context = open_context(browsers, engine, 390)
    page = context.new_page()
    page.goto(preview_url + "/orders")
    page.wait_for_timeout(600)
    page.locator("a.row").first.click()
    page.wait_for_url("**/orders/*")
    page.wait_for_timeout(600)
    forward = page.evaluate("window.__lastViewTransition")
    pseudos = {each["pseudo"] for each in page.evaluate("window.__animations")}
    assert forward and forward["direction"] == "forward"
    assert "::view-transition-new(page)" in pseudos and "::view-transition-group(order-title)" in pseudos
    page.locator("a.back-link").click()
    page.wait_for_url("**/orders")
    page.wait_for_timeout(600)
    back = page.evaluate("window.__lastViewTransition")
    pseudos = {each["pseudo"] for each in page.evaluate("window.__animations")}
    assert back and back["direction"] == "back"
    assert "::view-transition-group(order-title)" in pseudos
    assert page.evaluate("[...document.querySelectorAll('[data-vt-title]')].every(e => !e.style.viewTransitionName)")
    page.locator(".tab").first.click()
    page.wait_for_url(preview_url + "/")
    page.wait_for_timeout(600)
    assert page.evaluate("window.__lastViewTransition")["direction"] == "swap"
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("engine", ENGINES)
def test_theme_and_popover_motion(preview_url, browsers, engine, width):
    context = open_context(browsers, engine, width)
    page = context.new_page()
    page.goto(preview_url + "/")
    page.wait_for_timeout(ANIMATION_SETTLE_MS)
    button = ".account-button-compact" if width < 768 else ".account-button-wide"
    page.locator(button).click()
    page.wait_for_timeout(400)
    assert page.locator("#account-popover").get_attribute("inert") is None
    assert page.locator(button).get_attribute("aria-expanded") == "true"
    page.locator("[data-theme-value='dark']").click()
    page.wait_for_timeout(600)
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert "theme=dark" in page.evaluate("document.cookie")
    assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor"))
    assert page.locator("[data-theme-value='dark']").get_attribute("aria-checked") == "true"
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SCREENSHOTS / f"popover-{width}-dark-{engine}.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    assert page.locator("#account-popover").get_attribute("inert") == ""
    page.reload()
    assert page.evaluate("document.documentElement.dataset.theme") == "dark", "theme choice not kept by the server"
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_staff_variant_shows_admin(preview_url, browsers, engine):
    context = open_context(browsers, engine, 1440)
    page = context.new_page()
    page.goto(preview_url + "/?as=staff")
    assert page.locator(".sidebar a[href='/admin']").is_visible()
    page.goto(preview_url + "/?as=member")
    assert page.locator(".sidebar a[href='/admin']").count() == 0
    page.goto(preview_url + "/?as=staff")
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".account-button-compact").click()
    page.wait_for_timeout(400)
    assert page.locator("#account-popover a[href='/admin']").is_visible()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=SCREENSHOTS / f"popover-staff-390-light-{engine}.png")
    context.close()
