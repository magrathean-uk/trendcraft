# How the design is built

[`DESIGN.md`](../DESIGN.md) is the design system. This page says where each part of it lives in the code, what each page holds, and how the checks keep it true.

## Files

| File | What it holds |
|---|---|
| `app/static/css/tokens.css` | Every colour, size, radius, speed, curve and opacity. Nothing else may contain a raw value. |
| `app/static/css/base.css`, `interaction.css`, `shell.css`, `organisation-switcher.css`, `page.css` | The base and element defaults, the press and hover wash, the ruled sheet with its rail and band, the organisation switcher, and the page head, figures, worksheet and sections. |
| `app/static/css/tick-boxes-and-notes.css`, `sheet-content.css`, `status.css`, `registers.css`, `rows-and-sections.css`, `buttons.css`, `account-menu.css` | Components: tick boxes and notes, what goes inside a section, status and meter marks, the registers of every page, rows and empty states, buttons, the account menu. |
| `app/static/css/live-rows.css`, `charts.css`, `orders.css`, `icons-and-facts.css`, `faq.css`, `pointer-feedback.css` | The digit roll and live rows, the monthly and course charts, the order pages, icons and facts, the FAQ questions, and the pointer feedback on the remaining controls. |
| `app/static/css/reports.css`, `programmes.css`, `people.css` | What Reports, the programme page, People and the person page add: their register columns, the roster's frosted labels, the live search field. |
| `app/static/css/sign-in.css` | The public sign-in page only. |
| `app/static/css/motion.css` | Every animation and transition, including page-to-page crossfades. |
| `app/web/stylesheets.py` | The one ordered list of those files (`BUNDLES`) and the two bundles built from it when the app starts. |
| `app/static/transitions.js` | Runs before first paint, coordinates page arrival and restores focus to the selected record on return. |
| `app/static/app.js` | Digit roll, account menu, the theme switch, sync ages, chart draw-in, the organisation switcher's keys and the live staff page. |
| `app/templates/partials/_parts.html` | The skeleton's shared macros: `page_head` (`alone=true` is the service band), `figures`, `sheet_section`, `sheet_action`, `sheet_empty`, `audit_row`, `status`, `meter`, `point_of_contact`, `theme_control`, and small pieces such as an identifier shown whole, a pound amount and the sync note. |
| `app/templates/partials/_record_rows.html` | The order register shared by Overview and Orders. |
| `app/templates/partials/_activity.html` | The twelve-month chart shared by Overview, Orders and Reports. |
| `app/templates/partials/_icons.html` | The icon set as an inline SVG sprite (licence in `app/static/icons-licence.txt`). |
| `app/templates/partials/_head.html` | The head tags both page skeletons share: title, description, `theme-color` and icons. |
| `app/templates/base.html` | The skeleton every signed-in page extends: rail, band, worksheet, tab bar, account menu. |
| `app/templates/system/sign_in.html` | The public sign-in page, which does not extend `base.html`. |

The stylesheets are served as two bundles, each one request with a fingerprinted address: `portal.css` joins the files in the order above (tokens first, motion last), which is the cascade, and `sign-in.css` joins only `tokens.css` and `sign-in.css`. A new stylesheet is added to `BUNDLES` and nowhere else; the lint fails if a file under `app/static/css` is in no bundle.

Values arrive from the page modules in `app/web` already formatted (`app/web/formatting.py`, dates as 15 Nov 2026, pounds, labels in sentence case), so the templates only lay them out.

## What each page holds

<img src="img/screens/orders.png" width="100%" alt="Orders: the list of orders with course, reference, date, status and total, beside a chart of orders placed by month and course.">

<img src="img/screens/people.png" width="100%" alt="People: search, organisation contacts and learners grouped by role, beside a count of learners by role.">

<img src="img/screens/reports.png" width="100%" alt="Reports: the two running programmes with completions, days left, attendance and score, beside completions across programmes by month and average attendance by completion month.">

*Orders, People and Reports below the band, for the invented customer Larkspur & Vane LLP: the main column of 8 and the side column of 4, ruled from line to line.*

**Figures.** Overview: In progress, Completed (n of n), Average attendance, Days left. Orders: Orders, Open, Total value, Paid.
  An order: Order total, Ordered, Order items, Booked units. Reports: Programmes, Enrolments, Completion, Learners.
  People: People, Contacts, Learners, Roles across the organisation. A programme: Enrolled, Completed (n of n), Average attendance, then Days
  left while it runs or Average score once it has finished. A learner: Enrolments, Completed (n of n), Average
  attendance, Average score; an organisation contact has no enrolments, so the same four read 0 and "-" with "Not
  recorded" rather than invent a number. Courses: Courses, Booked units, Programmes, List prices. A course: List
  price, Booked units (orders not cancelled), Orders, Programmes. Admin: Customers, With access, Waiting, Changed by
  the last sync (the last three are replaced in place as the staff page brings itself up to date). Overview's Average attendance opens `/reports#attendance`.

**Registers.** Every list of orders shares fixed widths: Course, Reference 120px, Ordered 120px, Status 108px, Total 88px, chevron 40px. Orders is one register with "Open" and "Closed" group rows; the counts are in the figures. Below 1024px a row stacks into course, then reference and date on the left with total and status on the right. The training pages use the same widths where a value repeats:

- Programme roster: flexible Learner and Role columns beside fixed space for completion or status, attendance and score.
  Group rows show either the status or the role with its counts. When the register has room for columns, its frosted
  column labels stay in view. A narrow register stacks each learner's details and keeps the group heading in view.
- A learner's enrolments: Programme (dates as its second line), Status 108px, Attendance 136px, Score 72px,
  Completed 96px, chevron. The enrolment the visitor came from is marked for assistive technology only.
- People: Name, Role, Programmes (how many programmes a learner is or was
  on), Latest enrolment (its status and, when completed, its date), chevron;
  contacts show a quiet dash in the last two. Both come from the programmes' rosters, read once for the page. Group
  rows only in the All view: "Organisation contacts n", then "Learners n", or, with more than twenty learners, one
  group row per role in alphabetical order ("Paralegal 4"); a group whose rows a search removes is left out.
  On narrow rows, the name leads with Latest enrolment on the right, then the role; Programmes stays on the person page.
  The search field sits under the views and filters as you type. A search with no matches offers one result message and Clear.
- Reports' In progress by role: Role, In progress 136px, chevron; a role opens its learners in place (learner and
  attendance in the same two columns).

**The training pages.** Reports is one section per programme (the running one first) with its learner segments,
dates meter, average attendance and score and latest recorded completion; then In progress by role, then Finished
programmes as one register, newest first (Programme with its dates as the 14px second line, Completed n of n,
Attendance with its meter, Score, chevron; the whole row opens the programme and Back returns to it). The side column
has the two twelve-month charts. "Compare results" (or "View results" for one) in the worksheet jumps to the
finished register. The report check ("Check for updates") sits once, in the running programme's foot.
The role sections in Overview and Reports use the same heading, programme context and action placement.
Overview shows a summary; Reports shows the worklist. A programme's
band holds its course, dates and reference; its side column has Average attendance by role and Programme details. A
person's side column has the completion record of the programme they were opened from (with Previous / Next while
reviewing learners in progress), their details and the point of contact. People's side column is Learners by role,
each row a link to that role's filter. People displays directory profile photos beside names when available.

**Courses and the course page.** Courses has a Catalogue register with the course and its format, reference, and list
price. The whole row opens the course and the return link restores that row. The side column shows Booked units by
course. The course page's band has the back link, the course as `h1`, format and reference as meta, and
four figures. Its main column is Your booking (only when opened from an order line: quantity, unit price, amount,
and View programme when one programme uses the course) and Orders as a register. The side column is
Point of contact and Programmes.

**Point of contact and My account.** Point of contact returns to the page and link that opened it. Its heading is the contact's name, followed by their role. Get in touch shows Email and Call as action rows. A learner completion enquiry includes the selected record and a prepared email. What to share describes which reference helps the training contact. My account is headed “My account”, with the current organisation where applicable. Account details contains the user's name, access and Support details. Appearance holds Dark mode, Session holds Sign out, and Help and privacy links keep the visitor's origin.

**Admin.** The staff page has the data band; its sync time is in the side column's Data sync section. Main: Waiting for access and With access as
registers (when the account was seen, an expandable Details link for both identifiers, and the access controls), then the Audit log as one
register: When, Action (event, outcome, classification), Details (page or starter, record, tenant, object, customer,
each labelled, identifiers whole). Side: Data sync (state, upstream, portal, synced, the two actions), Records in the
portal, Changed by the last sync. Every fact, form, live region and permission check is as before.

**The FAQ, Privacy and the system pages.** Signed-in help uses the portal rail. Public help and signed-out pages use the centred sheet. The FAQ groups questions under Signing in and access, Finding records, and Privacy and security. Its help panel offers Email IT helpdesk when an address is configured and Open email draft otherwise. Privacy explains the account and audit data stored, where it appears and when it is deleted. The signed-out and refusal pages give a short explanation and the next action.

A line of facts ("5 orders · £13,994 in total") draws its dots in the stylesheet, in each fact's own left padding;
the line is pulled left by that padding and clipped there, so a fact that wraps to a new line never starts with a dot
and a line never ends with one.

Facts (`.sheet-facts`), including My account and Point of contact, put each value beside its label.

## Motion in detail

The speeds are the ladder in [`DESIGN.md`](../DESIGN.md#motion).

- **Page to page.** Tabs, detail links and Back all crossfade the visible viewport where the browser supports it.
  The content stays at its captured scroll position during the fade. The navigation stays in place.
  Other browsers follow the link without page animation.
- **Return to a record.** The title-band link returns to the page and row that opened the record, with the originating filter or roster view. Browser Back restores the opened row and scroll position.
- **Metrics.** Digits roll to their value once, when first seen. The server always renders the final number; the roll
  is built over it and removed afterwards, and nothing changes size.
- **Account menu.** Rises 18px and scales from 98.5% while fading in. Beside the sidebar it opens directly above the
  account button and is exactly as wide as the sidebar's contents, so it never overhangs the page.
- **Support details.** The native disclosure rotates its arrow and folds open and closed where the browser can
  animate its content size. Other browsers show a short content reveal. It opens from the keyboard with or without
  JavaScript.
- **Reports charts.** Drawn on the server as SVG, so they are complete without JavaScript. The first time a chart
  scrolls into view its meters grow from the left at the
  600ms showcase speed. Exact values accompany the charts. The course-stacked month charts grow from their baseline
  the same way when first seen.
  Reports has no line chart: its data has no time series, and a chart of invented points would be decoration.
- **Staff page.** Forms are sent in the background. The pressed button swaps its label for an activity bar; when the
  work is done the page updates in place: rows that stay travel to their new places (an assigned person's row leaves
  "Waiting for access" and arrives in "With access"; a person whose ticks change elsewhere flashes), new rows slide in at the top, changed rows flash a 10% tint, and the sync
  time is replaced with a short fade. The audit list keeps the newest 12 rows; it asks for new ones every five
  seconds while the page is visible, and they slide in at the top on their own. Under reduced motion a row that
  changes place fades in where it now is. Every sync age (here, and on the "Sync overdue" line) is replaced with the same short
  fade when it ticks over, never rewritten in place. The record counts roll like every other stat value. Without JavaScript the same forms post and the page reloads.

Motion uses `transform` and `opacity` apart from the short native Support details fold and browser-managed title
geometry. Under `prefers-reduced-motion: reduce`, page changes and acknowledgements use a 120ms opacity fade, and
the disclosure opens and closes immediately.

On devices with a fine pointer, links, rows, buttons and disclosures share the rail's 6% neutral hover tint.
Use 10px corners and the 200ms acknowledgement timing for its fade. Entry fields show a thin inset outline when
keyboard focus is visible. People search uses a neutral rule on pointer focus and retains the outline for keyboard
focus and when JavaScript is unavailable. Focus outlines use the secondary text colour. Record arrows move within
their reserved track. Press reduces the opacity to 80%.

## Text is never cut

Three things keep rule 6 true: the lint refuses `text-overflow: ellipsis`, line clamps and a typed ellipsis; the browser suite measures every element holding text on every page; and the page modules in `app/web` pass identifiers whole. Identifiers break after each hyphen and email addresses may break before the `@`. The one exception is outside the page's control: a native `<select>` draws its own closed label, so the staff page's customer picker is given room for names of about 30 characters.

## How the lint enforces it

`python checks/design_lint.py` scans every stylesheet under `app/static/css` (except `tokens.css`), `app/static/*.js`, every template, and
the strings in `app/main.py` and `app/web`.
It fails, naming the file and line, on:

- a colour literal (hex, `rgb()`, `hsl()`, `color-mix()`, `light-dark()` and friends, or a named colour);
- a corner radius, font size, font family, duration, delay, timing function or opacity that is not a token
  (`0` and `1` are allowed for opacity);
- `infinite`;
- `outline: none` unless it only hides the ring for mouse focus and a `:focus-visible` outline exists;
- a `:hover` rule outside `@media (hover: hover) and (pointer: fine)`;
- `100vh` (use `dvh`);
- emoji anywhere, and an exclamation mark in visible template text (including `title`, `alt` and `aria-label`);
- a `theme-color` meta whose colour is not one of the `--chrome-` tokens in `tokens.css`
  (the browser cannot read a CSS variable there, so this is the one place a template names a colour);
- a rounded SVG data mark (`rx` or `ry` other than 0; icon drawings excepted);
- an animation started from a script (all motion lives in `motion.css`);
- a stylesheet under `app/static/css` that is in no bundle, or a bundle that does not start with `tokens.css`;
- `text-overflow: ellipsis`, a line clamp, or an ellipsis typed into a template, a script or a value formatted in
  `app/web`;
- anything in `tokens.css` that is not a token definition.

## What the browser suite checks

`tests/browser/` starts the real app with the local identity shim and a throwaway test database. It opens every
page as the appropriate customer, staff user or signed-out visitor. The page sweep checks each page in a chosen set of
engine, width and theme combinations across Chromium, WebKit and Firefox at 390, 820 and 1440px, so that every engine
sees both themes and every width is checked in both; it also checks first clicks on a set of engines and widths, and
reduced motion on all three engines (`tests/browser/test_page_sweep.py`). Use `pytest -k` to run just the matching cases.

The browser suite checks for sideways scroll, clipped or shortened
text, no console or network error, no layout shift after load, text contrast, clickable targets and response to the first
real click, only transform and opacity animate, reduced motion means nothing moves, the first paint follows the
stored theme (light when none is stored), the ruled sheet holds on the root pages and on every record page (one band
height, the outer lines and the column divider at one x on every page and reaching its foot, the figures ending on
the band's edge, heading lines level under the band, every text edge 24px inside its line, the hover tint 12px short
of the lines, every twelve-month chart in one row), the small capitals reach 4.5:1 in both themes,
page transitions run in both directions, the charts draw in once, and the staff
page updates in place. The page sweep runs one browser per thread.

The clipped-text check (`CLIPPED_TEXT` in `tests/browser/probes.py`) fails a page if the document scrolls sideways, or if any visible
element holding text is wider than its box (`scrollWidth > clientWidth + 1`), is taller than a box that clips
downwards, has `text-overflow: ellipsis` or a line clamp, or has an ellipsis in its text. It also runs with the
account menu open and on the staff page after a sync, at 1440px and at 390px.

## Seeing it

Run the portal locally as the [README](../README.md#run-it-locally) describes. Use `/local/switch/client` and `/local/switch/staff` to switch users and the Dark mode switch in My account to change theme. `./check.sh` saves screenshots to `artifacts/screenshots` (set `DESIGN_SCREENSHOTS` to put them elsewhere).
