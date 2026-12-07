# RA assessment windows and versioned divisions and diagrams — plan (3 Dec 2026)

Two changes to RA HO and RA Branch, following SCCA's assessment windows
(`docs/scca/assessment-windows-2026-12-03/`).

## A. What is drafted and what is live

- **Live**, saved at once, unchanged: Reminders and escalation, Access scope, Past disasters,
  Emergency places (the last two one copy for RA HO, RA Branch and the Sites map).
- **Drafted and published** (four eyes), per module: hazards and guides, sign-off steps,
  statements and notes, renewal settings (as before), and now **Divisions**, **Team diagrams**
  and the new **Assessment windows**.
- Readers use the module's active version; an assessment uses its own version for diagrams, as
  for hazards and steps.
- Old tables stay, read only. Old GET routes answer from the active version; old writes answer
  409 "This setting is now changed in a draft version."

## B. Assessment windows

SCCA's mechanics with RA's words, replacing the assessment period of 29c4a8f:

- Availability per reason (All year, Windows only) in the version; All year by default.
- Windows with SCCA's settings and validation; the date rules are shared code.
- Every way of starting an RA is checked (422 `window_closed`).
- A draft changes and submits until end plus grace days (or the exception's end); then 409.
  Sign-off is never limited.
- Window exceptions per module (`ra.window.exception`, `ra_branch.window.exception`).
- SCCA's System change rule has an RA counterpart (a Structural change on an overdue building
  is refused), so a Structural change exception lifts it.
- Window emails for Annual review windows in `flask ra run-reminders`.
- `flask ra window-transition --until`; demo seed and reset cover the window cases.

## Decisions

- Diagrams are copied into **all** versions of a module, so RAs on retired versions keep an
  uploaded chart. Divisions go into the active version and the open draft.
- A converted period gets an Annual review cut-off a year after the window's end: the old
  period limited when, never which buildings.
- Adding a division from a building's occupants dialog is gone: divisions change only in a
  draft.
