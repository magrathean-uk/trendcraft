---
name: Client Portal
description: A workspace for training orders, programmes and learners.
colors:
  canvas-light: "#FFFFFF"
  canvas-dark: "#151922"
  completed-light: "#086B33"
  completed-dark: "#47E08C"
typography:
  body:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif'
    fontSize: "0.9375rem"
    fontWeight: 500
spacing:
  unit: "4px"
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

Use the light and dark pairs in [tokens.css](app/static/tokens.css). Use green for completion on Overview and Reports. Average score has its own series colour. Keep labels and exact values visible with the chart marks.

## Layout

Use a 4px grid. Use bottom navigation below 768px, a 176px rail at 768–1023px and a 240px rail from 1024px. Let long titles wrap.

## Components

- **Records.** Keep rows flat, with a soft hover highlight and a visible keyboard outline. Restore row focus on return.
- **Roster.** Align Attendance and Score across groups. Keep the programme name in the sticky phone header. Use an opaque background so learner values stay clear of the labels.

## Do's and Don'ts

Put raw CSS values in [tokens.css](app/static/tokens.css). Check them with the [design lint](checks/design_lint.py).
