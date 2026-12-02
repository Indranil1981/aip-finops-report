# Architecture

::: mermaid
graph LR
    T[Timer: REPORT_SCHEDULE] --> FN[Function App: builds the Excel workbook]
    U[POST /api/send: send now] --> FN
    FN -->|reads, managed identity| ST[Storage: Cost Management FOCUS export]
    FN -->|reads, managed identity| AM[Azure Monitor: usage per container, index, source]
    FN -->|SMTP, STARTTLS or TLS| M[Mail server on the AWS side]
    M --> R[Recipients in the allowed domain]
    FN -. failed run .-> AL[Alert on Application Insights: email to the owner]
:::

| Part | What it does | Configured where |
|---|---|---|
| Function App (Flex Consumption, Python 3.11) | Timer, send-now and download endpoints; finds the newest export run for the month, collects measured usage, runs the chargeback engine, writes the workbook, emails it | App settings (export location, usage sources, schedule, recipients, mail server); `api/rules.json` (chargeback rules) |
| Storage | The Cost Management export | Created with the export |
| Mail server | Sends the email (AWS route, to be confirmed) | `SMTP_*` settings; credentials in Key Vault if it uses a username and password |
| Alert | Emails the owner when a run fails | Log search alert on Application Insights, with an action group |

**Why one Function App:** the four functions share the same code, settings, identity, permissions and logs; splitting
them would duplicate all of that for a workload of one run a month. **Why settings, not code:** schedules, recipients
and the mail route change without a release; the only code is what has to be: the chargeback calculation, the workbook
and sending.
