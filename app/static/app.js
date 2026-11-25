// Small page behaviours: digit roll on metrics, the account popover, the theme control and the "Updated" age.
// Loaded by base.html with defer, so it runs once the page is parsed and before anyone can click.
// Without it numbers do not roll, the account button does nothing, the theme cannot change and the age goes stale.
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

  function setPopoverOpen(open, button) {
    if (!popover) return;
    popover.classList.toggle("is-open", open);
    if (scrim) scrim.classList.toggle("is-open", open);
    if (open) popover.removeAttribute("inert"); else popover.setAttribute("inert", "");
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

  function describeAge(isoTime) {
    var minutes = Math.floor((Date.now() - new Date(isoTime).getTime()) / 60000);
    if (!isFinite(minutes)) return null;
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes === 1 ? "1 minute ago" : minutes + " minutes ago";
    var hours = Math.floor(minutes / 60);
    if (hours < 24) return hours === 1 ? "1 hour ago" : hours + " hours ago";
    var days = Math.floor(hours / 24);
    return days === 1 ? "yesterday" : days + " days ago";
  }

  function refreshAges() {
    if (document.hidden) return;
    document.querySelectorAll("time.age[datetime]").forEach(function (time) {
      var text = describeAge(time.getAttribute("datetime"));
      if (text && time.textContent !== text) time.textContent = text;
    });
  }

  setInterval(refreshAges, 60000);
  document.addEventListener("visibilitychange", refreshAges);

  rollMetricsWhenSeen();
})();
