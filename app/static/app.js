// Small page behaviours: digit roll, account menu, theme control, "last synced" age, chart draw-in,
// and the live staff page (background forms, rows that move in place, the polled audit list).
// Loaded by base.html with defer, so it runs once the page is parsed and before anyone can click.
// Without it every page still works as plain HTML and forms, but nothing rolls, draws, steps or updates in place.
(function () {
  "use strict";

  /** @param {unknown} value @returns {value is HTMLElement} */
  function isHtmlElement(value) {
    return value instanceof HTMLElement;
  }

  var root = document.documentElement;
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  // A page shows one customer. A background read answers for whichever customer the person is working in now, which
  // another tab may have changed. A reply drawn for another customer is never used: the whole page reloads, so the
  // heading, figures and rows all come from one customer again. A reply drawn for no customer holds no customer's
  // rows; the checks after this one refuse it as an unexpected page.
  /** @param {Document} fresh */
  function drawnForAnotherCustomer(fresh) {
    const drawnFor = fresh.body?.dataset.customer || "";
    return drawnFor !== "" && drawnFor !== (document.body.dataset.customer || "");
  }

  // Use the directory's existing server-rendered search while preserving the input and its caret.
  const peopleInput = document.querySelector("#people-search");
  const peopleStatus = document.querySelector("[data-people-search-status]");
  if (peopleInput instanceof HTMLInputElement && peopleInput.form && isHtmlElement(peopleStatus)) {
    const form = peopleInput.form;
    const status = peopleStatus;
    const field = peopleInput;
    peopleInput.addEventListener("pointerdown", () => { form.dataset.pointerFocus = ""; });
    peopleInput.addEventListener("blur", () => { delete form.dataset.pointerFocus; });
    document.addEventListener("keydown", event => {
      if (event.key === "Tab") delete form.dataset.pointerFocus;
    });
    const regions = ["[data-people-views]", "[data-people-clear]", "[data-people-filters]", "[data-people-roles]", "[data-people-results]"];
    let pending = 0;
    /** @type {AbortController | undefined} */
    let request;

    // The rows this page has been shown, kept so the search can narrow them with no wait: the server's own rows from
    // the page and from every reply, in the server's order, with each group's heading and the register's head. They
    // belong to this page's customer and to nothing else: a reply for another customer reloads the page before
    // anything of it is kept, and nothing is written to browser storage.
    /** @typedef {{ id: string, text: string, item: HTMLElement }} PersonRow */
    /** @typedef {{ shell: HTMLElement, list: HTMLElement | null, empty: HTMLElement | null, rows: PersonRow[] }} PeopleGroup */
    /** @type {{ shell: HTMLElement | null, groups: Map<string, PeopleGroup>, order: string[] }} */
    const known = { shell: null, groups: new Map(), order: [] };
    const results = document.querySelector("[data-people-results]");

    /** @param {string} text */
    function termsOf(text) {
      return text.trim().toLowerCase().split(/\s+/).filter(Boolean);
    }

    /** The server's rule: every word of the search is somewhere in the name and role, ignoring case.
     * @param {string} text @param {string[]} terms */
    function matches(text, terms) {
      return terms.every(term => text.includes(term));
    }

    /** Both lists are in the server's order, so a row only the older one holds goes where it stood beside the rows
     * both hold. A row the older list holds that the reply should have held, or that the reply moved, is gone.
     * @param {PersonRow[]} old @param {PersonRow[]} fresh @param {(row: PersonRow) => boolean} gone */
    function mergeRows(old, fresh, gone) {
      const at = new Map(old.map((row, index) => [row.id, index]));
      /** @type {PersonRow[]} */
      const merged = [];
      let next = 0;
      /** @param {number} end */
      const keepUntil = end => {
        for (; next < end; next++) if (!gone(old[next])) merged.push(old[next]);
      };
      for (const row of fresh) {
        const index = at.get(row.id);
        if (index !== undefined) keepUntil(index);
        merged.push(row);
      }
      keepUntil(old.length);
      return merged;
    }

    /** Learn the rows in a rendering of the register that answered the search for terms.
     * @param {Element} region @param {string[]} terms */
    function learnRows(region, terms) {
      const register = region.querySelector(".register");
      if (!(register instanceof HTMLElement)) return;
      const shell = /** @type {HTMLElement} */ (register.cloneNode(false));
      const head = register.querySelector(":scope > .register-head");
      if (head) shell.append(head.cloneNode(true));
      // A contacts-only reply has no learner groups. Keep the grouped layout for cached learners on backspace.
      if (!known.shell?.classList.contains("register-people-grouped") || !terms.length ||
          shell.classList.contains("register-people-grouped")) known.shell = shell;
      /** @type {Map<string, PeopleGroup>} */
      const fresh = new Map();
      const freshIds = new Set();
      for (const section of register.querySelectorAll(":scope > .people-group")) {
        const key = section instanceof HTMLElement ? section.dataset.peopleKey : "";
        if (!key || !(section instanceof HTMLElement)) continue;
        /** @type {PersonRow[]} */
        const rows = [];
        for (const item of section.querySelectorAll(":scope > .people-rows > li")) {
          const link = item.querySelector(".learning-person-row");
          if (!(item instanceof HTMLElement) || !(link instanceof HTMLElement) || !link.id) continue;
          rows.push({ id: link.id, text: (link.dataset.search || "").toLowerCase(), item });
          freshIds.add(link.id);
        }
        const list = section.querySelector(":scope > .people-rows");
        const empty = section.querySelector(":scope > .sheet-empty");
        const copy = /** @type {HTMLElement} */ (section.cloneNode(true));
        copy.querySelectorAll(".people-rows, .sheet-empty, .sheet-count").forEach(part => part.remove());
        [copy, ...copy.querySelectorAll(".rise")].forEach(part => part.classList.remove("rise"));
        fresh.set(key, { shell: copy, list: list ? /** @type {HTMLElement} */ (list.cloneNode(false)) : null,
          empty: empty ? /** @type {HTMLElement} */ (empty.cloneNode(true)) : null, rows });
      }
      /** @param {PersonRow} row */
      const gone = row => freshIds.has(row.id) || matches(row.text, terms);
      for (const key of new Set([...known.groups.keys(), ...fresh.keys()])) {
        const older = known.groups.get(key);
        const newer = fresh.get(key);
        const rows = mergeRows(older?.rows ?? [], newer?.rows ?? [], gone);
        const group = newer ?? older;
        if (group) known.groups.set(key, { shell: group.shell, list: newer?.list ?? older?.list ?? null,
          empty: group.empty, rows });
      }
      // The groups too, each once: one the reply holds goes where the reply puts it.
      const order = (/** @type {string[]} */ keys) => keys.map(key => ({ id: key, text: "", item: register }));
      known.order = mergeRows(order(known.order), order([...fresh.keys()]), entry => fresh.has(entry.id))
        .map(entry => entry.id);
    }

    /** Draw the known rows that match, as the server would draw them. Returns how many, or null when it cannot
     * tell (nothing known yet, or no search and nothing to show), leaving the page as it is.
     * @param {string[]} terms */
    function showKnownRows(terms) {
      if (!known.shell || !(results instanceof HTMLElement)) return null;
      const register = /** @type {HTMLElement} */ (known.shell.cloneNode(true));
      let total = 0;
      for (const key of known.order) {
        const group = known.groups.get(key);
        if (!group) continue;
        const rows = group.rows.filter(row => matches(row.text, terms));
        total += rows.length;
        if (!rows.length && !(terms.length === 0 && group.empty)) continue;
        const section = /** @type {HTMLElement} */ (group.shell.cloneNode(true));
        const title = section.querySelector(".people-group-title");
        if (title && terms.length) {
          const count = document.createElement("span");
          count.className = "sheet-count tabular";
          count.textContent = String(rows.length);
          title.append(" ", count);
        }
        if (rows.length) {
          const list = group.list ? /** @type {HTMLElement} */ (group.list.cloneNode(false)) : document.createElement("ul");
          if (!group.list) { list.className = "people-rows"; list.setAttribute("role", "list"); }
          list.append(...rows.map(row => row.item));
          section.append(list);
        } else if (group.empty) {
          section.append(group.empty.cloneNode(true));
        }
        register.append(section);
      }
      if (total) {
        results.replaceChildren(register);
      } else if (terms.length) {
        const none = document.createElement("p");
        none.className = "sheet-empty empty-text";
        none.append(Object.assign(document.createElement("span"),
          { textContent: "No matching " + (results.dataset.peopleEmpty || "people") + "." }));
        results.replaceChildren(none);
      } else {
        return null;
      }
      return total;
    }

    /** The links on the page carry the search, so one followed before the server answers returns to it.
     * @param {string} href @param {string} query */
    function withQuery(href, query) {
      const url = new URL(href, location.origin);
      if (query) url.searchParams.set("q", query); else url.searchParams.delete("q");
      return url.pathname + url.search + url.hash;
    }

    /** @param {number} count */
    function resultsText(count) {
      return count === 1 ? "1 result" : count + " results";
    }

    function searchUrl() {
      const url = new URL(form.action);
      for (const [name, value] of new FormData(form)) {
        if (typeof value === "string" && value.trim()) url.searchParams.set(name, value.trim());
      }
      return url;
    }

    // No wait: the rows already known narrow to the search as it is typed, and the server's reply, when it comes,
    // replaces them with its own rendering (the tab and role counts, rules and rows it alone can know).
    function narrowPeople() {
      const query = field.value.trim();
      const count = showKnownRows(termsOf(query));
      if (count === null) return;
      document.querySelectorAll("[data-people-views] a[href], [data-people-roles] a[href], .learning-person-row")
        .forEach(link => link.setAttribute("href", withQuery(link.getAttribute("href") || "", query)));
      const role = form.elements.namedItem("role");
      document.querySelector("[data-people-clear]")
        ?.toggleAttribute("hidden", !query && !(role instanceof HTMLInputElement && role.value));
      // A failure notice stays until a reply clears it: the quick rows are only the ones already loaded.
      if (status.classList.contains("visually-hidden")) status.textContent = resultsText(count);
    }

    async function updatePeople() {
      const controller = new AbortController();
      request = controller;
      const url = searchUrl();
      // The address follows the pause in typing, not each key: browsers refuse a page that rewrites it too often.
      try { history.replaceState(history.state, "", url); } catch (_) { /* the box still holds the search */ }
      try {
        const response = await fetch(url, { signal: controller.signal, redirect: "error" });
        if (!response.ok) throw new Error("Directory search failed");
        const html = new DOMParser().parseFromString(await response.text(), "text/html");
        if (controller.signal.aborted) return;
        if (drawnForAnotherCustomer(html)) {
          location.reload();
          return;
        }
        const nextRegions = regions.map(selector => html.querySelector(selector));
        if (nextRegions.some(region => !region)) throw new Error("Directory search returned an unexpected page");
        // Counted before the swap below moves the rows out of the fetched page.
        const count = html.querySelectorAll(".learning-person-row").length;
        const terms = termsOf(url.searchParams.get("q") || "");

        regions.forEach((selector, index) => {
          const current = document.querySelector(selector);
          const next = nextRegions[index];
          if (!current || !next) return;
          next.querySelectorAll(".rise").forEach(item => item.classList.remove("rise"));
          current.replaceChildren(...Array.from(next.childNodes));
          current.toggleAttribute("hidden", next.hasAttribute("hidden"));
        });
        if (results) learnRows(results, terms);
        status.classList.add("visually-hidden");
        status.textContent = resultsText(count);
      } catch (error) {
        if (controller.signal.aborted) return;
        status.classList.remove("visually-hidden");
        status.textContent = "Live search is unavailable. Press Enter to retry.";
      }
    }

    // Half-composed text (an input method's own letters) matches no one, so nothing changes until it is committed.
    function searchAsTyped() {
      request?.abort();
      window.clearTimeout(pending);
      narrowPeople();
      pending = window.setTimeout(updatePeople, 180);
    }
    peopleInput.addEventListener("input", event => {
      request?.abort();
      window.clearTimeout(pending);
      if (event instanceof InputEvent && event.isComposing) return;
      searchAsTyped();
    });
    peopleInput.addEventListener("compositionend", searchAsTyped);
    form.addEventListener("click", event => {
      const role = form.elements.namedItem("role");
      if (!(event.target instanceof Element) || !event.target.closest("[data-people-clear] a") ||
          event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
          (role instanceof HTMLInputElement && role.value)) return;
      event.preventDefault();
      field.value = "";
      field.focus();
      searchAsTyped();
    });
    if (results) learnRows(results, termsOf(new URLSearchParams(location.search).get("q") || ""));
    window.addEventListener("pagehide", () => {
      request?.abort();
      window.clearTimeout(pending);
    });
  }

  /* Keep restored learner and receipt links above the phone navigation. */
  if (document.querySelector(".report-roles, .catalogue-paid-spend")) {
    window.addEventListener("pageshow", function () {
      requestAnimationFrame(function () {
        var row = document.activeElement;
        var tabbar = document.querySelector(".tabbar");
        if (!(row instanceof HTMLElement) ||
            !row.matches(".report-worklist-person, .catalogue-paid-spend-source") ||
            !(tabbar instanceof HTMLElement) || getComputedStyle(tabbar).display === "none") return;
        var styles = getComputedStyle(root);
        var clearance = parseFloat(styles.getPropertyValue("--focus-w")) * 2 +
          parseFloat(styles.getPropertyValue("--s1"));
        var overlap = row.getBoundingClientRect().bottom + clearance - tabbar.getBoundingClientRect().top;
        if (overlap > 0) window.scrollBy({ top: overlap, behavior: "instant" });
      });
    });
  }

  /* Keep the buyer's price view when they return from a receipt in this tab. */
  var recordedPriceToggle = document.querySelector(".catalogue-price-toggle");
  if (recordedPriceToggle instanceof HTMLInputElement) {
    const toggle = recordedPriceToggle;
    const key = "portal-recorded-unit-prices";
    function restoreRecordedPrices() {
      try {
        const saved = sessionStorage.getItem(key);
        if (saved === "true" || saved === "false") toggle.checked = saved === "true";
      } catch (_) { /* The checkbox still works when storage is unavailable. */ }
    }
    restoreRecordedPrices();
    window.addEventListener("pageshow", restoreRecordedPrices);
    toggle.addEventListener("change", function () {
      try { sessionStorage.setItem(key, String(toggle.checked)); }
      catch (_) { /* The checkbox still works when storage is unavailable. */ }
    });
  }

  /* Compare the opened report with a fresh read without changing the figures already on screen. */
  var reportCheck = document.querySelector("[data-report-check]");
  var reportProgramme = document.querySelector(".report-programme--priority[data-report-programme]");
  var reportStatus = document.querySelector("[data-report-check-status]");
  var reportReload = document.querySelector("[data-report-check-reload]");
  var reportCompletion = document.querySelector("[data-report-check-completion]");
  var reportRoleChanges = document.querySelector("[data-report-role-changes]");
  if (reportCheck instanceof HTMLAnchorElement && reportProgramme instanceof HTMLElement &&
      reportStatus instanceof HTMLElement && reportReload instanceof HTMLAnchorElement &&
      reportCompletion instanceof HTMLAnchorElement) {
    const check = reportCheck;
    const programme = reportProgramme;
    const status = reportStatus;
    const reload = reportReload;
    const completion = reportCompletion;
    const programmePath = programme.dataset.reportProgramme;
    let checking = false;

    /** @param {HTMLElement} row @returns {{completed: number, enrolled: number} | null} */
    function completionCounts(row) {
      var completed = row.dataset.reportCompleted;
      var enrolled = row.dataset.reportEnrolled;
      if (!completed || !enrolled || !/^\d+$/.test(completed) || !/^\d+$/.test(enrolled)) return null;
      var counts = { completed: Number(completed), enrolled: Number(enrolled) };
      if (!Number.isSafeInteger(counts.completed) || !Number.isSafeInteger(counts.enrolled) ||
          counts.completed > counts.enrolled) return null;
      return counts;
    }

    /** @param {HTMLElement} row @returns {Map<string, number> | null} */
    function roleCounts(row) {
      const raw = row.dataset.reportRoleCounts;
      const expected = row.dataset.reportInProgress;
      if (!raw || !expected || !/^\d+$/.test(expected)) return null;
      const total = Number(expected);
      if (!Number.isSafeInteger(total) || total < 0 || total > 24) return null;
      try {
        /** @type {unknown} */
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed) || parsed.length > 24) return null;
        /** @type {Map<string, number>} */
        const roles = new Map();
        let sum = 0;
        for (const entry of parsed) {
          if (!Array.isArray(entry) || entry.length !== 2 || typeof entry[0] !== "string" ||
              !entry[0].trim() || entry[0] !== entry[0].trim() || roles.has(entry[0]) ||
              typeof entry[1] !== "number" || !Number.isSafeInteger(entry[1]) ||
              entry[1] < 1 || entry[1] > 24) return null;
          roles.set(entry[0], entry[1]);
          sum += entry[1];
        }
        return sum === total ? roles : null;
      } catch (_) {
        return null;
      }
    }

    check.addEventListener("click", async function (event) {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (checking) return;
      completion.hidden = true;
      completion.removeAttribute("href");
      completion.textContent = "";
      const openedRolesLabel = document.querySelector("[data-report-opened-roles]");
      const openedFigures = programme.querySelector("[data-report-opened-figures]");
      const displayedCompletion = programme.querySelector("[data-report-displayed-completion]");
      if (reportRoleChanges instanceof HTMLTableElement) {
        reportRoleChanges.hidden = true;
        reportRoleChanges.tBodies[0]?.replaceChildren();
      }
      const original = completionCounts(programme);
      if (!original || !programmePath) {
        status.textContent = "Couldn’t check for updates. Reload Reports to try again.";
        reload.textContent = "Reload Reports";
        reload.hidden = false;
        return;
      }
      checking = true;
      check.setAttribute("aria-busy", "true");
      status.textContent = "Checking for updates";
      reload.hidden = true;
      try {
        const response = await fetch("/reports", { cache: "no-store", credentials: "same-origin", redirect: "error" });
        const responseUrl = new URL(response.url, location.href);
        if (!response.ok || response.redirected || responseUrl.origin !== location.origin ||
            responseUrl.pathname !== "/reports" ||
            !response.headers.get("content-type")?.toLowerCase().includes("text/html")) throw new Error("Report unavailable");
        const fresh = new DOMParser().parseFromString(await response.text(), "text/html");
        if (drawnForAnotherCustomer(fresh)) {
          location.reload();
          return;
        }
        const matches = Array.from(fresh.querySelectorAll("[data-report-programme]")).filter(function (row) {
          return row instanceof HTMLElement && row.dataset.reportProgramme === programmePath;
        });
        if (matches.length !== 1 || !(matches[0] instanceof HTMLElement)) throw new Error("Programme unavailable");
        const current = completionCounts(matches[0]);
        if (!current) throw new Error("Completion unavailable");
        const unchanged = original.completed === current.completed && original.enrolled === current.enrolled;
        const openedRoles = roleCounts(programme);
        const currentRoles = roleCounts(matches[0]);
        let rolesChanged = false;
        if (openedRoles && currentRoles && reportRoleChanges instanceof HTMLTableElement) {
          const body = reportRoleChanges.tBodies[0];
          if (body) {
            const names = Array.from(new Set([...openedRoles.keys(), ...currentRoles.keys()]))
              .sort((a, b) => a.localeCompare(b, "en-GB"));
            for (const name of names) {
              const before = openedRoles.get(name) || 0;
              const after = currentRoles.get(name) || 0;
              if (before === after) continue;
              const tr = document.createElement("tr");
              const role = document.createElement("th");
              role.scope = "row";
              role.textContent = name;
              const opened = document.createElement("td");
              opened.textContent = before.toLocaleString("en-GB");
              const now = document.createElement("td");
              now.textContent = after.toLocaleString("en-GB");
              tr.append(role, opened, now);
              body.append(tr);
              rolesChanged = true;
            }
            reportRoleChanges.hidden = !rolesChanged;
          }
        }
        const retainReference = (!openedRoles || !currentRoles) &&
          openedFigures instanceof HTMLElement && !openedFigures.hidden;
        const showReference = !unchanged || rolesChanged || retainReference;
        if (openedFigures instanceof HTMLElement) openedFigures.hidden = !showReference;
        if (openedRolesLabel instanceof HTMLElement) openedRolesLabel.hidden = !showReference;
        if (displayedCompletion && showReference) {
          displayedCompletion.textContent = "Latest completion when you opened this report";
        }
        if (showReference) {
          reload.textContent = "Show updated report";
          reload.hidden = false;
        }
        if (unchanged) {
          if (rolesChanged) {
            status.textContent = "Overall completion is unchanged. Follow-up changed by role.";
          } else if (retainReference) {
            status.textContent = "Overall completion is unchanged. Current follow-up counts could not be checked.";
          } else {
            status.textContent = "Completion unchanged since you opened this report";
          }
        } else {
          status.textContent = "Since opening Reports, completion changed " + original.completed.toLocaleString("en-GB") +
            " of " + original.enrolled.toLocaleString("en-GB") + " → " +
            current.completed.toLocaleString("en-GB") + " of " + current.enrolled.toLocaleString("en-GB") +
            ".";
          if (current.completed > original.completed) {
            try {
              const latest = matches[0].querySelector(".report-latest-link");
              if (latest instanceof HTMLAnchorElement) {
                const target = new URL(latest.getAttribute("href") || "", location.href);
                const learner = /^#learner-([a-f0-9-]{36})$/i.exec(target.hash);
                const name = latest.querySelector("span");
                const date = latest.querySelector("time");
                const previous = learner && Array.from(document.querySelectorAll(".report-worklist-person")).find(function (row) {
                  if (!(row instanceof HTMLAnchorElement)) return false;
                  const person = new URL(row.getAttribute("href") || "", location.href);
                  return person.origin === location.origin && person.pathname === "/people/" + learner[1] &&
                    person.searchParams.get("programme") === programmePath.split("/").pop();
                });
                if (learner && previous && name && date instanceof HTMLTimeElement && target.origin === location.origin &&
                    target.pathname === programmePath && /^\d{4}-\d{2}-\d{2}$/.test(date.dateTime) &&
                    name.textContent?.trim() && date.textContent?.trim()) {
                  completion.href = target.pathname + target.hash;
                  completion.textContent = name.textContent.trim() + " · completed " + date.textContent.trim();
                  completion.hidden = false;
                }
              }
            } catch (_) { /* The aggregate remains available if the completion link is malformed. */ }
          }
        }
      } catch (error) {
        status.textContent = "Couldn’t check for updates. Reload Reports to try again.";
        reload.textContent = "Reload Reports";
        reload.hidden = false;
      } finally {
        checking = false;
        check.removeAttribute("aria-busy");
      }
    });
  }

  // iOS Safari only shows :active press feedback when a touch listener exists.
  document.addEventListener("touchstart", function () {}, { passive: true });

  /* ---------- Digit roll ---------- */

  // Replace each digit with a strip 0..digit inside a one-line window, then slide the strips. The final number is
  // already on the page from the server, so nothing changes width or height.
  /** @param {HTMLElement} element */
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

  /** @param {HTMLElement} element */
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
        built.strips.forEach(function (strip) { strip.style.transform = strip.dataset.rollTo || ""; });
      });
    });
  }

  function rollMetricsWhenSeen() {
    var metrics = document.querySelectorAll("[data-roll]");
    if (!metrics.length || reduceMotion.matches || root.classList.contains("skip-entrance") || !("IntersectionObserver" in window)) return;
    var observer = new IntersectionObserver(function (entries) {
      // Navigation can begin a page transition after the observer has been installed.
      if (root.classList.contains("skip-entrance")) { observer.disconnect(); return; }
      entries.forEach(function (entry) {
        if (!entry.isIntersecting || document.hidden) return;
        if (!(entry.target instanceof HTMLElement)) return;
        observer.unobserve(entry.target);
        rollDigits(entry.target);
      });
    }, { threshold: 0.6 });
    metrics.forEach(function (metric) { observer.observe(metric); });
  }

  /* ---------- One-use completion check ---------- */
  // The server-rendered date is authoritative; storage only records intent and never learner data.
  (function () {
    var key = "portal-completion-check";
    var notice = document.querySelector("[data-completion-recorded]");
    try {
      var raw = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      if (raw && notice instanceof HTMLElement) {
        /** @type {unknown} */
        var marker = JSON.parse(raw);
        if (marker && typeof marker === "object" && "url" in marker && "expires" in marker &&
            typeof marker.url === "string" && typeof marker.expires === "number" &&
            marker.url === location.href && document.referrer === marker.url && marker.expires >= Date.now() &&
            notice.dataset.completionRecorded === "yes") {
          const completionNotice = notice;
          setTimeout(function () { completionNotice.textContent = "Completion now recorded"; }, 0);
        }
      }
    } catch (_) { /* Storage may be unavailable or contain an invalid marker. */ }
    if (!(notice instanceof HTMLElement) || notice.dataset.completionRecorded !== "no") return;
    var link = notice.closest(".person-record")?.querySelector(".learning-status-recheck");
    if (!(link instanceof HTMLAnchorElement)) return;
    const recheckLink = link;
    recheckLink.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey ||
          event.altKey || recheckLink.href !== location.href) return;
      try {
        sessionStorage.setItem(key, JSON.stringify({ url: recheckLink.href, expires: Date.now() + 15000 }));
      } catch (_) { /* The normal link still works without storage. */ }
    });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        try { sessionStorage.removeItem(key); } catch (_) { /* Storage is optional. */ }
      }
    });
  })();

  /* ---------- Copy account support details ---------- */

  var supportDetails = document.querySelector(".service-account-identifiers");
  if (supportDetails instanceof HTMLDetailsElement) {
    var supportDisclosure = supportDetails;
    var copySupport = supportDetails.querySelector("[data-copy-support]");
    var copyStatus = supportDetails.querySelector("[data-copy-support-status]");
    var supportRows = supportDetails.querySelectorAll("dl > div");
    if (copySupport instanceof HTMLButtonElement && copyStatus instanceof HTMLElement && supportRows.length === 2) {
      copySupport.hidden = false;
      copySupport.addEventListener("click", function () {
        if (!supportDisclosure.open) return;
        var details = Array.from(supportRows, function (row) {
          var label = row.querySelector("dt");
          var value = row.querySelector("dd");
          return (label ? label.textContent.trim() : "") + ": " + (value ? value.textContent.trim() : "");
        }).join("\n");
        function copyFailed() {
          if (copyStatus instanceof HTMLElement) copyStatus.textContent = "Could not copy. Select the details above and copy them manually.";
        }
        if (!navigator.clipboard || !navigator.clipboard.writeText) { copyFailed(); return; }
        navigator.clipboard.writeText(details).then(function () {
          if (copyStatus instanceof HTMLElement) copyStatus.textContent = "Support details copied.";
        }).catch(copyFailed);
      });
    }
  }

  /* ---------- Account popover ---------- */

  var popover = document.getElementById("account-popover");
  var scrim = document.querySelector(".scrim");
  /** @type {HTMLElement | null} */
  var openedBy = null;

  /** @returns {HTMLElement[]} */
  function popoverButtons() {
    return Array.from(document.querySelectorAll("[data-popover-for='account-popover']")).filter(isHtmlElement);
  }

  // From the sidebar, the popover opens a small gap above the account button's real top edge, so a button that
  // wraps the customer name onto two lines is never covered. The phone layout positions it from the top instead.
  /** @param {HTMLElement} button */
  function anchorPopoverAbove(button) {
    if (!button.classList.contains("account-button-wide")) return;
    if (!popover) return;
    var gap = parseFloat(getComputedStyle(root).getPropertyValue("--s2")) || 0;
    var bottom = window.innerHeight - button.getBoundingClientRect().top + gap;
    popover.style.setProperty("--popover-bottom", bottom + "px");
  }

  /** @param {boolean} open @param {HTMLElement | null} [button] */
  function setPopoverOpen(open, button) {
    if (!popover) return;
    var focusTarget = !open && openedBy && popover.contains(document.activeElement) ? openedBy : null;
    popover.classList.toggle("is-open", open);
    if (scrim) scrim.classList.toggle("is-open", open);
    if (open) popover.removeAttribute("inert"); else popover.setAttribute("inert", "");
    if (open && button) anchorPopoverAbove(button);
    popoverButtons().forEach(function (each) { each.setAttribute("aria-expanded", open ? "true" : "false"); });
    if (open) {
      openedBy = button || null;
      if (button && button.dataset.keyboardActivation === "true") {
        var firstControl = popover.querySelector("button:not(:disabled), a[href], [tabindex]:not([tabindex='-1'])");
        if (firstControl instanceof HTMLElement) firstControl.focus({ preventScroll: true });
      }
    } else if (focusTarget) {
      focusTarget.focus();
    }
  }

  function popoverIsOpen() {
    return Boolean(popover && popover.classList.contains("is-open"));
  }

  popoverButtons().forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.stopPropagation();
      button.dataset.keyboardActivation = event.detail === 0 ? "true" : "false";
      setPopoverOpen(!popoverIsOpen(), button);
      delete button.dataset.keyboardActivation;
    });
  });

  document.addEventListener("click", function (event) {
    if (!popover) return;
    if (popoverIsOpen() && (!(event.target instanceof Node) || !popover.contains(event.target))) setPopoverOpen(false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && popoverIsOpen()) setPopoverOpen(false);
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) setPopoverOpen(false);
  });

  /* ---------- Organisation switcher ---------- */
  // A native disclosure that already opens and posts without this code. Here: Escape closes it and returns focus
  // to its summary, a click anywhere else closes it, opening it from the keyboard moves focus to the current
  // organisation, as the account menu moves focus into itself, and the arrow keys move between organisations.

  /** @returns {HTMLDetailsElement[]} */
  function organisationSwitchers() {
    return Array.from(document.querySelectorAll("details[data-org-switch]")).filter(function (each) {
      return each instanceof HTMLDetailsElement;
    });
  }

  organisationSwitchers().forEach(function (switcher) {
    var summary = switcher.querySelector("summary");
    if (!(summary instanceof HTMLElement)) return;
    summary.addEventListener("click", function (event) {
      switcher.dataset.keyboardActivation = event.detail === 0 ? "true" : "false";
    });
    switcher.addEventListener("toggle", function () {
      if (switcher.open && switcher.dataset.keyboardActivation === "true") {
        var current = switcher.querySelector(".org-option[aria-current='true']") || switcher.querySelector(".org-option");
        if (current instanceof HTMLElement) current.focus({ preventScroll: true });
      }
      delete switcher.dataset.keyboardActivation;
    });
  });

  // In the open list the arrow keys, Home and End move between organisations, as in any menu; Tab still works.
  organisationSwitchers().forEach(function (switcher) {
    switcher.addEventListener("keydown", function (event) {
      if (!switcher.open || !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      var options = Array.from(switcher.querySelectorAll(".org-option")).filter(isHtmlElement);
      if (!options.length) return;
      var at = options.indexOf(/** @type {HTMLElement} */ (document.activeElement));
      var next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
        : event.key === "ArrowDown" ? Math.min(options.length - 1, at + 1) : Math.max(0, at < 0 ? 0 : at - 1);
      options[next].focus();
      event.preventDefault();
    });
  });

  document.addEventListener("click", function (event) {
    organisationSwitchers().forEach(function (switcher) {
      if (switcher.classList.contains("org-switch-menu")) return;
      if (switcher.open && (!(event.target instanceof Node) || !switcher.contains(event.target))) switcher.open = false;
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    organisationSwitchers().forEach(function (switcher) {
      if (!switcher.open || switcher.classList.contains("org-switch-menu")) return;
      var hadFocus = switcher.contains(document.activeElement);
      switcher.open = false;
      var summary = switcher.querySelector("summary");
      if (hadFocus && summary instanceof HTMLElement) summary.focus();
      // Captured first, so inside the phone's account menu one Escape closes the list and a second the menu.
      event.stopPropagation();
    });
  }, true);
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) organisationSwitchers().forEach(function (switcher) { switcher.open = switcher.classList.contains("org-switch-menu"); });
  });

  /* ---------- Theme ---------- */
  // The choice goes into the theme cookie, which the server reads, so the next page paints in it with no flash.
  // The page crossfades at swap speed (motion.css) where the browser has view transitions.

  /** @param {string} name */
  function chromeColour(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  // The switch and the stored choice change at once, so the click answers immediately; the colours
  // follow in the crossfade, which may first wait for the browser to capture the page.
  /** @param {string} theme */
  function markTheme(theme) {
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-checked", theme === "dark" ? "true" : "false");
    });
    document.cookie = "theme=" + theme + "; path=/; max-age=31536000; samesite=lax";
  }

  /** @param {string} theme */
  function applyTheme(theme) {
    root.dataset.theme = theme;
    var scheme = document.querySelector("meta[name='color-scheme']");
    if (scheme) scheme.setAttribute("content", theme);
    document.querySelectorAll("meta[name='theme-color']").forEach(function (meta) {
      meta.setAttribute("content", chromeColour(theme === "dark" ? "--chrome-dark" : "--chrome-light"));
    });
  }

  // A view transition can defer its callback until after a later click has changed the selection.
  var selectedTheme = root.dataset.theme === "dark" ? "dark" : "light";
  document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
    button.addEventListener("click", function () {
      selectedTheme = button.getAttribute("aria-checked") === "true" ? "light" : "dark";
      markTheme(selectedTheme);
      if (root.dataset.theme === selectedTheme || !document.startViewTransition || document.hidden) {
        applyTheme(selectedTheme);
        return;
      }
      document.startViewTransition(function () { applyTheme(selectedTheme); });
    });
  });

  /* ---------- "Last synced" age ---------- */

  // The same wording as describe_age in app/main.py, so the age never changes style when it ticks over.
  /** @param {string | null} isoTime @returns {string | null} */
  function describeAge(isoTime) {
    if (isoTime === null) return null;
    var seconds = (Date.now() - new Date(isoTime).getTime()) / 1000;
    if (!isFinite(seconds)) return null;
    if (seconds < 90) return "just now";
    if (seconds < 90 * 60) return Math.round(seconds / 60) + " minutes ago";
    if (seconds < 36 * 3600) return Math.round(seconds / 3600) + " hours ago";
    return Math.round(seconds / 86400) + " days ago";
  }

  // A changed age is replaced with a short fade, the same way a sync replaces Admin's sync time.
  function refreshAges() {
    if (document.hidden) return;
    document.querySelectorAll("time.age[datetime]").forEach(function (candidate) {
      if (!(candidate instanceof HTMLTimeElement)) return;
      var time = candidate;
      var text = describeAge(time.getAttribute("datetime"));
      if (!text || time.textContent === text) return;
      var fresh = time.cloneNode(false);
      if (!(fresh instanceof HTMLTimeElement)) return;
      fresh.textContent = text;
      fresh.classList.add("swap-in");
      time.replaceWith(fresh);
    });
  }

  setInterval(refreshAges, 60000);
  document.addEventListener("visibilitychange", refreshAges);

  /* ---------- Tokens the scripts need (speeds live in tokens.css, never here) ---------- */

  /** @param {string} name */
  function tokenMilliseconds(name) {
    var value = getComputedStyle(root).getPropertyValue(name).trim();
    var number = parseFloat(value);
    if (!isFinite(number)) return 0;
    return /ms$/.test(value) ? number : number * 1000;
  }

  /* ---------- Charts: draw in once when first seen ---------- */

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

  /* ---------- Staff page: forms in the background, rows that move in place, the live audit list ---------- */

  var liveRegions = "[data-live] > [data-key]";

  /** @param {Element} element */
  function textOf(element) {
    // A row's tick boxes count as part of its text, so a row whose access changed elsewhere is replaced and flashes.
    var ticks = Array.from(element.querySelectorAll("input[type='checkbox']"), function (box) {
      return box instanceof HTMLInputElement && box.checked ? "1" : "0";
    }).join("");
    return (element.textContent || "").replace(/\s+/g, " ").trim() + (ticks ? " " + ticks : "");
  }

  /** @returns {Map<string, RowPosition>} */
  function positionsNow() {
    var found = new Map();
    document.querySelectorAll(liveRegions).forEach(function (candidate) {
      if (!(candidate instanceof HTMLElement)) return;
      var key = candidate.getAttribute("data-key");
      if (key === null) return;
      found.set(key, { box: candidate.getBoundingClientRect(), text: textOf(candidate) });
    });
    return found;
  }

  /** @param {HTMLElement} element @param {string} className */
  function restartAnimation(element, className) {
    element.classList.remove(className);
    void element.offsetWidth; // a fresh start for an animation that ran before
    element.classList.add(className);
  }

  // Each kept row starts where it was and travels to where it is now (transform only), so its neighbours make room
  // smoothly; a new row slides in; a row whose words changed flashes a tint.
  /** @param {Map<string, RowPosition>} before */
  function animateFrom(before) {
    var travel = !reduceMotion.matches;
    document.querySelectorAll(liveRegions).forEach(function (candidate) {
      if (!(candidate instanceof HTMLElement)) return;
      var key = candidate.getAttribute("data-key");
      if (key === null) return;
      var element = candidate;
      var was = before.get(key);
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

  /** @param {Element} row */
  function hasUnsavedChoices(row) {
    // A tick box or a choice the person changed and has not saved yet.
    return Array.from(row.querySelectorAll("input[type='checkbox'], option")).some(function (choice) {
      if (choice instanceof HTMLInputElement) return choice.checked !== choice.defaultChecked;
      return choice instanceof HTMLOptionElement && choice.selected !== choice.defaultSelected;
    });
  }

  /** @param {Element} row */
  function markChoicesSaved(row) {
    row.querySelectorAll("input[type='checkbox']").forEach(function (box) {
      if (box instanceof HTMLInputElement) box.defaultChecked = box.checked;
    });
  }

  // Bring this page up to date from a freshly fetched copy of it, region by region, keeping unchanged rows. A row
  // with choices not yet saved is kept as it is, so saving one row never throws away ticks in another; the row
  // just saved (savedKey) is brought up to date like any other.
  /** @param {Document} nextDocument @param {string | null} [savedKey] */
  function updatePageFrom(nextDocument, savedKey) {
    var before = positionsNow();
    nextDocument.querySelectorAll("[data-live]").forEach(function (nextRegion) {
      var regionName = nextRegion.getAttribute("data-live");
      if (regionName === null) return;
      var region = document.querySelector("[data-live='" + CSS.escape(regionName) + "']");
      if (!region) return;
      var currentRegion = region;
      var children = Array.from(nextRegion.children, function (nextChild) {
        var key = nextChild.getAttribute("data-key");
        var kept = key && currentRegion.querySelector(":scope > [data-key='" + CSS.escape(key) + "']");
        if (kept && key === savedKey) markChoicesSaved(kept);
        if (kept && key !== savedKey && hasUnsavedChoices(kept)) return kept;
        if (kept && textOf(kept) === textOf(nextChild)) return kept;
        var fresh = document.importNode(nextChild, true);
        if (kept && (regionName === "pending" || regionName === "members")) {
          var previousDetails = kept.querySelector(".access-details");
          var freshDetails = fresh.querySelector(".access-details");
          if (previousDetails instanceof HTMLDetailsElement && freshDetails instanceof HTMLDetailsElement) {
            freshDetails.open = previousDetails.open;
          }
        }
        return fresh;
      });
      currentRegion.replaceChildren(...children);
    });
    nextDocument.querySelectorAll("[data-swap]").forEach(function (nextElement) {
      var swapName = nextElement.getAttribute("data-swap");
      if (swapName === null) return;
      var element = document.querySelector("[data-swap='" + CSS.escape(swapName) + "']");
      if (!element || element.innerHTML === nextElement.innerHTML) return; // the markup, so a new time counts too
      var fresh = document.importNode(nextElement, true);
      if (!(fresh instanceof HTMLElement)) return;
      fresh.classList.add("swap-in");
      element.replaceWith(fresh);
    });
    animateFrom(before);
    trimAuditList();
  }

  /** @param {HTMLButtonElement | null} button @param {boolean} busy */
  function setBusy(button, busy) {
    if (!button) return;
    button.classList.toggle("is-busy", busy);
    button.setAttribute("aria-busy", busy ? "true" : "false");
    var fill = button.querySelector(".activity-fill");
    if (!(fill instanceof HTMLElement)) return;
    var activityFill = fill;
    // The sweep runs again for as long as the work does, and stops with it.
    // Two identical sweeps take turns: changing the animation's name starts it again without touching the label.
    activityFill.onanimationend = busy ? function () { activityFill.classList.toggle("is-again"); } : null;
  }

  /** @param {number} milliseconds */
  function pause(milliseconds) {
    return new Promise(function (resolve) { setTimeout(resolve, milliseconds); });
  }

  var adminSavePending = false;

  /** @typedef {{element: HTMLElement, key: string | null, region: string | null, action: string | null, index: number}} FocusPlace */

  var focusableInForm = "summary, input, select, button";

  // Where the keyboard focus is, kept in a form that survives the row being drawn again.
  /** @returns {FocusPlace | null} */
  function focusPlace() {
    var active = document.activeElement;
    if (!(active instanceof HTMLElement) || active === document.body) return null;
    var row = active.closest("[data-live] > [data-key]");
    var form = active.closest("form[data-live-form]");
    var scope = row || form;
    return {
      element: active,
      key: row ? row.getAttribute("data-key") : null,
      region: row && row.parentElement ? row.parentElement.getAttribute("data-live") : null,
      action: form ? form.getAttribute("action") : null,
      index: scope ? Array.from(scope.querySelectorAll(focusableInForm)).indexOf(active) : -1
    };
  }

  // Put the focus back where it was after the page brought itself up to date: on the same control, or, when its row
  // was drawn again, on the same control of the new row (its Save button when the row moved to another list).
  /** @param {FocusPlace | null} place */
  function restoreFocus(place) {
    if (!place) return;
    /** @type {Element | null | undefined} */
    var target = place.element.isConnected ? place.element : null;
    if (!target && place.key) {
      var row = document.querySelector("[data-live] > [data-key='" + CSS.escape(place.key) + "']");
      var sameList = row && row.parentElement && row.parentElement.getAttribute("data-live") === place.region;
      if (row) target = (sameList ? row.querySelectorAll(focusableInForm)[place.index] : null) || row.querySelector("button[type='submit']");
    } else if (!target && place.action) {
      var form = document.querySelector("form[data-live-form][action='" + CSS.escape(place.action) + "']");
      if (form) target = form.querySelectorAll(focusableInForm)[place.index] || form.querySelector("button[type='submit']");
    }
    if (target instanceof HTMLElement && document.activeElement !== target) target.focus({ preventScroll: true });
  }

  /** @param {HTMLFormElement} form */
  function sendInBackground(form) {
    var buttonCandidate = form.querySelector("button[type='submit']");
    var button = buttonCandidate instanceof HTMLButtonElement ? buttonCandidate : null;
    var started = performance.now();
    var body = new URLSearchParams(Array.from(new FormData(form).entries(), function (entry) {
      return [entry[0], String(entry[1])];
    }));
    // Each reply refreshes all Admin regions, so only one form can write while that reply is pending.
    var controls = Array.from(document.querySelectorAll("form[data-live-form] :enabled")).filter(function (control) {
      return control instanceof HTMLButtonElement || control instanceof HTMLInputElement || control instanceof HTMLSelectElement;
    });
    var savedRow = form.closest("[data-live] > [data-key]");
    var savedKey = savedRow ? savedRow.getAttribute("data-key") : null;
    // The focused control is only marked unavailable, not disabled, so the keyboard focus stays where it was;
    // adminSavePending stops it acting meanwhile.
    var place = focusPlace();
    adminSavePending = true;
    controls.forEach(function (control) {
      if (place && control === place.element) control.setAttribute("aria-disabled", "true");
      else control.disabled = true;
    });
    setBusy(button, true);
    fetch(form.action, {
      method: "POST",
      body: body,
      headers: { "Accept": "text/html" },
      credentials: "same-origin"
    }).then(function (reply) {
      if (!reply.ok) throw new Error("refused");
      if (reply.redirected && /\/admin\/operations$/.test(new URL(reply.url).pathname)) return reply;
      return fetch("/admin/operations", { credentials: "same-origin", headers: { "Accept": "text/html" } });
    }).then(function (reply) {
      if (!reply.ok) throw new Error("page");
      return reply.text();
    }).then(function (html) {
      var wait = tokenMilliseconds("--busy-min") - (performance.now() - started);
      return pause(Math.max(0, wait)).then(function () {
        setBusy(button, false);
        updatePageFrom(new DOMParser().parseFromString(html, "text/html"), savedKey);
        controls.forEach(function (control) {
          control.disabled = false;
          control.removeAttribute("aria-disabled");
        });
        adminSavePending = false;
        restoreFocus(place);
      });
    }).catch(function () {
      // The outcome is unknown: the save may have committed and only the answer been lost. Sending it again could
      // undo a newer decision, so it is never resent by itself. Admin reloads to show what is saved; another write
      // takes another press of Save.
      setBusy(button, false);
      try { sessionStorage.setItem(ADMIN_UNCONFIRMED, "1"); } catch (_) { /* The reload still shows the saved state. */ }
      location.assign("/admin/operations");
    });
  }

  var ADMIN_UNCONFIRMED = "portal-admin-unconfirmed";
  var unconfirmedNotice = document.querySelector("[data-admin-unconfirmed]");
  if (unconfirmedNotice instanceof HTMLElement) {
    try {
      if (sessionStorage.getItem(ADMIN_UNCONFIRMED) === "1") {
        sessionStorage.removeItem(ADMIN_UNCONFIRMED);
        unconfirmedNotice.hidden = false;
      }
    } catch (_) { /* Without storage the page still shows the saved state, without the note. */ }
  }

  document.addEventListener("submit", function (event) {
    if (!(event.target instanceof HTMLFormElement)) return;
    var form = event.target;
    if (!form.matches("form[data-live-form]")) return;
    event.preventDefault();
    if (adminSavePending) return;
    sendInBackground(form);
  });

  // The audit list: ask for new rows while the page is visible; new ones slide in at the top.
  var auditListCandidate = document.querySelector("[data-audit-list]");
  var auditList = auditListCandidate instanceof HTMLUListElement ? auditListCandidate : null;
  var auditTemplateCandidate = document.getElementById("audit-row-template");
  var auditTemplate = auditTemplateCandidate instanceof HTMLTemplateElement ? auditTemplateCandidate : null;
  /** @type {string | null} */
  var auditTag = null;

  /** @typedef {{box: DOMRect, text: string}} RowPosition */
  /** @typedef {{label: string, value: string, is_id: boolean}} AuditDetail */
  /** @typedef {{key: string, event: string, icon: string, tone: string, outcome: string, time_text: string, date_text: string, details: AuditDetail[], classification: string, classification_tone: string}} AuditRow */

  /** @param {unknown} value @returns {value is Record<string, unknown>} */
  function isRecord(value) {
    return typeof value === "object" && value !== null && !Array.isArray(value);
  }

  /** @param {unknown} value @returns {value is unknown[]} */
  function isUnknownArray(value) {
    return Array.isArray(value);
  }

  /** @param {unknown} value @returns {value is AuditDetail} */
  function isAuditDetail(value) {
    return isRecord(value) && typeof value.label === "string" && typeof value.value === "string" && typeof value.is_id === "boolean";
  }

  /** @param {unknown} value @returns {value is AuditRow} */
  function isAuditRow(value) {
    if (!isRecord(value) || !isUnknownArray(value.details)) return false;
    return typeof value.key === "string" && typeof value.event === "string" && typeof value.icon === "string" &&
      typeof value.tone === "string" && typeof value.outcome === "string" && typeof value.time_text === "string" &&
      typeof value.date_text === "string" && value.details.every(isAuditDetail) &&
      typeof value.classification === "string" && typeof value.classification_tone === "string";
  }

  /** @param {unknown} value @returns {AuditRow[]} */
  function auditRowsFrom(value) {
    if (!isUnknownArray(value)) throw new TypeError("Invalid audit row response");
    /** @type {AuditRow[]} */
    var rows = [];
    value.forEach(function (candidate) {
      if (!isAuditRow(candidate)) throw new TypeError("Invalid audit row response");
      rows.push(candidate);
    });
    return rows;
  }

  function trimAuditList() {
    var list = auditList;
    if (!list) return;
    var limit = Number(list.dataset.auditLimit) || 30;
    var rows = list.querySelectorAll(":scope > [data-key]");
    for (var i = limit; i < rows.length; i++) rows[i].remove();
  }

  // An identifier is always shown whole; like id_text in _parts.html, it may wrap after a hyphen.
  /** @param {string} text */
  function wholeIdentifier(text) {
    var holder = document.createElement("span");
    holder.className = "id";
    String(text).split("-").forEach(function (part, index, parts) {
      holder.appendChild(document.createTextNode(index < parts.length - 1 ? part + "-" : part));
      if (index < parts.length - 1) holder.appendChild(document.createElement("wbr"));
    });
    return holder;
  }

  /** @param {HTMLTemplateElement} template @param {AuditRow} values @returns {HTMLLIElement} */
  function auditRowFrom(template, values) {
    var templateRow = template.content.firstElementChild;
    if (!(templateRow instanceof HTMLLIElement)) throw new TypeError("Audit row template must start with a list item");
    var row = templateRow.cloneNode(true);
    if (!(row instanceof HTMLLIElement)) throw new TypeError("Audit row clone must remain a list item");
    row.dataset.key = values.key;
    row.querySelectorAll("[data-field]").forEach(function (candidate) {
      if (!(candidate instanceof HTMLElement)) return;
      var field = candidate;
      var name = field.getAttribute("data-field");
      if (name === "event" || name === "outcome" || name === "time_text" || name === "date_text" || name === "classification") {
        field.textContent = values[name];
      }
    });
    row.querySelectorAll("[data-field-tone]").forEach(function (candidate) {
      if (!(candidate instanceof HTMLElement)) return;
      var field = candidate;
      var name = field.getAttribute("data-field-tone");
      if (name !== "tone" && name !== "classification_tone") return;
      field.className = field.className.replace(/\btone-\S+/, "tone-" + (values[name] || "neutral"));
    });
    row.querySelectorAll("[data-details]").forEach(function (candidate) {
      if (!(candidate instanceof HTMLElement)) return;
      var list = candidate;
      if (list.getAttribute("data-details") !== "details") return;
      var items = values.details;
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
      if (use.getAttribute("data-field-icon") === "icon") use.setAttribute("href", "#i-" + values.icon);
    });
    var badge = row.querySelector("[data-field='classification']");
    if (badge instanceof HTMLElement) badge.hidden = !values.classification;
    return row;
  }

  /** @param {AuditRow[]} rows */
  function addNewAuditRows(rows) {
    const list = auditList;
    const template = auditTemplate;
    if (!list || !template) return;
    var fresh = rows.filter(function (values) {
      return !list.querySelector(":scope > [data-key='" + CSS.escape(values.key) + "']");
    });
    if (!fresh.length) return;
    const templateElement = template;
    var items = fresh.map(function (values) { return auditRowFrom(templateElement, values); });
    var before = positionsNow();
    var empty = list.querySelector(":scope > .empty");
    if (empty) empty.remove();
    list.prepend(...items);
    animateFrom(before);
    trimAuditList();
  }

  function pollAudit() {
    if (!auditList || !auditTemplate || document.hidden) return;
    var headers = new Headers({ "Accept": "application/json" });
    if (auditTag) headers.set("If-None-Match", auditTag);
    fetch("/admin/audit-rows", { headers: headers, credentials: "same-origin" }).then(function (reply) {
      if (reply.status !== 200) return null;
      return reply.json().then(function (value) {
        addNewAuditRows(auditRowsFrom(value));
        auditTag = reply.headers.get("ETag");
      });
    }).catch(function () { /* the next poll tries again */ });
  }

  if (auditList && auditTemplate) {
    setInterval(pollAudit, tokenMilliseconds("--poll"));
    document.addEventListener("visibilitychange", function () { if (!document.hidden) pollAudit(); });
  }

  rollMetricsWhenSeen();
  drawChartsWhenSeen();
})();
