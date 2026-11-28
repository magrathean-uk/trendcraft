# Portal UI implementation guide

The root [DESIGN.md](../DESIGN.md) summarises the visual system and provides design tokens for Impeccable.

Every signed-in page fills one skeleton: a rail and a header band in one pale frame colour form an L around a white
worksheet (dark slate in the dark theme). The band holds the page head and four figures; the worksheet holds a main
column of eight grid columns and a side column of four. There are no boxes: the page is one ruled sheet, a lattice of
cells that share their lines, with text 24px inside its cell. The accent is the training provider's green. One system font, a 4px grid,
the motion ladder below, and a Light / Dark choice that defaults to light.

Everything raw lives in one file, `app/static/tokens.css`. Everything else refers to its names, and
`checks/design_lint.py` fails the build if it does not.

## Files

| File | What it holds |
|---|---|
| `app/static/tokens.css` | Every colour, size, radius, speed, curve and opacity. Nothing else may contain a raw value. |
| `app/static/app.css` | Layout and components: the ruled sheet, band, head, figures, sections, registers, facts, actions, account menu, and the columns of every page's registers (Products, the course page, the staff page's access and audit registers, How it works). Names only. |
| `app/static/learning.css` | What Reports, the programme page, People and the person page add to the shared pieces: their register columns, the roster's frosted labels, the live search field. |
| `app/static/motion.css` | Every animation and transition, including page-to-page transitions. Names only. |
| `app/static/transitions.js` | Runs before first paint, coordinates page arrival and restores focus to the selected record on return. |
| `app/static/app.js` | Digit roll, account menu, Light / Dark, "Updated" age, chart draw-in, the "How it works" steps, and the live staff page. |
| `app/templates/_icons.html` | The icon set as an inline SVG sprite. |
| `app/templates/_parts.html` | The skeleton's shared macros (`page_head`, `figures`, `sheet_section`, `sheet_action`, `sheet_empty`, `audit_row`, `status`, `meter`, `theme_control`) and small shared pieces: an identifier shown whole, a pound amount, the back link, the sync note. `page_head(alone=true)` is the service band; `figures` takes an optional `href` and `swap` per figure; `sheet_section` takes a `section_id` (a focusable link target), extra `attrs`, a `mark` (a status beside the heading that is not part of its name) and a `count_swap` for the live staff page. |
| `app/templates/_record_rows.html` | The order register (`order_register`, `order_row`) shared by Overview and Orders. |
| `app/templates/base.html` | The skeleton every page extends: rail, band, worksheet, tab bar, account menu. Pages fill the `band` and `content` blocks. |
| `app/templates/*.html` | Page templates lay out the values passed by `app/main.py`. |

The templates cover Overview, Orders, Products, People, Reports and their detail pages, plus Point of contact, My
account, Admin, the system pages and the public Privacy and "How it works" pages. Values
arrive already formatted (dates as dd/MM/yy, pounds, labels in sentence case), so the templates only lay them out.

## Text is never cut

No text is shortened, clipped or ended with an ellipsis, anywhere, at any width. Words wrap; long values get a layout
that fits them. Identifiers (tenant ID, object ID, record ID) are shown whole in the identifier style: the system
monospace font at 13/18, with a break allowed after each hyphen, so in a narrow place an ID takes a second line
instead of being cut. Email addresses may break before the `@`. The one exception is outside the page's control: a
native `<select>` draws its own closed label, so the customer picker on the staff page is given room for names of
about 30 characters.

Three things keep it that way: the lint refuses `text-overflow: ellipsis`, line clamps and a typed ellipsis; the
browser suite measures every element holding text on every page; and `app/main.py` passes identifiers whole.

## Layout: the skeleton

Every signed-in page is the same four zones, filled differently:

- **Rail.** `--frame` background, 176px from 768px and 240px from 1024px. Brand, the five sections (and Admin for
  staff), then at the foot Light / Dark directly above the account button, which shows the person's full name. The
  current item is shown by colour and weight only; the others take the hover tint. Rows are 36px for a fine pointer
  and 44px for touch. Below 768px the rail gives way to the frosted tab bar and a compact account button.
- **Band.** The same `--frame`, so rail and band read as one L. It holds the page head (`page_head`) and the figures
  strip (`figures`). The head is always three lines: the parent line in small capitals and the accent colour (the
  customer's name on the five root pages, the link back on a record page), the 28/34 semibold `h1`, and one line of
  meta. Nothing sits on its right: there is no data stamp in any head (the owner withdrew it, 28/11/26). When the
  last sync is more than two hours old, one plain line, "Sync overdue. Records last synced 14:05, 3 hours ago.", runs
  across the top of the worksheet instead. No greeting and no status badge beside the title. Because the head always has three
  lines and every page has exactly four figures, the band is one height everywhere and both worksheet columns start
  at the same y on every page.
- **Figures.** Four equal cells in one row that share their dividers, under one rule from line to line, ending on the
  band's edge (two by two with a cross below 768px): a 13px label, a 22px semibold value with its unit split off
  smaller, then one caption line or a 6px meter. Values come from the views; none is invented.
  Overview: In progress, Completed (n of n), Average attendance, Days left. Orders: Orders, Open, Total value, Paid.
  An order: Order total, Ordered, Order items, Booked units. Reports: Programmes, Enrolments, Completion, Learners.
  People: People, Contacts, Learners, Roles. A programme: Enrolled, Completed (n of n), Average attendance, then Days
  left while it runs or Average score once it has finished. A learner: Enrolments, Completed (n of n), Average
  attendance, Average score; an organisation contact has no enrolments, so the same four read 0 and "-" with "Not
  recorded" rather than invent a number. Products: Products, Booked (n of n), Booked units, Formats. A course: List
  price, Booked units (orders not cancelled), Orders, Programmes. Admin: Customers, With access, Waiting, Changed by
  the last sync (the last three are replaced in place as the staff page brings itself up to date). A figure can be a link to the page behind it:
  the whole figure is the target, takes the hover tint (12px short of the lines) and shows a focus ring, and a 12px chevron sits beside its
  label. Overview's Average attendance opens `/reports#attendance`.
- **Tick boxes.** Every `input type="radio"` and `input type="checkbox"` has one style (`app.css`, "Choice controls"):
  the native input drawn as a 16px square (`--tick-box`) with a 1.5px line (`--tick-line-w`, `--tick-line`) and
  square corners; when chosen its line and a 10px drawn tick (`--tick-mark`) take `--accent`. Radios keep their group
  and arrow keys; the course exercise's result still follows `:has(input:checked)`. The label is the 44px target and
  focus shows the usual ring. No motion. In forced-colors mode it uses the system's Canvas, ButtonText and Highlight.
- **Worksheet.** White (dark: `--bg`). One centred sheet shared with the band (`--sheet-max`, 1152px): the 1128px grid
  (12 columns of 72px with 24px gutters) plus 12px each side to the outer lines, with a 36px page gutter from the
  grid. From 1024px the main cell is two thirds and the side cell one third, divided in the middle of the old 24px
  gutter, so the grid's columns do not move; below 1024px they stack in one column and the side column is opened by
  a rule. Below 768px there are no outer lines (the screen edges are the lines) and text sits 16px in.

**The lattice.** Two vertical lines (`--lattice`, the same value as the band's edge, so they join it) carry the
sheet's edges from the top of the page through the band to the foot of the worksheet, however short the content. A
third divides main from side and also runs to the foot. They are drawn 1px outside the sheet (a box shadow) and each
divider belongs to the cell on its left, so no cell loses room and nothing painted inside a cell covers a line.
Horizontal rules run from line to line: a section's opening rule, the hairline under its heading line, the hairlines
between rows of a register, facts or list, and the hairline above a foot. Every line of text sits 24px (`--pad`)
inside its cell, which is 12px (`--inset`) inside the grid, the page head and figures included. A row's hover tint
keeps its 10px corners and stops 12px (`--cell-edge`) short of the lines: the row is padded by that much and its tint
covers the padded content, so it is wider than the words and never touches the lattice, in every engine.

**Sections** (`sheet_section`): a rule from line to line, a 48px heading line (title and count on the left, one action
or meta on the right), a hairline, then content: a body, a list, a register, and optionally a foot. Sections stack
with no gap between them; the 32px of white space sits inside the section, under its content. The first section of
each column is opened by the band's edge, so main and side heading lines start directly under it at one y.

**Nothing recorded** (`sheet_empty`): when a section has nothing to show (no orders, enrolments or learners, a search
with no result, no completions in twelve months) its content cell shows `--hatch`, thin diagonal lines in the grid
colour, with its one plain line on a solid patch of the worksheet so it reads at full contrast. The hatch is used
nowhere else.

**Notes.** A foot's one-line note is one sentence: its subject in ink, the rest in grey. "Latest recorded
completion. Isla Cole, 16/10/26"; "Portal last synced. 14:05, 3 minutes ago".

**The register** (`order_register`, the Order items list and the training pages' lists): one column per kind of
value, so each value is in the same place on every row. Orders and Overview's recent orders share fixed widths:
Course, Reference 120px, Booked 96px, Status 108px, Total 88px, chevron 40px. Rows are top-aligned; the whole row is
the link and takes the hover tint with 10px corners, 12px short of the lines. Column labels and group rows are small
capitals. Orders is one register with "Open n" and "Closed n" group rows on `--frame`. Below 1024px a row stacks into course, then reference and date on the left with total and status on
the right. The training pages use the same widths where a value repeats:

- Programme roster: Learner, Role 200px, Completed 96px, Attendance 136px (a 6px meter and the figure), Score 72px,
  chevron. Group rows are the status ("In progress 7", "Completed 7", "Withdrawn 1") or, in the By role view, the
  role with its counts. The column labels stick to the top of the window and are frosted; below 1024px a row stacks
  and on phones each group row sticks instead, carrying "Programme · Group".
- A learner's enrolments: Programme (dates as its second line), Status 108px, Attendance 136px, Score 72px,
  Completed 96px, chevron. The enrolment the visitor came from is marked for assistive technology only.
- People: Name, Role (the two share the free width 4:5), Programmes 120px (how many programmes a learner is or was
  on), Latest 108px (their most recent enrolment's status as a plain word with no mark, or the date they completed it), chevron;
  contacts show a quiet dash in the last two. Both come from the programmes' rosters, read once for the page. Group
  rows only in the All view: "Organisation contacts n", then "Learners n", or, with more than twenty learners, one
  group row per role in alphabetical order ("Shift Supervisor 4"); a group whose rows a search removes is left out.
  Below 1280px a row stacks: name with Latest on the right, then the role; Programmes stays on the person page. The
  search field sits directly under the heading line and filters as you type.
- Reports' In progress by role: Role, In progress 136px, chevron; a role opens its learners in place (learner and
  attendance in the same two columns).

**Status** is a word with a 6px mark in the same colour, never colour alone: confirmed, delivered and running in
`--info`, paid and completed in the green, invoiced in the warning colour.

**Charts.** Twelve months are always one row; a narrow chart labels months by initial instead of wrapping, in small
capitals. Each value sits above its bar as its own line, so a bar narrower than its value never squeezes it. Behind
the bars is graph paper: one faint dot (`--paper-dot`, in `--paper`, quieter than the baseline) where each month
meets each quarter of the scale; the baseline stays. A value over its bar clears the paper around it (a 4px patch of
the worksheet), so a dot never sits on or touches a label, and a month with nothing recorded keeps its paper at 40%
so it reads as quiet rather than as a column of marks.

**Course colours.** Each course in a customer's catalogue has one colour, in catalogue order (name, then reference,
as Products lists them): `--course-1` to `--course-6`, blue, orange, ochre, violet, rose and plum, with a light and a
dark value each; a seventh and later course shares `--course-other` (slate) and the label "Other courses". The same
course is the same colour on Overview, Orders, Products and Reports. Courses are never green, teal or grey, so a
course is not read as completed, in progress or withdrawn, and a course is marked by an 8px square, never the status
dot. Every course colour reaches 3:1 on the worksheet in both themes and every pair stays apart under protan and
deutan simulation (OKLab delta E 8.4 or more) and for full colour vision (15 or more). Where colour names a course
there is always a legend (the square and the course's name, in catalogue order) or the name directly over the mark,
and the figures stay printed. Course colours are used in: Completions across programmes (Overview, Reports) and
Orders placed by month (Orders), where each month's bar is stacked by course from the baseline up in catalogue order
with a 2px worksheet gap between parts and the month's total above the bar; Paid spend by course (Orders) and Booked
units by course (Products), where each row's meter is in its course colour. An order counts once, under the course
of its largest line. Charts of one measure (Attendance by completion month, a roster's attendance) keep their own
series colour.

**The training pages.** Reports is one section per programme (the running one first) with its learner segments,
dates meter, average attendance and score and latest recorded completion; then In progress by role, then Finished
programmes as one register, newest first (Programme with its dates as the 13px second line, Completed n of n,
Attendance with its meter, Score, chevron; the whole row opens the programme and Back returns to it). The side column
has the two twelve-month charts. "Compare results" (or "View results" for one) in the head's meta line opens the
register and is left out when nothing has finished. The report check ("Check for
updates") sits once, in the running programme's foot. "Compare results" is the head's meta-line link. A programme's
band holds its course, dates and reference; its side column has Average attendance by role and Programme details. A
person's side column has the completion record of the programme they were opened from (with Previous / Next while
reviewing learners in progress), their details and the point of contact. People's side column is Learners by role,
each row a link to that role's filter. There are no pictures or video on these pages.

**Two band forms, and only two.** Data pages (Overview, Orders, an order, Products, a course, People, a person,
Reports, a programme, Admin) have the head and four figures. Service pages (Point of contact, My account, How it
works, Privacy and the signed-out, refused, not-assigned, not-found, error, cross-site and sign-in-problem pages)
have the head alone: same three lines, same head height, and the band's edge 20px under it, where a data page's
figures begin. `page_head(..., alone=true)` draws it; no page invents figures to fill a band.

**Products and the course page.** Products is one register, "Course catalogue": Course (with the format as its 13px
second line), Reference, List price, Booked units, chevron; the whole row opens the course with the row-title
transition and returns to the row. The side column has Booked units by course (meters) and Formats (courses per
format). The course page's band has the back link, the course as `h1`, format and reference as meta, and
four figures. Its main column is Your booking (only when opened from an order line: quantity, unit price, amount,
and View programme when one programme uses the course), Example exercise (the scenario or evidence, the task, then
the decision as one-answer tick boxes, the worked response or Check your approach), Programmes and Orders as registers. The side column is
Course details and Point of contact. No pictures, no breadcrumbs. The exercise's question line is a row of the sheet,
padded like the choices under it.

**Point of contact section.** Overview, Orders and a course end their side column with the same section, "Point of
contact": the name (opening the Point of contact page) with the role under it, then email and phone as the foot. The
course page draws it with the `point_of_contact` macro in `_parts.html`.

**Point of contact and My account.** Point of contact: the parent line links back (Overview, People or the learner),
the contact's name is the `h1` and the role the meta. Main: Your question (only from a learner's completion record),
How to reach them (Email and Call as action rows, then the prepared enquiry), What to share (one register: about,
where to find it, an example reference). Side: Contact details, and the programme record when there is a question.
My account: the customer as parent line, the person's name as `h1`, the access as meta. Main: Account details (with
the account photo, and Support details as a disclosure with Copy), Appearance (phones only), Session with Sign out.
Side: How it works and Privacy, each carrying where the person came from.

**Admin.** The staff page has the data band; its sync time is in the side column's Data sync section. Main: Waiting for access and With access as
registers (the account's two identifiers whole, when it was seen, the one action), then the Audit log as one
register: When, Action (event, outcome, classification), Details (page or starter, record, tenant, object, customer,
each labelled, identifiers whole). Side: Data sync (state, upstream, portal, synced, the two actions), Records in the
portal, Changed by the last sync. Every fact, form, live region and permission check is as before.

**How it works, Privacy and the system pages.** No rail, the same sheet: the outer lines, centred, from top to foot;
the parent line is the product name, or the link back to where the visitor came from (My account or a section).
Prose sits in the main column at a measure of about 72 characters (`--measure`), each part its own section; the side
column has On this page and, on Privacy, the key facts. How it works keeps its five steps (a track of marks joined by
a line, one step at a time with Back and Next on the heading line) and lists the access messages as one register.
Privacy's example audit entry uses the staff page's audit register. The signed-out and refusal pages have one section:
a short paragraph and the action that helps (Sign in, Sign out, Check again, Go to overview, Go to admin) as an
action row with a chevron, never a filled button.

A line of facts ("5 orders · £13,994 in total") draws its dots in the stylesheet, in each fact's own left padding;
the line is pulled left by that padding and clipped there, so a fact that wraps to a new line never starts with a dot
and a line never ends with one.

Facts (`.sheet-facts`), including My account and Point of contact, put each value beside its label.

## Tokens

**Colour.** Each colour token holds its light and dark value together with `light-dark()`, so a page switches theme by
changing `color-scheme` alone. The accent is the training provider's green, `#038008` in light and `#5BD88A` in
dark, and success (completed, paid) is the same green. `--info` (`#1F6F86` / `#7CC7DC`) marks confirmed, delivered and
running. Series: completed green, in progress `#2B7F97` / `#7CC7DC`, attendance `#0086CC` / `#5DB9F0`, orders and
spend `#C77700` / `#FFA603`, learners by role on People `#5B6B8C` / `#A4B3D1`; withdrawn and average score keep
their values. `--frame` (`#F2F8FA` / `#0E151A`) is the
rail and band; `--rule` (the strong border value) opens a section. Secondary text uses slate values in both appearances. Status colours (success, warning, danger) are the app's darker text values. Tints are a hue
at 10% over whatever is beneath. Hover uses a 6% neutral tint. Sidebar icons use the secondary text colour. The
selected label and icon use the accent and the label has weight 600.

**Background.** The worksheet is flat `#FFFFFF` in light and `#151922` in dark; the frame is `#F2F8FA` / `#0E151A`,
which is also the browser chrome colour (`theme-color`).

**Shape.** No boxes, borders or rounded shapes around text, and no pill shapes. Surfaces have a 0 radius. The only
rounded shape is the hover tint (10px), as wide as its row or column. Meters and bars are square-ended; the status
mark is a 6px dot. Frost only where content really passes under something: the phone tab bar, the account menu on
wide screens and the sticky roster labels. No pictures anywhere except people's account photos.

**Space.** 4, 8, 12, 16 and 20px inside components. Wide screens add 24, 32 and 40px on the same 4px grid for page
gutters and the white space under a section (32px), which the phone scale has no step for. 12 between tiles, 44px minimum
hit target except the 36px rail rows (nav, Light / Dark, account) on devices with a fine pointer and no touch input. The
skeleton adds a 36px page gutter, 24px grid gutters, the 12px tint inset, a 48px section heading line and a 96px
minimum figure height, and `--pad` (24px, 16px on phones) for text inside a cell.

**Type.** One system font (`system-ui, -apple-system, "Segoe UI", sans-serif`), weights 400 for sidebar labels and 500, 600 and 700 elsewhere, sizes
in rem so browser zoom works. The compact scale:

| Role | Size / line height | Weight |
|---|---|---|
| Page title | 28 / 34 | 600, -.02em |
| Section | 20 / 25 | 700 |
| Section heading, card and row title | 15 / 20 | 600 |
| Body | 15 / 20 | 500 |
| Label | 13 / 18 | 500 |
| Caption (smallest anywhere) | 12 / 16 | 500 |
| Identifier | 13 / 18 | 500, system monospace |
| Metric value | 22 / 28 | 600, -.02em, tabular digits |
| Small capitals | 12 / 16 (18 on the parent line) | 500, monospace, upper case, .04em |
| Hero metric | 28 / 34 | 700, tabular digits |

Numbers are split from their unit: the value in the metric style, the unit smaller and in the secondary colour; a
pound sign is the size of its figure and in the secondary colour. Dates are dd/MM/yy and times HH:mm, on every page
including the staff audit log. A section heading is in the primary colour and lines up with the card under it; its
count follows in the secondary colour, "Open 4", and is left out when it would be zero.

One system font for all words and numbers. The system monospace stack (`--font-kicker`, no web font) is used for the
small capitals only: 12px, medium, upper case, `--track-kicker` (.04em), for exactly the head's parent line, register
column labels, register group rows and the month letters under charts. Page titles and figure values are semibold
with `--track-title` (-.02em); section titles take `--track-section` (-.01em).

Form fields (the staff page's customer picker) use the 15px body size, except on touch screens (`pointer: coarse`),
where they are 16px: below 16px iPhone Safari zooms the whole page when the field takes focus.

**Icons.** One open-licensed line set, [Lucide](https://lucide.dev) v0.460.0 (ISC licence, notice in
`app/static/icons-licence.txt`), inlined as an SVG sprite and drawn with stroke 1.75 on a 24 grid. One size per
context: 24 in the tab bar and on system pages, 20 in the sidebar and menu, 16 beside text, 12 for chevrons (the back
link's included). An icon appears only where it tells something apart: navigation, an audit event's kind, the sync
state, a button's action. A chevron marks rows that open a record.

**Buttons.** Use a 44px minimum target and an unboxed resting style for customer actions. Rounded hover and focus
feedback leave space around the label. Remove sits quietly until the first press, then turns red and reads Confirm.

## The motion ladder

| Name | Speed | Curve | Used for |
|---|---|---|---|
| Acknowledge | 200ms | ease-out `cubic-bezier(0, 0, .58, 1)` | press, hover tint, sidebar and tab bar selection, account menu leaving |
| Swap | 300ms | ease-out | page crossfades, arrival of tiles and rows, account menu arriving, greeting |
| Value | 350ms | snappy `cubic-bezier(.22, 1, .36, 1)` | digit roll and settling content |
| Showcase | 600ms | snappy | only a chart drawing in the first time it is seen, and the "How it works" steps |
| Reduced motion | 120ms | ease-out | replaces every change when the visitor asks for less motion |
| Activity | 1600ms | ease-out | the activity bar's sweep while a staff action runs, as in the app; it holds still under reduced motion |

Where things move:

- **Page to page.** Tabs, detail links and Back all crossfade the visible viewport where the browser supports it.
  The content stays at its captured scroll position during the fade. The navigation stays in place.
  Other browsers follow the link without page animation.
- **Return to a record.** Browser Back to a roster or receipt restores focus to the opened row while preserving
  scroll position.
- **Arrival.** Tiles, rows and blocks rise 8px and fade in, 30ms apart, for the first eight; the rest arrive with the
  eighth. The stagger index is written by the server as `style="--i: n"`. These effects run on direct visits
  with JavaScript available.
- **Metrics.** Digits roll to their value once, when first seen. The server always renders the final number; the roll
  is built over it and removed afterwards, and nothing changes size.
- **Account menu.** Rises 18px and scales from 98.5% while fading in. Beside the sidebar it opens directly above the
  account button and is exactly as wide as the sidebar's contents, so it never overhangs the page.
- **Support details.** The native disclosure rotates its arrow and folds open and closed where the browser can
  animate its content size. Other browsers show a short content reveal. It opens from the keyboard with or without
  JavaScript.
- **Greeting.** The first name fades in with the page.
- **Reports charts.** Drawn on the server as SVG, so they are complete without JavaScript. The first time a chart
  scrolls into view its meters grow from the left at the
  600ms showcase speed. Exact values accompany the charts. The course-stacked month charts grow from their baseline
  the same way when first seen.
  Reports has no line chart: its data has no time series, and a chart of invented points would be decoration.
- **How it works.** Five steps. Next lights the next mark and draws the line into it at 600ms while the steps
  crossfade (the outgoing card fades out rather than vanishing); Back and the arrow keys reverse it. Without JavaScript every step is listed in full.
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

Pointer hover uses a 6% neutral tint and 10px corners over 200ms. Focus keeps its visible outline, and record arrows
move within their reserved track. Press reduces the opacity to 80%.

## Appearance and account

Light is the default when nothing is stored, whatever the device's setting. Light / Dark sits directly above the
account button in the rail (on phones, on My account): two buttons with `aria-pressed`. The choice is stored in the
`theme` cookie, which the server reads, so the next page paints in the chosen theme with no flash; the switch itself
crossfades at the 300ms swap speed. The `color-scheme` and `theme-color` metas match the chosen theme.

The account menu opens My account and offers Sign out. Staff also have an Admin link. There is no page footer on
signed-in pages: My account links to the public Privacy and "How it works" pages (the sign-in pages link to them too)
and shows the signed-in person's identifiers under Support details.

## Rules

1. One skeleton: rail, band (head and four figures), worksheet (main 8, side 4), drawn as one ruled sheet. No boxes.
2. Compact type, nothing below 12px; one font.
3. Spacing only from the 4px scale; same controls are the same size; edges line up.
4. Labels are one to three words in sentence case (only the product name, people's names and job titles, and
   product names keep their capitals); descriptions are one sentence. No exclamation marks, no "Welcome back", no
   "Oops", no "Please".
5. No fake loading: pages are rendered on the server, so there are no skeletons where nothing is being waited for.
6. Every control responds on the first click and has at least a 44px target, except the 36px rail rows on devices with a fine pointer and no touch input.
7. Both themes reach 4.5:1 text contrast.
8. Empty and error states are designed: one sentence saying why, one action if there is one. An empty list is a
   sentence on the page, never a card at the weight of data.
9. Every page uses the shared shell. Signed-in navigation follows the user's access.
10. Text is never cut (see "Text is never cut").
11. One filled button on a page; buttons are as wide as their label.

## How the lint enforces it

`python checks/design_lint.py` scans `app/static/*.css` (except `tokens.css`), `app/static/*.js`, every template, and
the strings in `app/main.py`.
It fails, naming the file and line, on:

- a colour literal (hex, `rgb()`, `hsl()`, `color-mix()`, `light-dark()` and friends, or a named colour);
- a corner radius, font size, font family, duration, delay, timing function or opacity that is not a token
  (`0` and `1` are allowed for opacity);
- `infinite`;
- `outline: none` unless it only hides the ring for mouse focus and a `:focus-visible` outline exists;
- a `:hover` rule outside `@media (hover: hover) and (pointer: fine)`;
- `100vh` (use `dvh`);
- emoji anywhere, and an exclamation mark in visible template text (including `title`, `alt` and `aria-label`);
- a `theme-color` meta whose colour is not `--chrome-light` or `--chrome-dark` from `tokens.css`
  (the browser cannot read a CSS variable there, so this is the one place a template names a colour);
- an SVG corner radius (`rx`, `ry`) other than the radius tokens (icon drawings excepted);
- `text-overflow: ellipsis`, a line clamp, or an ellipsis typed into a template, a script or a value formatted in
  `app/main.py`;
- anything in `tokens.css` that is not a token definition.

`tests/test_design_browser.py` adds what a text scan cannot see. It starts the real app (with `ENV=local`, the local
identity shim and the throwaway test database), opens every page as a customer, as staff and as nobody on Chromium,
WebKit and Firefox at 390, 820 and 1440px in light and dark, and checks: no sideways scroll, no clipped or shortened
text, no console or network error, no layout shift after load, text contrast, clickable targets and response to the first
real click, only transform and opacity animate, reduced motion means nothing moves, the first paint follows the
stored theme (light when none is stored), the ruled sheet holds on the root pages and on every record page (one band
height, the outer lines and the column divider at one x on every page and reaching its foot, the figures ending on
the band's edge, heading lines level under the band, every text edge 24px inside its line, the hover tint 12px short
of the lines, every twelve-month chart in one row), the small capitals reach 4.5:1 in both themes,
page transitions run in both directions, the charts and the "How it works" steps animate as described, and the staff
page updates in place. The page sweep runs one browser per thread, so the whole suite takes a few minutes.

The clipped-text check (`CLIPPED_TEXT` in that file) fails a page if the document scrolls sideways, or if any visible
element holding text is wider than its box (`scrollWidth > clientWidth + 1`), is taller than a box that clips
downwards, has `text-overflow: ellipsis` or a line clamp, or has an ellipsis in its text. It also runs with the
account menu open and on the staff page after a sync, at 1440px and at 390px.

## Seeing it

Run the portal locally as the README describes. Use `/local/switch/client` and `/local/switch/staff` to switch users
and Light / Dark in the rail (or on My account on a phone) to change theme. `./check.sh` saves screenshots to
`artifacts/screenshots` (set `DESIGN_SCREENSHOTS` to put them elsewhere).
