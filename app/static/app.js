// Small page behaviours: digit roll, account menu, theme control, "Updated" age, chart draw-in and readout,
// the How It Works steps, and the live staff page (background forms, rows that move in place, the polled audit list).
// Loaded by base.html with defer, so it runs once the page is parsed and before anyone can click.
// Without it every page still works as plain HTML and forms, but nothing rolls, draws, steps or updates in place.
(function () {
  "use strict";

  var root = document.documentElement;
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  // iOS Safari only shows :active press feedback when a touch listener exists.
  document.addEventListener("touchstart", function () {}, { passive: true });

  /* ---------- Digit roll ---------- */

  // Replace each digit with a strip 0..digit inside a one-line window, then slide the strips. The final number is
  // already on the page from the server, so nothing changes width or height.
  function buildStrips(element) {
    var text = element.textContent;
    var holder = document.createElement("span");
    holder.className = "roll";
    holder.setAttribute("aria-hidden", "true");
    var strips = [];
    for (var i = 0; i < text.length; i++) {
      var character = text[i];
      if (character >= "0" && character <= "9") {
        var digit = Number(character);
        var window_ = document.createElement("span");
        window_.className = "roll-digit";
        var strip = document.createElement("span");
        strip.className = "roll-strip";
        for (var n = 0; n <= digit; n++) {
          var cell = document.createElement("span");
          cell.textContent = String(n);
          strip.appendChild(cell);
        }
        strip.dataset.rollTo = "translateY(" + (-100 * digit / (digit + 1)) + "%)";
        window_.appendChild(strip);
        holder.appendChild(window_);
        if (digit > 0) strips.push(strip); // a 0 has nowhere to roll
      } else {
        holder.appendChild(document.createTextNode(character));
      }
    }
    return { holder: holder, strips: strips, text: text };
  }

  function rollDigits(element) {
    var built = buildStrips(element);
    if (!built.strips.length) return;
    element.setAttribute("aria-label", built.text);
    element.textContent = "";
    element.appendChild(built.holder);
    var remaining = built.strips.length;
    function restorePlainText() {
      remaining -= 1;
      if (remaining > 0) return;
      element.textContent = built.text;
      element.removeAttribute("aria-label");
    }
    built.strips.forEach(function (strip) {
      strip.addEventListener("transitionend", restorePlainText, { once: true });
      strip.addEventListener("transitioncancel", restorePlainText, { once: true });
    });
    // Two frames: the first paints the strips at zero, the second starts the slide.
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        built.strips.forEach(function (strip) { strip.style.transform = strip.dataset.rollTo; });
      });
    });
  }

  function rollMetricsWhenSeen() {
    var metrics = document.querySelectorAll("[data-roll]");
    if (!metrics.length || reduceMotion.matches || !("IntersectionObserver" in window)) return;
    var observer = new IntersectionObserver(function (entries) {
      // A page that slid in has already moved as a whole; its numbers stay still rather than move twice.
      if (root.classList.contains("vt-slide")) { observer.disconnect(); return; }
      entries.forEach(function (entry) {
        if (!entry.isIntersecting || document.hidden) return;
        observer.unobserve(entry.target);
        rollDigits(entry.target);
      });
    }, { threshold: 0.6 });
    metrics.forEach(function (metric) { observer.observe(metric); });
  }

  /* ---------- Account popover ---------- */

  var popover = document.getElementById("account-popover");
  var scrim = document.querySelector(".scrim");
  var openedBy = null;

  function popoverButtons() {
    return document.querySelectorAll("[data-popover-for='account-popover']");
  }

  // From the sidebar, the popover opens a small gap above the account button's real top edge, so a button that
  // wraps the customer name onto two lines is never covered. The phone layout positions it from the top instead.
  function anchorPopoverAbove(button) {
    if (!button.classList.contains("account-button-wide")) return;
    var gap = parseFloat(getComputedStyle(root).getPropertyValue("--s2")) || 0;
    var bottom = window.innerHeight - button.getBoundingClientRect().top + gap;
    popover.style.setProperty("--popover-bottom", bottom + "px");
  }

  function setPopoverOpen(open, button) {
    if (!popover) return;
    popover.classList.toggle("is-open", open);
    if (scrim) scrim.classList.toggle("is-open", open);
    if (open) popover.removeAttribute("inert"); else popover.setAttribute("inert", "");
    if (open && button) anchorPopoverAbove(button);
    popoverButtons().forEach(function (each) { each.setAttribute("aria-expanded", open ? "true" : "false"); });
    if (open) {
      openedBy = button || null;
    } else if (openedBy && popover.contains(document.activeElement)) {
      openedBy.focus();
    }
  }

  function popoverIsOpen() {
    return popover && popover.classList.contains("is-open");
  }

  popoverButtons().forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.stopPropagation();
      setPopoverOpen(!popoverIsOpen(), button);
    });
  });

  document.addEventListener("click", function (event) {
    if (popoverIsOpen() && !popover.contains(event.target)) setPopoverOpen(false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && popoverIsOpen()) setPopoverOpen(false);
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) setPopoverOpen(false);
  });

  /* ---------- Theme control ---------- */

  function chromeColour(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  // Keep the browser's own colours (status bar, overscroll) in step with the chosen theme.
  function updateBrowserChrome(theme) {
    var scheme = document.querySelector("meta[name='color-scheme']");
    if (scheme) scheme.setAttribute("content", theme === "system" ? "light dark" : theme);
    document.querySelectorAll("meta[name='theme-color']").forEach(function (meta) { meta.remove(); });
    var pairs = theme === "system"
      ? [["--chrome-light", "(prefers-color-scheme: light)"], ["--chrome-dark", "(prefers-color-scheme: dark)"]]
      : [[theme === "dark" ? "--chrome-dark" : "--chrome-light", null]];
    pairs.forEach(function (pair) {
      var meta = document.createElement("meta");
      meta.name = "theme-color";
      meta.content = chromeColour(pair[0]);
      if (pair[1]) meta.media = pair[1];
      document.head.appendChild(meta);
    });
  }

  function applyTheme(control, theme, index) {
    root.dataset.theme = theme;
    control.style.setProperty("--seg-index", String(index));
    control.querySelectorAll("[data-theme-value]").forEach(function (segment) {
      segment.setAttribute("aria-checked", segment.dataset.themeValue === theme ? "true" : "false");
    });
    updateBrowserChrome(theme);
    document.cookie = "theme=" + theme + "; path=/; max-age=31536000; samesite=lax";
  }

  // The whole page crossfades between themes; the highlight is its own layer so it slides instead of fading.
  function switchTheme(control, theme, index) {
    var thumb = control.querySelector(".segmented-thumb");
    if (!document.startViewTransition || document.hidden) {
      applyTheme(control, theme, index);
      return;
    }
    if (!reduceMotion.matches) {
      thumb.style.viewTransitionName = "theme-thumb";
      control.classList.add("is-instant");
    }
    var transition = document.startViewTransition(function () { applyTheme(control, theme, index); });
    function tidy() {
      thumb.style.viewTransitionName = "";
      control.classList.remove("is-instant");
    }
    transition.finished.then(tidy, tidy);
  }

  document.querySelectorAll("[data-theme-control]").forEach(function (control) {
    var segments = control.querySelectorAll("[data-theme-value]");
    segments.forEach(function (segment, index) {
      segment.addEventListener("click", function () {
        if (segment.getAttribute("aria-checked") === "true") return;
        switchTheme(control, segment.dataset.themeValue, index);
      });
    });
  });

  /* ---------- "Updated" age ---------- */

  // The same wording as describe_age in app/main.py, so the age never changes style when it ticks over.
  function describeAge(isoTime) {
    var seconds = (Date.now() - new Date(isoTime).getTime()) / 1000;
    if (!isFinite(seconds)) return null;
    if (seconds < 90) return "just now";
    if (seconds < 90 * 60) return Math.round(seconds / 60) + " minutes ago";
    if (seconds < 36 * 3600) return Math.round(seconds / 3600) + " hours ago";
    return Math.round(seconds / 86400) + " days ago";
  }

  // A changed age is replaced with a short fade, the same way a sync replaces the whole stamp.
  function refreshAges() {
    if (document.hidden) return;
    document.querySelectorAll("time.age[datetime]").forEach(function (time) {
      var text = describeAge(time.getAttribute("datetime"));
      if (!text || time.textContent === text) return;
      var fresh = time.cloneNode(false);
      fresh.textContent = text;
      fresh.classList.add("swap-in");
      time.replaceWith(fresh);
    });
  }

  setInterval(refreshAges, 60000);
  document.addEventListener("visibilitychange", refreshAges);

  /* ---------- Tokens the scripts need (speeds live in tokens.css, never here) ---------- */

  function tokenMilliseconds(name) {
    var value = getComputedStyle(root).getPropertyValue(name).trim();
    var number = parseFloat(value);
    if (!isFinite(number)) return 0;
    return /ms$/.test(value) ? number : number * 1000;
  }

  /* ---------- Charts: draw in once when first seen, and a readout that follows the pointer ---------- */

  function drawChartsWhenSeen() {
    var charts = document.querySelectorAll("[data-chart]");
    if (!charts.length) return;
    if (!("IntersectionObserver" in window)) {
      charts.forEach(function (chart) { chart.classList.add("is-seen"); });
      return;
    }
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);
        entry.target.classList.add("is-seen");
      });
    }, { threshold: 0.3 });
    charts.forEach(function (chart) { observer.observe(chart); });
  }

  // The rule sits exactly under the pointer and the label names the programme beneath it. Nothing is animated.
  function followPointer(plot) {
    var columns = plot.querySelectorAll(".chart-column");
    var rule = plot.querySelector("[data-chart-rule]");
    var readout = plot.querySelector("[data-chart-readout]");
    if (!columns.length || !rule || !readout) return;
    var title = readout.querySelector(".chart-readout-title");
    var text = readout.querySelector(".chart-readout-text");
    function show(event) {
      var box = plot.getBoundingClientRect();
      var x = Math.max(0, Math.min(box.width, event.clientX - box.left));
      var column = columns[Math.min(columns.length - 1, Math.floor(x / (box.width / columns.length)))];
      title.textContent = column.dataset.readoutTitle;
      text.textContent = column.dataset.readoutText;
      var room = box.width - readout.offsetWidth;
      var left = x + readout.offsetWidth + 8 > box.width ? x - readout.offsetWidth - 8 : x + 8;
      rule.style.transform = "translateX(" + x + "px)";
      readout.style.transform = "translateX(" + Math.max(0, Math.min(room, left)) + "px)";
      plot.classList.add("is-reading");
    }
    plot.addEventListener("pointermove", show);
    plot.addEventListener("pointerdown", show);
    plot.addEventListener("pointerleave", function () { plot.classList.remove("is-reading"); });
  }

  /* ---------- How It Works: one step at a time, Next and Back ---------- */

  function setUpJourney(journey) {
    var stops = journey.querySelectorAll("[data-journey-stop]");
    var steps = journey.querySelectorAll("[data-journey-step]");
    var back = journey.querySelector("[data-journey-back]");
    var next = journey.querySelector("[data-journey-next]");
    var nextLabel = journey.querySelector("[data-journey-next-label]");
    var status = journey.querySelector("[data-journey-status]");
    var controls = journey.querySelector("[data-journey-controls]");
    var at = 0;
    if (controls) controls.hidden = false;

    function show(index) {
      at = Math.max(0, Math.min(steps.length - 1, index));
      journey.dataset.at = String(at);
      stops.forEach(function (stop, i) { stop.classList.toggle("is-lit", i <= at); });
      steps.forEach(function (step, i) {
        var current = i === at;
        step.classList.toggle("is-current", current);
        if (current) step.removeAttribute("inert"); else step.setAttribute("inert", "");
      });
      nextLabel.textContent = at === steps.length - 1 ? "Start again" : "Next";
      if (status) status.textContent = "Step " + (at + 1) + " of " + steps.length;
    }

    next.addEventListener("click", function () { show(at === steps.length - 1 ? 0 : at + 1); });
    back.addEventListener("click", function () { show(at - 1); });
    document.addEventListener("keydown", function (event) {
      if (event.target.closest && event.target.closest("input, select, textarea")) return;
      if (event.key === "ArrowRight") show(at + 1);
      if (event.key === "ArrowLeft") show(at - 1);
    });
    show(0);
  }

  /* ---------- Staff page: forms in the background, rows that move in place, the live audit list ---------- */

  var liveRegions = "[data-live] > [data-key]";

  function textOf(element) {
    return element.textContent.replace(/\s+/g, " ").trim();
  }

  function positionsNow() {
    var found = new Map();
    document.querySelectorAll(liveRegions).forEach(function (element) {
      found.set(element.dataset.key, { box: element.getBoundingClientRect(), text: textOf(element) });
    });
    return found;
  }

  function restartAnimation(element, className) {
    element.classList.remove(className);
    void element.offsetWidth; // a fresh start for an animation that ran before
    element.classList.add(className);
  }

  // Each kept row starts where it was and travels to where it is now (transform only), so its neighbours make room
  // smoothly; a new row slides in; a row whose words changed flashes a tint.
  function animateFrom(before) {
    var travel = !reduceMotion.matches;
    document.querySelectorAll(liveRegions).forEach(function (element) {
      var was = before.get(element.dataset.key);
      if (!was) { restartAnimation(element, "live-arrive"); return; }
      if (was.text !== textOf(element)) restartAnimation(element, "live-flash");
      var box = element.getBoundingClientRect();
      var dx = was.box.left - box.left, dy = was.box.top - box.top;
      if (!dx && !dy) return;
      // Under reduced motion a row that changed place fades in where it now is (live-arrive is then a fade).
      if (!travel) { restartAnimation(element, "live-arrive"); return; }
      element.classList.remove("live-moving");
      element.style.transform = "translate(" + dx + "px, " + dy + "px)";
      void element.offsetWidth;
      element.classList.add("live-moving");
      element.style.transform = "";
      element.addEventListener("transitionend", function done() {
        element.classList.remove("live-moving");
        element.removeEventListener("transitionend", done);
      });
    });
  }

  // Bring this page up to date from a freshly fetched copy of it, region by region, keeping unchanged rows.
  function updatePageFrom(nextDocument) {
    var before = positionsNow();
    nextDocument.querySelectorAll("[data-live]").forEach(function (nextRegion) {
      var region = document.querySelector("[data-live='" + nextRegion.dataset.live + "']");
      if (!region) return;
      var children = Array.prototype.map.call(nextRegion.children, function (nextChild) {
        var key = nextChild.dataset.key;
        var kept = key && region.querySelector(":scope > [data-key='" + CSS.escape(key) + "']");
        return kept && textOf(kept) === textOf(nextChild) ? kept : document.importNode(nextChild, true);
      });
      region.replaceChildren.apply(region, children);
    });
    nextDocument.querySelectorAll("[data-swap]").forEach(function (nextElement) {
      var element = document.querySelector("[data-swap='" + nextElement.dataset.swap + "']");
      if (!element || element.innerHTML === nextElement.innerHTML) return; // the markup, so a new time counts too
      var fresh = document.importNode(nextElement, true);
      fresh.classList.add("swap-in");
      element.replaceWith(fresh);
    });
    animateFrom(before);
    trimAuditList();
  }

  function setBusy(button, busy) {
    if (!button) return;
    button.classList.toggle("is-busy", busy);
    button.setAttribute("aria-busy", busy ? "true" : "false");
    var fill = button.querySelector(".activity-fill");
    if (!fill) return;
    // The sweep runs again for as long as the work does, and stops with it.
    // Two identical sweeps take turns: changing the animation's name starts it again without touching the label.
    fill.onanimationend = busy ? function () { fill.classList.toggle("is-again"); } : null;
  }

  function pause(milliseconds) {
    return new Promise(function (resolve) { setTimeout(resolve, milliseconds); });
  }

  function sendInBackground(form) {
    var button = form.querySelector("button[type='submit']");
    var started = performance.now();
    setBusy(button, true);
    fetch(form.action, {
      method: "POST",
      body: new URLSearchParams(new FormData(form)),
      headers: { "Accept": "text/html" },
      credentials: "same-origin"
    }).then(function (reply) {
      if (!reply.ok) throw new Error("refused");
      if (reply.redirected && /\/admin$/.test(new URL(reply.url).pathname)) return reply;
      return fetch("/admin", { credentials: "same-origin", headers: { "Accept": "text/html" } });
    }).then(function (reply) {
      if (!reply.ok) throw new Error("page");
      return reply.text();
    }).then(function (html) {
      var wait = tokenMilliseconds("--busy-min") - (performance.now() - started);
      return pause(Math.max(0, wait)).then(function () {
        setBusy(button, false);
        updatePageFrom(new DOMParser().parseFromString(html, "text/html"));
      });
    }).catch(function () {
      setBusy(button, false);
      form.submit(); // let the browser show whatever the server says
    });
  }

  function disarmAll(except) {
    document.querySelectorAll("form[data-confirm].is-armed").forEach(function (form) {
      if (form !== except) form.classList.remove("is-armed");
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form[data-live-form]")) return;
    event.preventDefault();
    if (form.matches("[data-confirm]") && !form.classList.contains("is-armed")) {
      disarmAll(form);
      form.classList.add("is-armed");
      return;
    }
    form.classList.remove("is-armed");
    sendInBackground(form);
  });
  document.addEventListener("click", function (event) {
    if (!event.target.closest || !event.target.closest("form[data-confirm]")) disarmAll(null);
  });

  // The audit list: ask for new rows while the page is visible; new ones slide in at the top.
  var auditList = document.querySelector("[data-audit-list]");
  var auditTemplate = document.getElementById("audit-row-template");
  var auditTag = null;

  function trimAuditList() {
    if (!auditList) return;
    var limit = Number(auditList.dataset.auditLimit) || 30;
    var rows = auditList.querySelectorAll(":scope > [data-key]");
    for (var i = limit; i < rows.length; i++) rows[i].remove();
  }

  // An identifier is always shown whole; like id_text in _parts.html, it may wrap after a hyphen.
  function wholeIdentifier(text) {
    var holder = document.createElement("span");
    holder.className = "id";
    String(text).split("-").forEach(function (part, index, parts) {
      holder.appendChild(document.createTextNode(index < parts.length - 1 ? part + "-" : part));
      if (index < parts.length - 1) holder.appendChild(document.createElement("wbr"));
    });
    return holder;
  }

  function auditRowFrom(values) {
    var row = auditTemplate.content.firstElementChild.cloneNode(true);
    row.dataset.key = values.key;
    row.querySelectorAll("[data-field]").forEach(function (field) {
      field.textContent = values[field.dataset.field] || "";
    });
    row.querySelectorAll("[data-field-tone]").forEach(function (field) {
      field.className = field.className.replace(/\btone-\S+/, "tone-" + (values[field.dataset.fieldTone] || "neutral"));
    });
    row.querySelectorAll("[data-details]").forEach(function (list) {
      var items = values[list.dataset.details] || [];
      list.replaceChildren();
      items.forEach(function (item) {
        var label = document.createElement("span");
        label.className = "def-k";
        label.textContent = item.label;
        var value = document.createElement("span");
        value.className = "def-v";
        if (item.is_id) value.appendChild(wholeIdentifier(item.value)); else value.textContent = item.value;
        list.appendChild(label);
        list.appendChild(value);
      });
      list.hidden = !items.length;
    });
    row.querySelectorAll("[data-field-icon]").forEach(function (use) {
      use.setAttribute("href", "#i-" + values[use.dataset.fieldIcon]);
    });
    var badge = row.querySelector("[data-field='classification']");
    if (badge) badge.hidden = !values.classification;
    return row;
  }

  function addNewAuditRows(rows) {
    var fresh = rows.filter(function (values) {
      return !auditList.querySelector(":scope > [data-key='" + CSS.escape(values.key) + "']");
    });
    if (!fresh.length) return;
    var before = positionsNow();
    var empty = auditList.querySelector(":scope > .empty");
    if (empty) empty.remove();
    auditList.prepend.apply(auditList, fresh.map(auditRowFrom));
    animateFrom(before);
    trimAuditList();
  }

  function pollAudit() {
    if (!auditList || !auditTemplate || document.hidden) return;
    var headers = { "Accept": "application/json" };
    if (auditTag) headers["If-None-Match"] = auditTag;
    fetch("/admin/audit-rows", { headers: headers, credentials: "same-origin" }).then(function (reply) {
      if (reply.status !== 200) return null;
      auditTag = reply.headers.get("ETag");
      return reply.json();
    }).then(function (rows) {
      if (rows) addNewAuditRows(rows);
    }).catch(function () { /* the next poll tries again */ });
  }

  if (auditList && auditTemplate) {
    setInterval(pollAudit, tokenMilliseconds("--poll"));
    document.addEventListener("visibilitychange", function () { if (!document.hidden) pollAudit(); });
  }

  rollMetricsWhenSeen();
  drawChartsWhenSeen();
  document.querySelectorAll("[data-chart-plot]").forEach(followPointer);
  document.querySelectorAll("[data-journey]").forEach(setUpJourney);
})();
