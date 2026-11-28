---
name: Client Portal
description: A workspace for training orders, programmes and learners.
colors:
  canvas-light: "#FFFFFF"
  canvas-dark: "#151922"
  frame-light: "#F2F8FA"
  frame-dark: "#0E151A"
  accent-light: "#038008"
  accent-dark: "#5BD88A"
  completed-light: "#038008"
  completed-dark: "#5BD88A"
  info-light: "#1F6F86"
  info-dark: "#7CC7DC"
  course-1-light: "#284CAC"
  course-1-dark: "#618DF3"
  course-2-light: "#BA4F1F"
  course-2-dark: "#B74506"
  course-3-light: "#B38F18"
  course-3-dark: "#A88822"
  course-4-light: "#8C5CBD"
  course-4-dark: "#8256AF"
  course-5-light: "#D86692"
  course-5-dark: "#D55C8C"
  course-6-light: "#841D6B"
  course-6-dark: "#E6A2E7"
  course-other-light: "#7D8898"
  course-other-dark: "#A4AFBF"
typography:
  body:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif'
    fontSize: "0.875rem"
    fontWeight: 400
  kicker:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif'
    fontSize: "0.75rem"
    fontWeight: 400
    letterSpacing: "0.04em"
spacing:
  unit: "4px"
  inset: "12px"
  pad: "24px"
  gutter: "36px"
  content: "1128px"
rounded:
  flat: "0px"
  row-hover: "10px"
components:
  record-row:
    typography: "{typography.body}"
    rounded: "{rounded.flat}"
  completion-fill-light:
    backgroundColor: "{colors.completed-light}"
  completion-fill-dark:
    backgroundColor: "{colors.completed-dark}"
---

# Client Portal

## Overview

Training buyers use the portal to find orders, courses, people and programme results. See the [implementation guide](docs/design.md) for templates, states and motion.

## Colors

Use the light and dark pairs in [tokens.css](app/static/tokens.css). The accent is the training provider's green, and completed and paid use it too. Confirmed, delivered and running use the info teal-blue. The rail and header band share the pale frame colour. Light is the default theme. The Dark mode setting in My account is stored in a cookie. Average score has its own series colour; learners by role on People use one slate series colour. Each course in a customer's catalogue has one colour in catalogue order (blue, orange, ochre, violet, rose, plum, then a shared slate Other), the same on every page: the month charts on Overview, Orders and Reports stack each bar by course, and Paid spend and Booked units by course draw each meter in its course colour. Course colours are never green, teal or grey, are marked by a square (never the status dot), reach 3:1 in both themes and stay apart for the common colour-vision deficiencies. Keep labels, a legend and exact values visible with the chart marks.

## Layout

One skeleton for every page, signed in or not, drawn as one ruled sheet: rail and header band form one frame around the worksheet. The band holds a page head with an optional context line, then four figures on a data page; a service page (My account, Point of contact, How it works, Privacy, the signed-out and refusal pages) has the head alone. Pages without the rail centre the same sheet. The worksheet is 12 columns of 72px with 24px gutters (1128px), a main column of 8 and a side column of 4. Two vertical lines, 12px outside the grid, run from the top of the page to its foot; a third divides main from side in the middle of the old gutter and also reaches the foot. Cells share their lines, every horizontal rule runs from line to line, and text sits 24px inside its cell (still 12px inside the grid). Use a 4px grid. Use bottom navigation below 768px, a 176px rail at 768–1023px and a 240px rail from 1024px. Let long titles wrap.

## Components

- **Sections.** A rule from line to line, a 48px heading line, a hairline, then content, with the white space inside the section under it. Sections stack with no gap; the first in each column is opened by the band's edge. No boxes, no pills. A section with nothing recorded shows the hatch with one plain line on a solid patch. A foot's note is one sentence: its subject in ink, the rest in grey.
- **Small capitals.** System font, 12px, regular, upper case, slight tracking, for exactly: the head's parent line (accent), register column labels, register group rows and the month letters under charts.
- **Figures.** Exactly four per page, four equal cells sharing their dividers under one rule and ending on the band's edge (two by two below 768px): label, value with its unit smaller, then a caption or a 6px meter. A figure that opens another page is a link as large as the figure, with a 12px chevron (Overview's Average attendance opens Reports' attendance chart).
- **Register.** One column per kind of value, fixed widths shared between lists of the same kind, top-aligned rows, group rows on the frame colour, status as a word with a 6px mark, hairlines from line to line, a row hover tint with 10px corners that stops 12px short of the lines. Restore row focus on return. Orders, Products, a course's programmes and orders, the programme roster, a learner's enrolments, People, Reports' roles and finished programmes, and the staff page's access lists and audit log are registers. On the staff page each person with access is one row with a tick box per customer and one Save. The first or last visit stays visible, and Details reveals both account identifiers when needed. Column labels stay on one line.
- **Actions.** A section's action below its text is a row, with an accent label and a chevron. Links, rows, buttons and disclosures share the rail's rounded hover tint on pointer devices. Entry fields use a neutral focus outline.
- **Organisation switcher.** Only for a person with two or more customers: in the rail directly above the account button, built like the account button (one rail row, an icon, the organisation's name, the up-down chevron, the same hover tint and focus ring). It opens a short list headed "Organisation", one row per organisation with a square tick box, ticked on the current one; choosing a row switches. A native disclosure, so in the rail (768px and wider) it works without JavaScript; Escape closes it and the arrow keys move along the list. A long name wraps, never cut. On a phone it stands in for the customer fact in the account menu, and that menu opens only with JavaScript, so there the switcher needs JavaScript too. A switch never crossfades: the old customer's page is not drawn over the new one. One customer: no switcher and no gap.
- **Contractor.** A label for an outside person given access to chosen customers; it grants nothing by itself. Where the portal shows who someone is, the line under their name reads "Contractor" instead of "Customer member" (account menu, My account's head and Access fact); members see what they always saw. On the staff page the plain word "Contractor" stands above that person's identifiers, and each person with access has one Contractor tick box in its own column before the customers' column, saved with them by the same Save (which then sits under the customers). Below 1400px the tick boxes go under the account details. No badge, no colour, no icon.
- **Icons.** An icon names a kind of thing (a date, a price, a person, an organisation) or an action (open, check again, email, call). It sits beside its word, never replaces it: before the label of every figure (the same icon for the same meaning on every page, from one map in the `figures` macro) and of every row of a fact list (all rows or none), before a point of contact's email and phone, before "Check for updates" (refresh) and a receipt link (document), and after a section's "View ..." or "All ..." link (arrow). Selected section headings use the same icons to identify access, sync, learning progress and order documents. Same Material Symbols Rounded set as the rail, filled in the colour of its text, 14px beside captions and 16px beside body text (`--icon-label`, `--icon-sm`), `aria-hidden`. It adds no height and shifts no column; never on register rows, never in a box.
- **Tick boxes.** Every choice, one-answer or several, is a square tick box: 16px, a 1.5px line in the secondary text colour, square corners, never a round radio mark. Chosen, the line and a drawn tick turn the accent colour, so the tick, not the colour, says it is chosen. The label around it is the 44px target; focus shows the usual ring. Forced-colors mode draws it in the system's colours.
- **Prose.** Paragraphs in a cell keep a measure of about 72 characters.
- **Point of contact.** Overview, Orders and a course end their side column with the same "Point of contact" section: name, role, email and phone.
- **People.** Directory profile photos sit beside names when available. Name, Role, Programmes and Latest (the most recent enrolment's status word, or its completion date); contacts show a quiet dash. More than twenty learners split into role groups, alphabetical. Below 1280px each row stacks.
- **Roster.** One register grouped by status or by role: Learner, Role, Completed, Attendance (meter and figure), Score. Its column labels stay in view and are frosted; on phones the group row carries the programme name and stays in view instead.

## Do's and Don'ts

Put raw CSS values in [tokens.css](app/static/tokens.css). Check them with the [design lint](checks/design_lint.py).
