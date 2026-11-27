// The shared document crossfade and return focus for linked records.
// Loaded in the head so navigation events are handled before first paint.
(function () {
  "use strict";

  // Enable the scripted presentation before app.js runs.
  document.documentElement.classList.add("js");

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

  // Finish an interrupted reveal before the outgoing page is captured.
  window.addEventListener("pageswap", function () {
    if (activeReveal) {
      activeReveal.skipTransition();
      activeReveal = null;
    }
  });

  // The document crossfade replaces individual arrival animations on navigation.
  window.addEventListener("pagereveal", function (event) {
    if (!event.viewTransition) return;
    var transition = event.viewTransition;
    activeReveal = transition;
    document.documentElement.classList.add("skip-entrance");
    function clearReveal() {
      if (activeReveal === transition) activeReveal = null;
    }
    transition.finished.then(clearReveal, clearReveal);
  });

  window.addEventListener("pageshow", function (event) {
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
  });
})();
