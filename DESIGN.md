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
typography:
  body:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif'
    fontSize: "0.9375rem"
    fontWeight: 500
spacing:
  unit: "4px"
  inset: "12px"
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

Use the light and dark pairs in [tokens.css](app/static/tokens.css). The accent is the training provider's green, and completed and paid use it too. Confirmed, delivered and running use the info teal-blue. The rail and header band share the pale frame colour. Light is the default theme; Light / Dark is stored in a cookie. Average score has its own series colour; learners by role on People use one slate series colour. Keep labels and exact values visible with the chart marks.

## Layout

One skeleton for every signed-in page: rail and header band form one frame around the worksheet. The band holds a three-line page head with the data stamp on the right, then four figures. The worksheet is 12 columns of 72px with 24px gutters (1128px), a main column of 8 and a side column of 4. Rules sit on the grid and text sits 12px inside them, so a page has two left edges. Use a 4px grid. Use bottom navigation below 768px, a 176px rail at 768–1023px and a 240px rail from 1024px. Let long titles wrap.

## Components

- **Sections.** A rule, a 48px heading line, a hairline, then content. No boxes, no pills.
- **Figures.** Exactly four per page, each opened by a rule: label, value with its unit smaller, then a caption or a 6px meter. A figure that opens another page is a link as large as the figure, with a 12px chevron (Overview's Average attendance opens Reports' attendance chart).
- **Register.** One column per kind of value, fixed widths shared between lists of the same kind, top-aligned rows, group rows on the frame colour, status as a word with a 6px mark, whole-row hover tint with 10px corners. Restore row focus on return. Orders, the programme roster, a learner's enrolments, People and Reports' roles are registers.
- **Roster.** One register grouped by status or by role: Learner, Role, Completed, Attendance (meter and figure), Score. Its column labels stay in view and are frosted; on phones the group row carries the programme name and stays in view instead.

## Do's and Don'ts

Put raw CSS values in [tokens.css](app/static/tokens.css). Check them with the [design lint](checks/design_lint.py).
