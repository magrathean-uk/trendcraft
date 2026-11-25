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
| `app/static/app.css` | Layout and components: shell, cards, tiles, rows, popover, states. Names only. |
| `app/static/motion.css` | Every animation and transition, including page-to-page transitions. Names only. |
| `app/static/transitions.js` | Runs before first paint and decides whether a navigation drills in, goes back or switches tab. |
| `app/static/app.js` | Digit roll, account popover, theme control, "Updated" age, chart draw-in and readout, the How It Works steps, and the live staff page. |
| `app/templates/_icons.html` | The icon set as an inline SVG sprite. |
| `app/templates/_parts.html` | Small shared pieces: a line of facts joined by dots, the system-page state, the back link. |
| `app/templates/base.html` | The shell every page extends; documents the context it expects at the top. |
| `app/templates/*.html` | One template per page, each documenting at its top the values `app/main.py` passes it. |

Every page the app serves is drawn from these templates: Overview, Orders and an order, Products, People, Reports,
Point of Contact, Who Am I, Admin, and the system pages (not yet assigned, not available, sign-in problem, request
refused, signed out, page not found, page unavailable), plus the public Privacy and How It Works pages. Values arrive
already formatted (dates as dd/MM/yy, pounds split from the sign, IDs shortened to `7c1e…a04b`), so the templates
only lay them out.

## Tokens

**Colour.** Each colour token holds its light and dark value together with `light-dark()`, so a page switches theme by
changing `color-scheme` alone. The accent is `#1C5DBB` in light and `#62A3FF` in dark. Secondary text is the iOS
secondary label colour made slightly stronger (76% instead of 60% in light) so that it reaches 4.5:1 contrast on
every surface it sits on. Status colours (success, warning, danger) are the app's darker text values. Tints are a hue
at 10% over whatever is beneath; hover and the selected sidebar item use the accent tint.

**Background.** Light is flat `#F2F2F7`. Dark is a three-stop gradient from `#0B0B0B` to black. It is fixed to the
screen and never animates, and there is one background for every page.

**Shape.** One radius, `--radius: 10px`, on cards, buttons, inputs, icon tiles, avatars and the segmented control.
`--radius-bar: 5px` is reserved for chart bars. The phone tab bar is the only pill. Badges (Staff, a refusal's
classification) are 4px by 12px of padding with a 24% tint of their colour as the border, so the 10px corner reads as
a rounded rectangle, never a capsule. Cards are flat: surface fill plus a
half-pixel hairline at 8% (a full pixel on 1x screens). There are no shadows. The one translucent material (blur and
saturation) is used only by the phone tab bar. The account popover is an opaque raised surface; instead of a shadow, a
scrim dims the page behind it.

**Space.** 4, 8, 12, 16 and 20px, nothing else. Page edge 16 on phones and 20 on wider screens, 12 between cards,
44px minimum hit target, 52px minimum row height, 78px minimum tile height.

**Type.** One system font (`system-ui, -apple-system, "Segoe UI", sans-serif`), weights 500, 600 and 700 only, sizes
in rem so browser zoom works. The compact scale:

| Role | Size / line height | Weight |
|---|---|---|
| Page title | 28 / 34 | 700 |
| Section | 20 / 25 | 700 |
| Card and row title | 15 / 20 | 600 |
| Body | 15 / 20 | 500 |
| Label | 13 / 18 | 500 |
| Caption (smallest anywhere) | 12 / 16 | 500 |
| Metric value | 22 / 28 | 600, tabular digits |
| Hero metric | 28 / 34 | 700, tabular digits |

Numbers are split from their unit: the value in the metric style, the unit (or the pound sign) smaller and in the
secondary colour. Dates are dd/MM/yy and times HH:mm, on every page including the staff audit log. A section label's
count sits in brackets after it, "Open (4)", so it never reads as part of the label.

Form fields (the staff page's customer picker) use the 15px body size, except on touch screens (`pointer: coarse`),
where they are 16px: below 16px iPhone Safari zooms the whole page when the field takes focus.

**Icons.** One open-licensed line set, [Lucide](https://lucide.dev) v0.460.0 (ISC licence, notice in
`app/static/icons-licence.txt`), inlined as an SVG sprite and drawn with stroke 1.75 on a 24 grid. One size per
context: 24 in the tab bar, 20 in lists and the sidebar, 16 beside text, 12 for chevrons (the back link's included). No emoji, no text glyphs.

## The motion ladder

| Name | Speed | Curve | Used for |
|---|---|---|---|
| Acknowledge | 200ms | ease-out `cubic-bezier(0, 0, .58, 1)` | press, hover tint, sidebar and tab bar selection, popover leaving |
| Swap | 300ms | ease-out | tab switch and theme crossfades, arrival of tiles and rows, popover arriving, greeting |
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
- **Account popover.** Rises 18px and scales from 98.5% while fading in; the scrim behind it fades in at the same
  speed.
- **Theme.** The whole page crossfades; the segmented control's highlight slides to the new choice.
- **Greeting.** The first name fades in with the page.
- **Reports charts.** Drawn on the server as SVG, so they are complete without JavaScript. The first time a chart
  scrolls into view its bars grow from the baseline (the stacked completion bars from the left), staggered, at the
  600ms showcase speed. A 1px rule and a small label follow the pointer over the bar chart with no animation at all.
  Reports has no line chart: its data has no time series, and a chart of invented points would be decoration.
- **How It Works.** Five steps. Next lights the next node and draws the connector into it at 600ms while the step
  cards crossfade (the outgoing card fades out rather than vanishing); Back and the arrow keys reverse it. Without JavaScript every step is listed in full.
- **Staff page.** Forms are sent in the background. The pressed button swaps its label for an activity bar; when the
  work is done the page updates in place: rows that stay travel to their new places (an assigned person's row leaves
  Pending and arrives in With Access), new rows slide in at the top, changed rows flash a 10% tint, and the "Updated"
  stamp is replaced with a short fade. The audit list keeps the newest 12 rows; it asks for new ones every five
  seconds while the page is visible, and they slide in at the top on their own. Under reduced motion a row that
  changes place fades in where it now is. Every "Updated" age (here and on Overview) is replaced with the same short
  fade when it ticks over, never rewritten in place. The Last Sync counts roll like every other stat value. Without JavaScript the same forms post and the page reloads.

Only `transform` and `opacity` ever animate. Under `prefers-reduced-motion: reduce` every change becomes a 120ms
opacity fade: nothing moves, nothing loops, nothing snaps, and the digits do not roll.

Hover exists only for a fine pointer (`@media (hover: hover) and (pointer: fine)`): a 10% accent tint, 200ms. Press is
an opacity change to 80%, never a scale.

## Theme

The theme is a cookie (`theme=light|dark|system`, default `system`). The server writes it into `<html data-theme>` and
into the `color-scheme` and `theme-color` meta tags, so the first paint is already right and there is no flash. The
appearance control in the account popover sets the cookie and switches without a reload.

## Rules

1. One radius (10px; 5px for chart bars; the tab bar is the only pill).
2. Compact type, nothing below 12px; one font.
3. Spacing only from the 4px scale; same controls are the same size; edges line up.
4. Labels are one to three words in Title Case; descriptions are one sentence. No exclamation marks, no
   "Welcome back", no "Oops", no "Please".
5. No fake loading: pages are rendered on the server, so there are no skeletons where nothing is being waited for.
6. Every control responds on the first click and has at least a 44px target.
7. Both themes reach 4.5:1 text contrast.
8. Empty and error states are designed: one sentence saying why, one action if there is one.
9. Every page, including not-found and other system pages, uses the same shell and footer.

## How the lint enforces it

`python checks/design_lint.py` scans `app/static/*.css` (except `tokens.css`), `app/static/*.js` and every template.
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
- anything in `tokens.css` that is not a token definition.

`tests/test_design_browser.py` adds what a text scan cannot see. It starts the real app (with `ENV=local`, the local
identity shim and the throwaway test database), opens every page as a customer, as staff and as nobody on Chromium,
WebKit and Firefox at 390, 820 and 1440px in light and dark, and checks: no sideways scroll, no console or network
error, no layout shift after load, text contrast, every clickable thing is at least 44px and responds to the first
real click, only transform and opacity animate, reduced motion means nothing moves, the dark first paint is dark,
page transitions run in both directions, the charts and the How It Works steps animate as described, and the staff
page updates in place. The page sweep runs one browser per thread, so the whole suite takes a few minutes.

## Seeing it

Run the portal locally as the README describes ("Run it locally") and switch between the invented users in the
footer. Change theme from the account button. `./check.sh` saves a screenshot of every page in every engine, width
and theme to `artifacts/screenshots` (set `DESIGN_SCREENSHOTS` to put them elsewhere).
