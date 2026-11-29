# TrendCraft design system

TrendCraft is a workspace where a training provider's clients find their orders, courses, people and programme results. It is built to read like a ledger: one ruled sheet per page, values in fixed columns, few colours, quiet motion. [`docs/design.md`](docs/design.md) covers how the templates build it and how the checks enforce it.

## Rules

1. One skeleton: rail, band (head and four figures), worksheet (main column of 8, side column of 4), drawn as one ruled sheet. No boxes, no pills, no badges.
2. Raw colours, sizes, durations and curves live only in [`app/static/css/tokens.css`](app/static/css/tokens.css); everything else uses their names.
3. Compact type, nothing below 12px, one font.
4. Spacing only from the 4px scale; the same controls are the same size; edges line up.
5. Labels are one to three words in sentence case (only the product name, people's names, job titles and course names keep their capitals); descriptions are one sentence. No exclamation marks, no "Welcome back", no "Oops", no "Please".
6. Text is never cut: no ellipsis, no clipping, no line clamp, at any width. Words wrap; long values get a layout that fits them.
7. No fake loading: pages are rendered on the server, so there are no skeleton placeholders.
8. Every control responds to the first click and has at least a 44px target, except the 36px rail rows on devices with a fine pointer and no touch input.
9. Text reaches 4.5:1 contrast in both themes.
10. Empty and error states are designed: one sentence saying why, one action if there is one.
11. At most one filled button on a page; buttons are as wide as their label.

## Colour

Every colour token holds its light and dark value together (`light-dark()`), so a page changes theme by changing `color-scheme` alone. Light is the default whatever the device's setting; the Dark mode switch is in My account, under Appearance, and the server reads the choice from a cookie so the first paint is right.

- **Accent** (`--accent`): the training provider's green. Links, the lit navigation item, completed and paid.
- **Info** (`--info`): a teal-blue for confirmed, delivered and running.
- **Frame** (`--frame`): the pale colour shared by the rail and the header band, and the browser chrome colour.
- **Worksheet**: white in light, dark slate in dark. Secondary text is slate in both themes.
- **Series**: completed uses the accent; in progress, attendance, orders and spend, average score and learners by role each have one series colour.
- **Courses** (`--course-1` to `--course-6`, then `--course-other`): each course in a customer's catalogue has one colour in catalogue order (blue, orange, ochre, violet, rose, plum, then a shared slate for "Other courses"), the same on every page. Course colours are never green, teal or grey, so a course is not read as a status; a course is marked by an 8px square, never the status dot. Each reaches 3:1 on the worksheet in both themes and every pair stays apart under protan and deutan simulation. A legend or the course's name always accompanies the colour, and exact values stay printed.
- **Tints**: a hue at 10% over whatever is beneath. Hover is a 6% neutral tint.

## Type

One system font (`system-ui, -apple-system, "Segoe UI", sans-serif`), 400 for regular text and 600 for emphasis, sizes in rem so browser zoom works.

| Role | Size / line height | Weight |
|---|---|---|
| Page title | 28 / 34 | 600, -.02em |
| Figure value | 22 / 28 | 600, tabular digits |
| Body, navigation, labels and row titles | 14 / 20 | 400 or 600 |
| Captions, small capitals and identifiers | 12 / 16 | 400 or 600 |
| Form fields on touch screens | 16 / 20 | 400 |

- **Small capitals**: the system font at 12px, regular, upper case, .04em tracking, for exactly four things: the head's parent line (in the accent), register column labels, register group rows and the month letters under charts.
- **Numbers** are split from their unit: the value in the figure style, the unit smaller and in the secondary colour. Dates are written 15 Nov 2026 in registers and figures and 15 November 2026 in sentences (`app/dates.py`); times use the 24-hour clock, the staff audit log included.
- **Identifiers** (tenant ID, object ID, record ID) are shown whole at 12/16, with a break allowed after each hyphen.
- **Prose** in a cell keeps a measure of about 72 characters (`--measure`).

## Layout

One skeleton for every signed-in page, drawn as one ruled sheet. The rail and the header band share the frame colour and form an L around the worksheet. The band holds the page head (an optional parent line, the title, a meta line), then four figures on a data page; a service page (Point of contact, My account, the FAQ, Privacy, the signed-out and refusal pages) has the head alone, with the band's edge where the figures would begin. Pages without the rail centre the same sheet. The public sign-in page is the one exception: a standalone, centred dark page.

Overview, Orders, Courses, People and Reports use the title alone. Counts, actions and empty states sit with the records they describe. Record headers show identifying facts and the return link for the page or row that opened them. Service and error headers can add a line of context that helps the visitor continue.

- **Grid.** 12 columns of 72px with 24px gutters (1128px), a main column of 8 and a side column of 4, a 36px page gutter. Below 1024px the columns stack and the side column is opened by its own rule.
- **Lattice.** Two vertical lines 12px outside the grid run from the top of the page through the band to the foot; a third divides main from side and also reaches the foot. Cells share their lines, every horizontal rule runs from line to line, and text sits 24px (`--pad`) inside its cell. Below 768px the screen edges are the lines and text sits 16px in.
- **Navigation.** A bottom tab bar below 768px, a 176px rail at 768 to 1023px and a 240px rail from 1024px. The rail holds the brand, the five sections (and Admin for staff), then the organisation switcher and the account button at its foot. The current item is shown by colour and weight only.

## Components

- **Sections.** A rule from line to line, a 48px heading line (title and count on the left, one action or meta on the right), a hairline, then content, with the white space inside the section under it. Sections stack with no gap; the first in each column is opened by the band's edge.
- **Nothing recorded.** An empty section shows the hatch (`--hatch`) with one plain line on a solid patch, so it reads at full contrast. The hatch is used nowhere else.
- **Notes.** A foot's note is one sentence: its subject in ink, the rest in grey ("Latest recorded completion. Isla Cole, 16 Oct 2026").
- **Figures.** Exactly four per data page, four equal cells sharing their dividers under one rule and ending on the band's edge (two by two below 768px): label, value with its unit smaller, then a caption or a 6px meter. Values come from the page's data; none is invented. A figure that opens another page is a link as large as the figure, with a 12px chevron.
- **Register.** One column per kind of value, fixed widths shared between lists of the same kind, top-aligned rows, group rows on the frame colour, hairlines from line to line, column labels on one line. The whole row is the link; its hover tint has 10px corners and stops 12px short of the lines. Focus returns to the row on Back.
- **Status.** A word with a 6px mark in the same colour, never colour alone.
- **Charts.** Twelve months always in one row (a narrow chart labels months by initial), each value above its bar and only a baseline behind, drawn on the server so they are complete without JavaScript. A month chart split by course stacks each bar by course colour; an order with several courses counts under the course the Orders list shows first.
- **Actions.** A record opens from its full row. A secondary action within a heading or note is an inline link. A standalone section action is a row with an accent label and a chevron. Links, rows, buttons and disclosures share the rail's hover tint on pointer devices. Entry fields use a neutral keyboard focus indicator. A mouse click or tap in People search highlights the edge of its row.
- **Tick boxes.** Every choice, one answer or several, is a square tick box: 16px, a 1.5px line in the secondary text colour, square corners. Chosen, the line and a drawn tick turn the accent, so the tick, not the colour, says it is chosen. The label is the 44px target. Forced-colors mode draws it in the system's colours.
- **Icons.** Material Symbols Rounded, filled in the colour of their text, `aria-hidden`. An icon sits beside its word and never replaces it: before every figure label (the same icon for the same meaning on every page), before every row of a fact list (all rows or none), before a contact's email and phone, before "Check for updates" and receipt links, and after a section's "View" or "All" link. 14px beside captions, 16px beside body text; never on register rows, never in a box.
- **Organisation switcher.** Only for a person with two or more customers: in the rail directly above the account button, built like it. It opens a short list headed "Organisation", one row per organisation with a tick box on the current one; choosing a row switches. A native disclosure, so in the rail (768px and wider) it works without JavaScript. On a phone it stands in for the customer fact in the account menu, which opens only with JavaScript, so there the switcher needs JavaScript too. A long name wraps. A switch never crossfades, so the old customer's page is never drawn over the new one.
- **Contractor.** A label for an outside person given access to chosen customers; it grants nothing. The line under their name reads "Contractor" instead of "Customer member". On the staff page each person with access has a Contractor tick box in its own column before the customers. No badge, no colour, no icon.
- **People.** Name (with the directory portrait when there is one), Role, Programmes and Latest enrolment. A completed enrolment shows its status and date; contacts show a quiet dash. The figures show organisation totals and any filtered counts sit with the search controls. More than twenty learners split into alphabetical role groups.
- **Roster.** One register grouped by status or by role with Learner, Role, completion or status, Attendance and Score. Learner and Role take flexible width. When the register needs more room, the row stacks and the group heading stays in view.
- **Point of contact.** Overview, Orders and record pages share a side section with name, role, email and phone. The page opened from the name link returns to that link.

## Motion

| Name | Token | Speed | Curve | Used for |
|---|---|---|---|---|
| Acknowledge | `--dur-ack` | 200ms | ease-out | press, hover tint, navigation selection, the account menu leaving |
| Swap | `--dur-swap` | 300ms | ease-out | page crossfades, rows arriving, the account menu arriving, theme change |
| Value | `--dur-value` | 350ms | snappy | digits rolling to their value, settling content |
| Showcase | `--dur-show` | 600ms | snappy | a chart drawing in the first time it is seen |
| Reduced motion | `--dur-reduce` | 120ms | ease-out | replaces every change when the visitor asks for less motion |
| Activity | `--dur-activity` | 1600ms | ease-out | the activity bar while a staff action runs; it holds still under reduced motion |

Only `transform` and `opacity` animate, apart from the native Support details fold. The server always renders final values; motion is built over them and removed afterwards, so nothing changes size.
