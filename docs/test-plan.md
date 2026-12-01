# One-week test plan (DEV)

| Day | Work | Done when |
|---|---|---|
| 1 | Create the Cost Management export if it doesn't exist (first data takes up to a day). Ask Alex about a mailbox (see production-email.md). Confirm access: Contributor on the report resource group; read access to the export storage | Export created; access confirmed |
| 1 | Run locally: tests, then a workbook from the sample export (README, section 1) | 43 tests pass; workbook opens in Excel |
| 2 | Deploy the report resources (`scripts/deploy-function.ps1`); create the export to the storage it prints; run `scripts/check-tags.ps1` | Health check returns ok; the tag check passes for the three DEV groups |
| 3 | Deploy the monthly report workflow (`scripts/deploy-logicapp.ps1`, sendMode `outlook`); authorise the Outlook connection; Run | **The first email arrives with the workbook attached** |
| 4 | Validate on real DEV data: totals in the workbook against Cost Management cost analysis (same scope, month and cost type); change recipients and the schedule in the parameter file and redeploy; deploy the weekly month-to-date report | Totals match; changes needed no code |
| 4 | Failure test: set a wrong period (for example 2026-13) and Run | The run fails and the alert email arrives |
| 5 | Switch to the shared mailbox if it's ready (sendMode `graph`); demo to Alex; hand the deployment over to Cristian | Demo done; handover notes written |

## Acceptance checks

| # | Check | Pass when |
|---|---|---|
| 1 | Scheduled run | The email arrives at the scheduled time with `aip-chargeback-<YYYY-MM>.xlsx` attached |
| 2 | On demand | Logic App > Run sends the report straight away |
| 3 | Configurable recipients | Editing `recipients` and redeploying changes who receives it; an address outside `allowedDomain` is dropped |
| 4 | Configurable schedule and period | Editing `recurrence` and `period` changes when and what is sent, with no code change |
| 5 | Correct figures | The Summary total equals the Cost Management total for the same month; "Statement reconciles" shows Yes |
| 6 | Failure alert | A failed run emails the alert address |
| 7 | No sensitive data in run history | In the Logic App run history, the Build_report and send steps show their inputs and outputs as secured |
