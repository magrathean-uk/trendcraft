# What it is for: the JavaScript probes the browser tests run inside a page (overflow, clipped text, contrast, layout shift, clickable controls and the rest), and the Python helpers that open a page and run them.
# What uses it: the sweep and every browser test file in tests/browser.
# What would break without it: each browser test would carry its own copy of the probes, and a check on one page could quietly differ from the same check on another.

"""Browser-managed view-transition groups can interpolate their snapshot geometry. The short native Support details
fold can interpolate its own block size. Other interface motion stays on transform and opacity. The checker
also allows a line chart's stroke.
"""

from app import identity
from tests.browser.conftest import PAGES, PEOPLE, SCREENSHOTS, WIDTHS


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


# Every choice on a page as drawn: corners, box size, whether it is native-drawn and whether its tick shows.
TICK_BOXES = """() => [...document.querySelectorAll('input[type=radio], input[type=checkbox]')].map(input => {
  const style = getComputedStyle(input), box = input.getBoundingClientRect(), label = input.closest('label');
  return {type: input.type, checked: input.checked, appearance: style.appearance,
          corners: [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomRightRadius,
                    style.borderBottomLeftRadius],
          width: box.width, height: box.height, tick: getComputedStyle(input, '::before').visibility,
          target: label ? label.getBoundingClientRect().height : 0};
})"""


ONE_LINE_IDS = """
row => [...row.querySelectorAll('.def-v')].filter(v => /^[0-9a-f-]{36}$/.test(v.textContent.trim()))
  .map(v => { const r = document.createRange(); r.selectNodeContents(v);
              return new Set([...r.getClientRects()].filter(x => x.width).map(x => Math.round(x.top))).size; })
"""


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


PEOPLE_SHAPE = """
() => {
  const visible = node => node.getClientRects().length > 0;
  const groups = [...document.querySelectorAll('.people-group-title')].filter(visible)
    .map(node => node.firstChild.textContent.trim());
  const heads = [...document.querySelectorAll('.register-people .register-head > span')].filter(visible)
    .map(node => { const range = document.createRange(); range.selectNodeContents(node);
                   return [...range.getClientRects()].filter(rect => rect.width).length <= 1; });
  const rows = [...document.querySelectorAll('.register-people .register-row')].filter(visible);
  // A long name may wrap beside a portrait at narrow widths; only one-line names are compared.
  const nameLines = row => {
    const walker = document.createTreeWalker(row.querySelector('.people-name'), NodeFilter.SHOW_TEXT);
    const bottoms = new Set();
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const range = document.createRange(); range.selectNodeContents(node);
      for (const rect of range.getClientRects()) if (rect.width) bottoms.add(Math.round(rect.bottom));
    }
    return bottoms.size;
  };
  const heights = rows.filter(row => !row.querySelector('.people-role') && nameLines(row) <= 1)
    .map(row => Math.round(row.getBoundingClientRect().height));
  const portraits = rows.filter(row => row.querySelector('.people-portrait-photo'));
  const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const roleOverPortrait = portraits.filter(row => {
    const role = row.querySelector('.people-role');
    if (!role || !visible(role)) return false;
    const text = document.createRange(); text.selectNodeContents(role);
    const portrait = row.querySelector('.people-portrait').getBoundingClientRect();
    return [...text.getClientRects()].some(rect => rect.width && overlaps(rect, portrait));
  }).map(row => row.querySelector('.people-name').textContent.trim());
  return { scroll: document.documentElement.scrollWidth - innerWidth, groups, heads, heights, rows: rows.length,
           portraits: portraits.length, role_over_portrait: roleOverPortrait };
}
"""


RESTORE = """persisted => {
  window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
  if (persisted) window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
}"""
SHOWN = "() => getComputedStyle(document.querySelector('main')).visibility === 'visible'"


REVEAL_OUTCOME = """
addEventListener('pagereveal', event => {
  const transition = event.viewTransition;
  window.__reveal = transition ? 'pending' : 'none';
  if (transition) transition.ready.then(() => { window.__reveal = 'ran'; }, () => { window.__reveal = 'skipped'; });
});
"""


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
            if name == "admin":
                page.locator('a[href="/admin/operations"]').click()
                page.wait_for_url(base + "/admin/operations")
                settle(page)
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
