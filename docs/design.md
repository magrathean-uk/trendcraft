# Design system

The portal's look and motion are carried over from the author's own iOS app: one corner radius, a 4px grid, flat
cards with hairline edges, one system font, and three motion speeds. The web version keeps those rules and adds the
things a website needs that an iPhone app gets from the system: page-to-page transitions, a sidebar for wide screens,
pointer hover, and a server-chosen theme.

Everything raw lives in one file, `app/static/tokens.css`. Everything else refers to its names, and
`checks/design_lint.py` fails the build if it does not.

## Files

| File | What it holds |
|---|---|
| `app/static/tokens.css` | Every colour, size, radius, speed, curve and opacity. Nothing else may contain a raw value. |
| `app/static/app.css` | Layout and components: shell, cards, tiles, lists that become tables, facts, buttons, account menu, states. Names only. |
| `app/static/motion.css` | Every animation and transition, including page-to-page transitions. Names only. |
| `app/static/transitions.js` | Runs before first paint and decides whether a navigation drills in, goes back or switches tab. |
| `app/static/app.js` | Digit roll, account menu, theme control, "Updated" age, chart draw-in and readout, the "How it works" steps, and the live staff page. |
| `app/templates/_icons.html` | The icon set as an inline SVG sprite. |
| `app/templates/_parts.html` | Small shared pieces: an identifier shown whole, a line of facts, a section heading, a list's header row, the system-page state, the back link, an order row. |
| `app/templates/base.html` | The shell every page extends; documents the context it expects at the top. |
| `app/templates/*.html` | One template per page, each documenting at its top the values `app/main.py` passes it. |

Every page the app serves is drawn from these templates: Overview, Orders and an order, Products, People, Reports,
Point of contact, Who am I, Admin, and the system pages (not yet assigned, not available, sign-in problem, request
refused, signed out, page not found, page unavailable), plus the public Privacy and "How it works" pages. Values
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

## Layout

One grid for every signed-in page. Under 768px: one column, 16px page edge, a tab bar at the bottom. From 768px: a
232px sidebar, then the content. From 1024px the content starts 40px from the sidebar and runs to at most 1128px,
which fills a 1440px window exactly; on a wider window the content keeps its left edge and its width, and the spare
space is on the right. Nothing is centred in "what is left", so no band opens between sidebar and content.

Pages with no navigation (public and system pages) are one column of 680px (880px for "How it works"), centred in
the window with its text left-aligned.

Lists are one card with a hairline between rows. Below 1200px a row is two lines: its title with the main value
beside it, then a line of facts. From 1200px, where every column fits on one line, a list marked `table` puts the same
cells on shared columns under a header row (CSS subgrid; the markup is the same at every width). Orders, order lines,
Products, People and Programmes are tables. The staff page's lists keep labelled facts at every width, because each
row holds two whole identifiers.

A line of facts ("5 orders · £13,994 in total") draws its dots in the stylesheet, in each fact's own left padding;
the line is pulled left by that padding and clipped there, so a fact that wraps to a new line never starts with a dot
and a line never ends with one.

Facts in a card (Who am I, Point of contact, Not yet assigned) are a label and its value side by side, the value
starting beside the label, not right-aligned across the card.

## Tokens

**Colour.** Each colour token holds its light and dark value together with `light-dark()`, so a page switches theme by
changing `color-scheme` alone. The accent is `#1C5DBB` in light and `#62A3FF` in dark. Secondary text is the iOS
secondary label colour made slightly stronger (76% instead of 60% in light) so that it reaches 4.5:1 contrast on
every surface it sits on. Status colours (success, warning, danger) are the app's darker text values. Tints are a hue
at 10% over whatever is beneath; hover and the selected sidebar item use the accent tint. Sidebar icons are the
secondary text colour; only the selected one is accent.

**Background.** Light is flat `#F2F2F7`. Dark is a three-stop gradient from `#0B0B0B` to black. It is fixed to the
screen and never animates, and there is one background for every page.

**Shape.** One radius, `--radius: 10px`, on cards, buttons, inputs, icon tiles, avatars and the segmented control.
`--radius-bar: 5px` is for chart bars and for badges (an order's status, Staff, a refusal's classification): a badge
is 24px tall, and the 10px corner at that height is a pill. The phone tab bar is the only pill. Cards are flat:
surface fill plus a half-pixel hairline at 8% (a full pixel on 1x screens). The one translucent material (blur and
saturation) is used only by the phone tab bar. There is one shadow, on the account menu: it floats over the page, and
the earlier scrim that dimmed the page behind it turned every white card grey. An unseen layer still sits under the
open menu so a click elsewhere closes it.

**Space.** 4, 8, 12, 16 and 20px inside components. Wide screens add 24, 32 and 40px on the same 4px grid for page
gutters and the gap between sections (32px), which the phone scale has no step for. 12 between tiles, 44px minimum
hit target, 52px minimum row height, 78px minimum tile height.

**Type.** One system font (`system-ui, -apple-system, "Segoe UI", sans-serif`), weights 500, 600 and 700 only, sizes
in rem so browser zoom works. The compact scale:

| Role | Size / line height | Weight |
|---|---|---|
| Page title | 28 / 34 | 700 |
| Section | 20 / 25 | 700 |
| Section heading, card and row title | 15 / 20 | 600 |
| Body | 15 / 20 | 500 |
| Label | 13 / 18 | 500 |
| Caption (smallest anywhere) | 12 / 16 | 500 |
| Identifier | 13 / 18 | 500, system monospace |
| Metric value | 22 / 28 | 600, tabular digits |
| Hero metric | 28 / 34 | 700, tabular digits |

Numbers are split from their unit: the value in the metric style, the unit smaller and in the secondary colour; a
pound sign is the size of its figure and in the secondary colour. Dates are dd/MM/yy and times HH:mm, on every page
including the staff audit log. A section heading is in the primary colour and lines up with the card under it; its
count follows in the secondary colour, "Open 4", and is left out when it would be zero.

One system font for all words and numbers. The system monospace font is used for identifiers only, where every
character has to be told apart.

Form fields (the staff page's customer picker) use the 15px body size, except on touch screens (`pointer: coarse`),
where they are 16px: below 16px iPhone Safari zooms the whole page when the field takes focus.

**Icons.** One open-licensed line set, [Lucide](https://lucide.dev) v0.460.0 (ISC licence, notice in
`app/static/icons-licence.txt`), inlined as an SVG sprite and drawn with stroke 1.75 on a 24 grid. One size per
context: 24 in the tab bar and on system pages, 20 in the sidebar and menu, 16 beside text, 12 for chevrons (the back
link's included). An icon appears only where it tells something apart: navigation, an audit event's kind, the sync
state, a button's action. Rows, page sub-lines and tiles carry none. No emoji, no text glyphs.

**Buttons.** As wide as their label, 44px tall. One filled button on a page (Sync now, Email, Next, a system page's
way out); every other action is tinted. Remove is quiet until pressed once, then turns red and reads Confirm.

## The motion ladder

| Name | Speed | Curve | Used for |
|---|---|---|---|
| Acknowledge | 200ms | ease-out `cubic-bezier(0, 0, .58, 1)` | press, hover tint, sidebar and tab bar selection, account menu leaving |
| Swap | 300ms | ease-out | tab switch and theme crossfades, arrival of tiles and rows, account menu arriving, greeting |
| Value | 350ms | snappy `cubic-bezier(.22, 1, .36, 1)` | drill-in and back slides, the travelling title, digit roll, segmented highlight |
| Showcase | 600ms | snappy | only a chart drawing in the first time it is seen, and the "How it works" steps |
| Reduced motion | 120ms | ease-out | replaces every change when the visitor asks for less motion |
| Activity | 1600ms | ease-out | the activity bar's sweep while a staff action runs, as in the app; it holds still under reduced motion |

Where things move:

- **Page to page** (cross-document view transitions, Chromium and Safari; Firefox navigates normally). Drilling in
  slides the new page in from the right while the old one moves 30% left and fades; going back reverses it; switching
  tabs crossfades. The sidebar, tab bar and background are captured separately and hold still.
- **Row to detail.** The clicked row's title travels into the detail header. Only that one element is named, just
  before the snapshot, and the name is cleared when the transition ends.
- **Arrival.** Tiles, rows and blocks rise 8px and fade in, 30ms apart, for the first eight; the rest arrive with the
  eighth. The stagger index is written by the server as `style="--i: n"`. When the whole page is sliding, its contents
  do not move a second time.
- **Metrics.** Digits roll to their value once, when first seen. The server always renders the final number; the roll
  is built over it and removed afterwards, and nothing changes size.
- **Account menu.** Rises 18px and scales from 98.5% while fading in. Beside the sidebar it opens directly above the
  account button and is exactly as wide as the sidebar's contents, so it never overhangs the page.
- **Theme.** The whole page crossfades; the segmented control's highlight slides to the new choice.
- **Greeting.** The first name fades in with the page.
- **Reports charts.** Drawn on the server as SVG, so they are complete without JavaScript. The first time a chart
  scrolls into view its bars grow from the baseline (the stacked completion bars from the left), staggered, at the
  600ms showcase speed. A 1px rule and a small label follow the pointer over the bar chart with no animation at all.
  Reports has no line chart: its data has no time series, and a chart of invented points would be decoration.
- **How it works.** Five steps. Next lights the next node and draws the connector into it at 600ms while the step
  cards crossfade (the outgoing card fades out rather than vanishing); Back and the arrow keys reverse it. Without JavaScript every step is listed in full.
- **Staff page.** Forms are sent in the background. The pressed button swaps its label for an activity bar; when the
  work is done the page updates in place: rows that stay travel to their new places (an assigned person's row leaves
  "Waiting for access" and arrives in "With access"), new rows slide in at the top, changed rows flash a 10% tint, and the "Updated"
  stamp is replaced with a short fade. The audit list keeps the newest 12 rows; it asks for new ones every five
  seconds while the page is visible, and they slide in at the top on their own. Under reduced motion a row that
  changes place fades in where it now is. Every "Updated" age (here and on Overview) is replaced with the same short
  fade when it ticks over, never rewritten in place. The record counts roll like every other stat value. Without JavaScript the same forms post and the page reloads.

Only `transform` and `opacity` ever animate. Under `prefers-reduced-motion: reduce` every change becomes a 120ms
opacity fade: nothing moves, nothing loops, nothing snaps, and the digits do not roll.

Hover exists only for a fine pointer (`@media (hover: hover) and (pointer: fine)`): a 10% accent tint, 200ms. Press is
an opacity change to 80%, never a scale.

## Theme

The theme is a cookie (`theme=light|dark|system`, default `system`). The server writes it into `<html data-theme>` and
into the `color-scheme` and `theme-color` meta tags, so the first paint is already right and there is no flash. The
appearance control in the account menu sets the cookie and switches without a reload.

## Rules

1. One radius (10px; 5px for chart bars; the tab bar is the only pill).
2. Compact type, nothing below 12px; one font.
3. Spacing only from the 4px scale; same controls are the same size; edges line up.
4. Labels are one to three words in sentence case (only the product name, people's names and job titles, and
   product names keep their capitals); descriptions are one sentence. No exclamation marks, no "Welcome back", no
   "Oops", no "Please".
5. No fake loading: pages are rendered on the server, so there are no skeletons where nothing is being waited for.
6. Every control responds on the first click and has at least a 44px target.
7. Both themes reach 4.5:1 text contrast.
8. Empty and error states are designed: one sentence saying why, one action if there is one. An empty list is a
   sentence on the page, never a card at the weight of data.
9. Every page, including not-found and other system pages, uses the same shell and footer.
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
- an SVG corner radius (`rx`, `ry`) other than the two radius tokens' values, 5 and 10 (icon drawings excepted);
- `text-overflow: ellipsis`, a line clamp, or an ellipsis typed into a template, a script or a value formatted in
  `app/main.py`;
- anything in `tokens.css` that is not a token definition.

`tests/test_design_browser.py` adds what a text scan cannot see. It starts the real app (with `ENV=local`, the local
identity shim and the throwaway test database), opens every page as a customer, as staff and as nobody on Chromium,
WebKit and Firefox at 390, 820 and 1440px in light and dark, and checks: no sideways scroll, no clipped or shortened
text, no console or network error, no layout shift after load, text contrast, every clickable thing is at least 44px and responds to the first
real click, only transform and opacity animate, reduced motion means nothing moves, the dark first paint is dark,
page transitions run in both directions, the charts and the "How it works" steps animate as described, and the staff
page updates in place. The page sweep runs one browser per thread, so the whole suite takes a few minutes.

The clipped-text check (`CLIPPED_TEXT` in that file) fails a page if the document scrolls sideways, or if any visible
element holding text is wider than its box (`scrollWidth > clientWidth + 1`), is taller than a box that clips
downwards, has `text-overflow: ellipsis` or a line clamp, or has an ellipsis in its text. It also runs with the
account menu open and on the staff page after a sync, at 1440px and at 390px.

## Seeing it

Run the portal locally as the README describes ("Run it locally") and switch between the invented users in the
footer. Change theme from the account button. `./check.sh` saves a screenshot of every page in every engine, width
and theme to `artifacts/screenshots` (set `DESIGN_SCREENSHOTS` to put them elsewhere).
