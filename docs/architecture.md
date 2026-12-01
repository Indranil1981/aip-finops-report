# Architecture

::: mermaid
graph LR
    S[Schedule or Run in the portal] --> LA[Logic App: period, recipients, sender]
    LA -->|POST /api/report| FN[Function App: builds the Excel workbook]
    FN -->|reads, managed identity| ST[Storage: Cost Management FOCUS export]
    LA -->|Outlook connector for testing, or Graph with managed identity| M[Email with the workbook attached]
    LA -. failed run .-> AL[Alert email to the owner]
:::

| Part | What it does | Configured where |
|---|---|---|
| Logic App (one per report) | Schedule, period, recipient list (filtered to the allowed domain), sending | `logicapp/parameters.<report>.json`, or the Logic App designer |
| Function App (Flex Consumption, Python) | Finds the newest export run for the month, runs the chargeback engine, writes the workbook | App settings (export location); `api/rules.json` (chargeback rules) |
| Storage | The existing Cost Management export | Created with the export (see the chargeback POC runbook) |
| Alert | Emails the owner when a workflow run fails | `alertEmail` parameter |

**Why this shape:** all the parts that change often (schedules, recipients, sender) are configuration. The only code
is the part that has to be: the chargeback calculation, already tested, and the workbook.
