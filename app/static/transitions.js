// The shared document crossfade and return focus for linked records, no crossfade across an organisation switch,
// and no customer content on a page restored from the back/forward cache until a fresh request confirms it.
// Loaded in the head so navigation events are handled before first paint.
(function () {
  "use strict";

  var root = document.documentElement;
  // Enable the scripted presentation before app.js runs.
  root.classList.add("js");

  /** @type {ViewTransition | null} */
  var activeReveal = null;

  /** @param {string | URL | null | undefined} url */
  function urlOf(url) {
    if (!url) return null;
    try { return new URL(url, location.href); }
    catch (error) { return null; }
  }

  // Individual entrance effects are for direct visits with scripting available.
  var referrer = urlOf(document.referrer);
  var navigation = performance.getEntriesByType("navigation")[0];
  var returning = navigation && "type" in navigation && navigation.type === "back_forward";
  if (referrer?.origin !== location.origin && !returning) document.documentElement.classList.remove("skip-entrance");

  // Keep the row in its own history entry for browser Back, without changing the URL.
  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var link = event.target instanceof Element ? event.target.closest("a.record-return-target[id][href]") : null;
    if (!(link instanceof HTMLAnchorElement) || link.hasAttribute("download") || (link.target && link.target.toLowerCase() !== "_self")) return;
    var target = urlOf(link.href);
    if (!target || target.origin !== location.origin ||
        (target.pathname === location.pathname && target.search === location.search)) return;
    try {
      /** @type {unknown} */
      var state = history.state;
      if (state !== null && (typeof state !== "object" || Array.isArray(state))) return;
      history.replaceState(Object.assign({}, state, { __portalRecordReturnTarget: link.id }), "");
    } catch (error) { /* Navigation still works when history state cannot be changed. */ }
  });

  // An organisation switch never crossfades: the outgoing page is one customer's and the incoming another's. The
  // form is marked as it is sent, and the transition skipped on both sides (motion.css also names nothing while the
  // switcher is open, for when this script cannot run).
  var SWITCHING = "portal-switching";
  var switching = false;
  document.addEventListener("submit", function (event) {
    if (!(event.target instanceof Element) || !event.target.closest("[data-org-switch]")) return;
    switching = true;
    try { sessionStorage.setItem(SWITCHING, "1"); } catch (error) { /* The outgoing side still skips it. */ }
  });
  function arrivedBySwitch() {
    try {
      var marked = sessionStorage.getItem(SWITCHING) === "1";
      sessionStorage.removeItem(SWITCHING);
      return marked;
    } catch (error) { return false; }
  }

  // Where a browser cannot run a cross-document transition, fade the freshly rendered Orders content when arriving
  // from Overview. Do not prefetch customer HTML or replay this effect when a page is restored from history.
  function revealOrdersWithoutTransition() {
    if (returning || !navigation || !("type" in navigation) || navigation.type !== "navigate" ||
        !referrer || referrer.origin !== location.origin || referrer.pathname !== "/" ||
        location.pathname !== "/orders") return;
    root.classList.add("orders-fade-in");
  }

  if (!("onpagereveal" in window)) {
    if (!arrivedBySwitch()) revealOrdersWithoutTransition();
  }

  // Finish an interrupted reveal before the outgoing page is captured.
  window.addEventListener("pageswap", function (event) {
    if (activeReveal) {
      activeReveal.skipTransition();
      activeReveal = null;
    }
    if (switching && event.viewTransition) event.viewTransition.skipTransition();
  });

  // The document crossfade replaces individual arrival animations on navigation.
  window.addEventListener("pagereveal", function (event) {
    var bySwitch = arrivedBySwitch();
    if (!event.viewTransition) {
      if (!bySwitch) revealOrdersWithoutTransition();
      return;
    }
    if (bySwitch) {
      event.viewTransition.skipTransition();
      return;
    }
    var transition = event.viewTransition;
    activeReveal = transition;
    document.documentElement.classList.add("skip-entrance");
    function clearReveal() {
      if (activeReveal === transition) activeReveal = null;
    }
    transition.finished.then(clearReveal, clearReveal);
  });

  // Hide a customer page or a page with an account photo before it enters the back/forward cache. Confirm the
  // customer and photo address against a fresh page before showing it again.
  var UNCONFIRMED = "is-unconfirmed";

  /** @param {Document} page */
  function accountPhotoAddress(page) {
    var photo = page.querySelector(".account-avatar-photo");
    return photo instanceof HTMLElement ? photo.style.getPropertyValue("--photo") : "";
  }

  window.addEventListener("pagehide", function (event) {
    if (event.persisted && (document.body?.dataset.customer || accountPhotoAddress(document))) {
      root.classList.add(UNCONFIRMED);
    }
  });

  /** @returns {Promise<boolean>} */
  function stillTheSameAccountPage() {
    var expectedCustomer = document.body.dataset.customer || "";
    var expectedPhoto = accountPhotoAddress(document);
    return fetch(location.href, { cache: "no-store", credentials: "same-origin" }).then(function (reply) {
      var landed = urlOf(reply.url);
      if (!reply.ok || !landed || landed.pathname !== location.pathname) return false;
      return reply.text().then(function (html) {
        var fresh = new DOMParser().parseFromString(html, "text/html");
        return (fresh.body?.dataset.customer || "") === expectedCustomer && accountPhotoAddress(fresh) === expectedPhoto;
      });
    }).catch(function () { return false; });
  }

  window.addEventListener("pageshow", function (event) {
    if (!root.classList.contains(UNCONFIRMED)) {
      restoreReturnFocus(event);
      return;
    }
    if (!event.persisted) {
      root.classList.remove(UNCONFIRMED);
      restoreReturnFocus(event);
      return;
    }
    stillTheSameAccountPage().then(function (same) {
      if (!same) {
        location.reload();
        return;
      }
      root.classList.remove(UNCONFIRMED);
      restoreReturnFocus(event);
    });
  });

  /** @param {PageTransitionEvent} event */
  function restoreReturnFocus(event) {
    // On a fresh navigation, honour the fragment. History can restore the more recent row.
    var fragment = location.hash && document.querySelector(":target");
    if (document.activeElement !== document.body && document.activeElement !== fragment) return;
    var target = fragment && fragment.matches("a.record-return-target[href]") ? fragment : null;
    if (event.persisted || returning) {
      /** @type {unknown} */
      var state = history.state;
      var id = state && typeof state === "object" && "__portalRecordReturnTarget" in state
        ? state.__portalRecordReturnTarget
        : null;
      var remembered = typeof id === "string" && document.getElementById(id);
      if (remembered && remembered.matches("a.record-return-target[href]")) target = remembered;
    }
    if (target instanceof HTMLElement) {
      var role = target.closest("details.learning-role");
      if (role instanceof HTMLDetailsElement) {
        role.open = true;
        target.focus();
      } else {
        target.focus({ preventScroll: true });
      }
    }
  }
})();
