# Task Management: In approval counts what each user signs; RA Approval card (3 Dec 2026)

| | |
|---|---|
| Bug | A signer who didn't oversee a module saw In approval 0 for records where they sign a later step or had already approved |
| Cause | `services/tasks.py` `collect` counted only the waiting step and what the user created (RA: also LIC, LICOM) |
| Fix | In approval is every record in approval the user signs (any step that isn't skipped), created or submitted; RA also LIC and LICOM. Waiting for me is unchanged. Overseers see everything, as before. No role grant changed |
| No signer | A waiting step without a user shows *No user picked* and counts as stuck |
| Counts after an action | Pages stay alive in the in-app tabs, so Home and Task Management read the counts again when their tab comes back to the front (no page reload) |
| RA Approval card | `RaApprovalPanel.vue` replaces the approve, on-behalf and Sign-off history cards; Monitoring shows it without actions |
| Head office buildings | Sub Directorate and Group are required by the form, the API and the import's new building |

## Open

- RA stores no reminder events (only counters), so the timeline shows none.
- The migration of signed historical RA workbooks creates head office buildings without a
  Sub Directorate or Group; they are asked on the next save.
