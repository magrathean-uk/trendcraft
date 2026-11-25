// Page-to-page motion: decides whether a navigation drills in, goes back or switches tab, and names the travelling title.
// Loaded by base.html as an ordinary (not deferred) script in <head>, because the browser fires these events before the first paint.
// Without it every page change is a plain crossfade and the order title no longer travels into the detail header.
(function () {
  "use strict";

  // Marks the page as scripted before the first paint, so styles that depend on app.js (one How It Works step at a
  // time, charts waiting until they are seen) apply from the first frame instead of after a jump.
  document.documentElement.classList.add("js");

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  var lastClickedHref = null;

  function pathOf(url) {
    try { return new URL(url, location.href).pathname.replace(/\/+$/, "") || "/"; }
    catch (error) { return null; }
  }

  function segmentsOf(path) {
    return path.split("/").filter(Boolean);
  }

  // Pages that sit one level under the Overview although their address does not say so.
  var parentOf = { "/contact": "/", "/me": "/" };

  // Same section and one level deeper is a drill-in; one level shallower is back; anything else is a tab switch.
  function directionBetween(fromPath, toPath) {
    if (!fromPath || !toPath) return "swap";
    if (parentOf[toPath] === fromPath) return "forward";
    if (parentOf[fromPath] === toPath) return "back";
    var from = segmentsOf(fromPath), to = segmentsOf(toPath);
    if (from.length && to.length && from[0] === to[0]) {
      if (to.length > from.length) return "forward";
      if (to.length < from.length) return "back";
    }
    return "swap";
  }

  function titleInThisPageFor(path) {
    var links = document.querySelectorAll("a[href]");
    for (var i = 0; i < links.length; i++) {
      if (pathOf(links[i].getAttribute("href")) === path) {
        var title = links[i].querySelector("[data-vt-title]");
        if (title) return title;
      }
    }
    return null;
  }

  function headerTitle() {
    return document.querySelector(".page-head [data-vt-title]");
  }

  function nameTitle(element) {
    if (element && !reduceMotion.matches) element.style.viewTransitionName = "hero-title";
  }

  function clearTitleNames() {
    var named = document.querySelectorAll("[data-vt-title]");
    for (var i = 0; i < named.length; i++) named[i].style.viewTransitionName = "";
    // "vt-slide" stays for the life of the page: removing it would start the arrival animations late.
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a[href]");
    if (link) lastClickedHref = link.href;
  }, true);

  // Old page, just before it is captured.
  window.addEventListener("pageswap", function (event) {
    var here = pathOf(location.href);
    try { sessionStorage.setItem("vt-from", here); } catch (error) { /* storage blocked: fall back to a crossfade */ }
    if (!event.viewTransition) return;
    var target = event.activation && event.activation.entry ? event.activation.entry.url : lastClickedHref;
    var direction = directionBetween(here, pathOf(target));
    event.viewTransition.types.add(direction);
    if (direction === "forward") nameTitle(titleInThisPageFor(pathOf(target)));
    if (direction === "back") nameTitle(headerTitle());
    event.viewTransition.finished.then(clearTitleNames, clearTitleNames);
  });

  // New page, just before its first paint.
  window.addEventListener("pagereveal", function (event) {
    if (!event.viewTransition) return;
    var here = pathOf(location.href);
    var from = null;
    if (window.navigation && navigation.activation && navigation.activation.from) from = pathOf(navigation.activation.from.url);
    if (!from) { try { from = sessionStorage.getItem("vt-from"); } catch (error) { from = null; } }
    var direction = directionBetween(from, here);
    event.viewTransition.types.add(direction);
    if (direction === "forward" || direction === "back") document.documentElement.classList.add("vt-slide");
    if (direction === "forward") nameTitle(headerTitle());
    if (direction === "back") nameTitle(titleInThisPageFor(from));
    window.__lastViewTransition = { direction: direction, from: from, to: here };
    event.viewTransition.finished.then(clearTitleNames, clearTitleNames);
  });

  // A page restored from the back-forward cache must not keep names from when it was left.
  window.addEventListener("pagehide", function () {
    try { sessionStorage.setItem("vt-from", pathOf(location.href)); } catch (error) { /* ignore */ }
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) clearTitleNames();
  });
})();
