# RA: assessment windows, versioned divisions and diagrams (3 Dec 2026)

| | |
|---|---|
| RA configuration | Divisions, Team diagrams and Assessment windows are drafted and published (four eyes). Reminders and escalation, Access scope, Past disasters and Emergency places stay live |
| Assessment windows | SCCA's, per module: a Windows-only reason starts only in a window or under a window exception; drafts change until end plus grace days; sign-off is never limited |
| Replaces | The assessment period of 2 Dec; a switched-on period is converted by migration `a5c7e9b1d3f6` |
| Rollout | Backend first: `flask db upgrade`, `flask rbac sync`, publish the windows, `flask ra window-transition --until <date>` |
| Details | `docs/ra/assessment-windows-2026-12-03/` (plan, tasks, result) |
