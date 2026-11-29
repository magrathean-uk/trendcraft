# Decisions

The decisions that shape TrendCraft, each with its reason, grouped by area. A decision that was later replaced appears only in its current form.

## Structure

- **Top-level folders `app/`, `migrations/`, `demo_data/`, `checks/`, `tests/`, `infra/`, `tools/`, `docs/`, with one module per area under `app/web/routes`, one template folder per kind and one test folder per suite**, and every source file opens with three lines on what it is for, what uses it and what breaks without it. A reader finds any file in two or three steps and knows why it exists.
- **Plain SQL migrations** applied in name order by `app/cli.py`, with no migration framework, and an applied file is never edited. Fewer moving parts to explain, and deployed databases depend on exactly what was applied.
- **Pinned dependencies** in `requirements.txt`, test tools in `requirements-dev.txt`. Installs are reproducible.
- **Gunicorn runs `uvicorn_worker.UvicornWorker`.** `uvicorn.workers` is deprecated in the pinned uvicorn.
- **No hosted pipeline.** `./check.sh` runs every check locally, including the infrastructure dry runs, and releases are run by hand from the operator's Mac. One operator and one environment; the same checks run wherever the code is checked out.
- **`check.sh --quick` skips the browser suite.** The browser suite takes several minutes; the full run is the gate before a release.

## Keeping customers apart

- **One shared SQL helper, `current_customer_id()`** (stable, security invoker), holds the `nullif` expression, and every customer policy must equal exactly `(customer_id = current_customer_id())`. There is one place to get it right, and the build check pins both, so `... OR true` is caught.
- **`customers` is keyed on `customer_id`; every other reference into a customer table is composite** and includes `customer_id`. A row can never point at another customer's row.
- **Users are keyed by a stored `user_key`** ("tenant:object") compared as text with `app.user_key`. An unset or empty setting matches nothing, with no casts to fail.
- **Any policy reaching `portal_app` on a customer table other than the pinned one fails the build check**, directly or through an inherited role, restrictive and duplicate policies included. Permissive policies add up, so one extra policy would widen what the app sees.
- **`portal_owner` also holds `portal_ops` without inheriting it.** Reset and grant-staff then run under forced row-level security like everything else; the owner alone reads no customer rows.
- **The migration record has forced row-level security and an owner-only policy.** The app has no reason to read it.
- **The build check's allow-list of non-customer tables names each with its schema.** A same-named table in another schema still counts as a customer table.
- **`portal_app` reads only the time and snapshot columns of `sync_status`.** The counts and the change summary name other customers' records, so only staff read them.
- **The pool resets role and settings when a connection comes back, and discards one that is not back to the app login.** A second safety net under the per-transaction settings.
- **Write-isolation tests grant write permission inside a rolled-back transaction, then act as `portal_app` with no `WHERE` on `customer_id`.** A filter on `customer_id` pulls in the read policy and hides an over-open update or delete policy.
- **A non-portal role may hold the admin-only grant PostgreSQL gives a role's creator; any grant that lets an outside role act as a portal role fails.** On Azure the server's admin login creates the roles and cannot avoid that grant; it can always grant itself more, which is a known limit.
- **Report figures are computed from enrolments at query time; order totals are bigint.** No stored metrics to fall out of step, and large quantities cannot overflow.

## Identity and sign-in

- **Microsoft Entra sign-in through App Service authentication, for work accounts from any organisation.** The platform guarantees the identity header; the allow-list and memberships decide access.
- **Identity IDs must be hyphenated UUIDs (the nil ID refused); the header is capped at 32768 characters and 300 claims, and conflicting duplicate claims are refused.** A malformed or oversized header is rejected before it is used.
- **A missing header gives 401 and any other identity failure 403, each with a generic page and the reason in the log only.** The visitor learns nothing about why.
- **The local identity shim works only with `ENV=local`, and the app refuses to start with it on Azure.** It cannot be switched on by mistake in production.
- **Microsoft Graph permission IDs are read from Graph, and the registration script re-checks them on every run.** IDs written from memory were wrong once.
- **The account photo uses delegated `User.Read`, not `ProfilePhoto.Read.All`.** It reads only the signed-in person's own photo; the route takes no parameter.
- **The account photo uses an opaque address tag derived from the session credential.** Some browsers reuse decoded images across cookie changes, so each sign-in needs its own address. The bare address and failed requests use no-store.
- **People portraits may stay in the browser for five minutes** (private, Vary: Cookie); misses and refusals stay no-store, so a refusal looks the same as an unknown person.
- **A separate password route at `/owner/sign-in`, off unless configured.** Staff can get in without Microsoft sign-in. The verifiers and session key live in one Key Vault setting, credentials go only to this site in a form post, and without the setting no password session is accepted.
- **The password setting may hold the owner's account and up to four more, each its own tenant ID and object ID, with no usernames in the repository.** Each person shows as a separate account on Admin, and a session is signed for one account only, so removing an account ends its sessions while the others stay signed in.
- **The password form limits attempts to five per address in 15 minutes.** Requests that reach a verifier run one hash, even when the username is unknown. Two verifications can run at once and up to eight requests can wait on the event loop.
- **Password sessions last up to three hours.** A change to the session signature version requires password users to sign in again.
- **Password setup waits for confirmation from the running app.** The health response can include a per-run revision only after the intended, valid password settings have loaded.
- **Public pages (`/`, the FAQ at `/faq` and `/how-it-works`, Privacy, signed out, static files and `/healthz`) are excluded from the sign-in redirect.** They must work before sign-in.
- **The sign-in registration is named TrendCraft and found again by its tag; a new one is created by one Graph call carrying its tag, redirect, permissions and privacy address.** An interrupted run cannot leave an untagged registration that a retry would duplicate.
- **Smoke tests send a browser user agent, and the sign-in scripts restart the app after changing settings.** App Service redirects only browsers, and applies new sign-in settings only after a restart.

## Access

- **One person may hold several memberships; the customer they work in is a column on their own user row, tied by a foreign key to their own membership, cleared when that membership goes.** The existing own-row policy covers it, the database refuses a customer the person does not hold, and `portal_app` gains one column of write permission.
- **With no stored choice, the earliest granted membership is used.** Every person lands where they did before the switcher existed.
- **Switching is a form post checked like the staff forms; a refused switch gets the not-found page and an audit row.** The browser can ask, never decide.
- **A staff change to a person's access locks that person's user row first and writes its audit rows in the same transaction.** A removal waits for a page already being built, and a change and its record commit together.
- **Migrations from `0003` on run with a five-second lock timeout; those that touch the access tables (`0003`, `0004`) lock them first in a live request's order.** An upgrade waits for running requests instead of deadlocking, and fails cleanly if a lock is held too long.
- **The contractor mark is a label on the user row that grants nothing and appears in no policy.** Staff can see who is external without a second access model.
- **The staff flag is set only by an operator command.** Nobody can make themselves staff through the website.
- **Staff routes check staff first (404 to everyone else), then the cross-site rule (403); a staff post needs `Sec-Fetch-Site: same-origin` or a matching Origin.** A non-staff caller learns nothing, and another website cannot submit staff forms.
- **Another customer's record and a missing one give the same not-found page, byte for byte for the same person; a signed-in person keeps their own rail, built only from who is asking, and the organisation switcher is left out.** Probing reveals nothing; the staff audit page classifies each attempt instead.
- **Refusal and "not yet assigned" pages are shown in place at the address asked for.** There is nothing to redirect around.

## Data and sync

- **Fictional customers in law and accountancy (Larkspur & Vane LLP, Ferncastle Accountants, and Brindlemoor Tax Advisers, which is dormant) buying finance courses, with phone numbers in the 020 7946 0xxx drama range.** Nothing can be mistaken for a real firm or number.
- **Every generated ID and reference is fixed, and wording changes leave them alone.** Deployed databases and saved links hold them.
- **The sync runs once at start and then every 30 minutes, never under tests, behind an advisory lock; reset waits its turn and a second sync reports "already running".** The timer and the staff button cannot overlap, even with several app processes.
- **People names and portraits are copied from the directory by an operator refresh, never fetched while a page is served.** No directory permission for the app and no directory call on the request path.
- **Everything stored is deleted by 31 December 2026, the date Privacy shows.** The demo has a fixed end.

## Infrastructure and releases

- **One production environment in UK West, five resources.** UK West allowed the App Service plan this subscription needed, at the same list prices as UK South.
- **Connection strings are generated once and kept in Key Vault; the app's identity may read only its own secrets.** Every script is safe to re-run, and the app cannot read the owner or admin strings.
- **Azure database roles are created by `infra/azure_bootstrap.py`, which revokes its temporary grant on every run.** The Azure admin is not a superuser, so the local bootstrap does not work there.
- **A release names the full commit that passed `./check.sh` (`--checked-commit`), pins it once and builds everything from an export of it.** A `main` that moves during the release cannot change what ships.
- **`/healthz` reports the commit from a file inside the uploaded zip; the upload empties the web root and the release stops unless server-side builds are off.** Only the new code can pass the smoke test.
- **The temporary firewall rule's cleanup keeps trying until a listing shows the rule gone, and the release lock is held until then.** A failed delete cannot leave the database open unnoticed.
- **A schema change the running code cannot live with is released with the app stopped (`--stop-app`), which restarts the old code only when the migration record shows nothing changed.** Earlier migrations may already have committed.
- **Scripts mask IDs, connection strings, host names, addresses and resource names in real-run output, and pass secrets only through private files or the environment.** Nothing sensitive reaches a terminal log or a process list.
- **The TLS certificate for trendcraft.hu is uploaded and renewed by hand.** A managed certificate would mean rebinding the hostname.

## Interface

The design system itself is in [`DESIGN.md`](../DESIGN.md); these are the choices behind it.

- **Light by default, whatever the device's setting, with the Dark mode switch in My account; the server reads the choice from a cookie.** The first paint is always the chosen theme.
- **Colour tokens hold both themes with `light-dark()`, and the `theme-color` meta is the only colour a template names.** The browser cannot read a CSS variable there; the lint checks it against the tokens.
- **Only `transform` and `opacity` animate; the hover tint is a pseudo-element whose opacity changes.** Motion stays smooth and never shifts layout.
- **Text is never cut: identifiers are shown whole and a long organisation name wraps.** Cut-off text reads as careless and hides the part that differs.
- **Every choice is a square tick box.** One control shape for every choice.
- **Icons sit beside words, never replace them, from one set (Material Symbols Rounded).** An icon helps recognition; the word carries the meaning.
- **No decorative pictures; only account photos and directory portraits.** Pictures took room from the records.
- **Reports draws bars only.** The data has no time series, so a line chart would be decoration.
- **Staff forms work without JavaScript; with it they post in the background, update the page in place and never resubmit after an uncertain outcome.** A save that may have committed is shown as saved, not sent twice.
- **The audit list shows the newest 12 rows and asks for new ones every five seconds while the page is visible.** Staff see probes as they happen without the page growing.
- **Dates are written 15 Nov 2026 in registers and 15 November 2026 in sentences, times on the 24-hour clock.** One format on every page (app/dates.py).
- **A page only ever shows one customer: every signed-in page carries its customer, a reply drawn for another reloads the page, and a switch never crossfades.** Two customers' data never share the screen, even for a moment.
- **Help pages use made-up examples, checked against every customer's records.** A shared page must not show one customer's references.
- **The public help page is the FAQ at `/faq`; `/how-it-works` still answers.** Old links keep working.
- **When the last sync is more than two hours old, one plain "Records may be out of date" line runs across the top of the worksheet.** A stamp on every page head repeated itself; the warning appears only when it matters.
- **Use representative browser combinations for the page sweep.** Every page still gets layout, first-click and reduced-motion checks across all three engines. Run focused tests during a fix and `./check.sh` for a release.
- **Use title-only headers for the five main sections and keep actions and status with the records they describe.** People search distinguishes pointer and keyboard focus, and record returns restore the originating page, controls and filters.
