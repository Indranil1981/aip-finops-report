# AI Platform chargeback report (Excel by email): POC package

An Excel chargeback report for the AI Platform, built and emailed by **one Azure Function App**, on a schedule or on
demand. It shows each use case's cost: its direct cost, its model cost through the Foundry project tag, and its share
of shared services, split by measured usage where Azure gives a signal and by an agreed rule otherwise. Every figure
reconciles to the Azure bill.

**Who does what:** Infra creates, configures and owns every Azure resource. Accenture provides this package (the code,
the setup script and the test checklist), generates test usage and checks the results.

**Infra starts here: [docs/infra-handover.md](docs/infra-handover.md)**: every resource, name, tag, setting and
permission, with the reason for each (the same content as the Azure DevOps task).

## What the Function App does

| Function | Started by | What it does |
|---|---|---|
| `scheduled_report` | Timer, on the `REPORT_SCHEDULE` setting (UTC) | Builds the report for `REPORT_PERIOD` and emails it |
| `send_now` | `POST /api/send` (function key) | Builds and emails the report now; optional body `{"period": "2026-11"}` |
| `report` | `GET /api/report` (function key) | Returns a JSON summary; with `&format=xlsx`, the workbook itself |
| `health` | `GET /api/health` (no key) | Confirms the app is running |

Email goes through an **SMTP server** (the AWS route, still to be confirmed): see [docs/email.md](docs/email.md).
Until email is configured, the workbook can always be downloaded from `/api/report?format=xlsx`.

## What's in this package

| Folder | What it is |
|---|---|
| `api/` | The Function App (Python 3.11): chargeback engine, workbook, email, and the four functions above |
| `api/rules.json` | Chargeback rules: Foundry project to use case (ACC, and the POC's test use case `tst`), agents, usage mapping, the shared-cost rule |
| `scripts/` | `setup-function.ps1` (optional script for Infra) and `check-tags.ps1` (read-only tag check) |
| `docs/` | Infra handover, manual setup in the portal, email, CI/CD pipeline, test plan, architecture |
| `tools/` | `make_package.py` builds the code package; `make_sample_export.py` makes test data; demo inputs in `samples/` |
| `tests/` | Automated tests (unit tests, the full chain on sample data, the pipeline files) |
| `devops/pipelines/` | The CI/CD pipelines, in the AI Platform's structure: `finops/` (settings, DEV release, pull request tests), `templates/` (test, build, release stages), `scripts/` (health check) |

## Run it locally (no Azure needed)

```powershell
python -m pip install -r api/requirements.txt -r devops/requirements-dev.txt   # app and test-only packages
python -m unittest discover -s tests -v             # the full test suite
python tools/make_sample_export.py --out sample-export --month 2026-11
cd api; python -m report --exports ../sample-export --period 2026-11 --out ../aip-chargeback-2026-11.xlsx; cd ..
```

Open `aip-chargeback-2026-11.xlsx`. The sample data is made up. Nothing here touches Azure or sends email.

To see shared costs split between two use cases by measured usage (sample usage and rules in `tools/samples/`):

```powershell
python tools/make_sample_export.py --out sample2 --month 2026-11 --second-use-case
cd api; python -m report --exports ../sample2 --period 2026-11 --rules ../tools/samples/rules-demo.json `
  --usage ../tools/samples/usage-demo.json --out ../measured-2026-11.xlsx; cd ..
```

## CI/CD in Azure DevOps

`devops/pipelines/finops/test-finops.yml` runs the tests on every pull request (through the build validation policy on
`main`). `devops/pipelines/finops/deploy-finops-dev.yml` runs on every merge into `main`: tests, builds the package and,
after the DEV environment's approval, publishes it to the DEV Function App and checks it answers. The tests run on a
Microsoft-hosted agent (`ubuntu-latest`); the build and release stages run on the self-hosted pool inside the network
(`POOL-AIP-DEV`), whose machines already trust the company proxy, and publish with Azure Functions Core Tools as the
platform's other Function App pipelines do; settings are in
`devops/pipelines/finops/finops-config.yml`. One-time set-up by Infra: [docs/pipeline.md](docs/pipeline.md). `python tools/make_package.py` builds the
same package locally (`dist/`).

## The company proxy's certificate (Zscaler)

The app's outbound HTTPS (Azure Monitor, Log Analytics, the mail server) passes through Zscaler, which inspects TLS
with its own certificate. As in the platform's DSP Function App, the report, send and scheduled functions build
`/tmp/ca-bundle.pem` at the start of each run (`chargeback/tls.py`): the system's certificates (`/usr/lib/ssl/cert.pem`)
plus the company certificates, then point `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` at it. If the bundle can't be
created, the error is logged and the run stops. Company certificates come from `api/certs/` (shipped with the code) and
`/var/ssl/certs/` (uploaded to the Function App, "Accessible to app code"); each is added as PEM, since OpenSSL ignores
raw DER in a bundle. `/api/health` shows how many the code can see (`extraCertificates`).

## When something fails: the answers

Every failure returns JSON with `error` (what happened), `kind` (a short code, also in the logs) and, where it helps,
`hint` (what to check). The scheduled run logs the same reason, then fails, so the failure alert fires.

| HTTP | `kind` | Meaning | Check |
|---|---|---|---|
| 400 | `period` | The requested period isn't valid | Use `previous-month`, `month-to-date` or `YYYY-MM` |
| 404 | `no-data` | No export files for that month yet | The Cost Management export's run history |
| 422 | `recipients` | No recipient in the allowed domains | `REPORT_RECIPIENTS`, `REPORT_ALLOWED_DOMAIN(S)` |
| 409 | `not-reconciled` | The statement doesn't reconcile, and sending is switched off for that case | The workbook's checks; `REPORT_SEND_WHEN_NOT_RECONCILED` |
| 503 | `email-not-configured` | Email settings missing | `SMTP_*`, `REPORT_SENDER`; meanwhile download `/api/report?format=xlsx` |
| 502 | `mail-server` | The mail server refused | `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, the mail route |
| 500 | `configuration` | A setting is missing or invalid, or the rules can't be loaded | The setting named in `error` |
| 500 | `storage-not-found` | The export container doesn't exist | `EXPORTS_ACCOUNT_URL`, `EXPORTS_CONTAINER` |
| 500 | `storage-access` | Access refused (HTTP 403) | The app identity's Storage Blob Data Reader role; the storage firewall |
| 500 | `identity` | The managed identity couldn't sign in | Settings > Identity (system-assigned: On) |
| 503 | `storage-network` | The storage account can't be reached | VNet integration; the storage private endpoint and DNS |
| 503 | `export-changing` | An export file changed while being read | The export is running: retry in a few minutes |
| 500 | `export-file` | An export file can't be read | The export's format (CSV or Parquet, FOCUS); run it again |
| 502 | `storage` | Another error from Azure Storage | The status and code in `error` |
| 500 | `unexpected` | Anything else | Application Insights > exceptions (full details) |

## Change things without code (Function App settings; full list in docs/email.md)

| To change | Setting |
|---|---|
| Who receives it | `REPORT_RECIPIENTS` (addresses outside `REPORT_ALLOWED_DOMAINS` are dropped) |
| When it runs | `REPORT_SCHEDULE` (NCRONTAB, UTC), for example `0 0 7 * * 1` for Mondays at 07:00 |
| Which month | `REPORT_PERIOD`: `previous-month` or `month-to-date` (use `month-to-date` during the POC) |
| The mail server | `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD` (Key Vault references) |
| Sender, copies, replies | `REPORT_SENDER`, `REPORT_SENDER_NAME`, `REPORT_CC`, `REPORT_BCC`, `REPORT_REPLY_TO` |
| Subject and wording | `REPORT_SUBJECT_TEMPLATE`, `REPORT_INTRO`, `REPORT_FOOTER`, `REPORT_MAX_NOTES` |
| Attachment rules | `REPORT_ATTACH_WORKBOOK`, `REPORT_MAX_ATTACHMENT_MB`, `REPORT_SEND_WHEN_NOT_RECONCILED` |
| Retries and timeouts | `SMTP_RETRIES`, `SMTP_RETRY_DELAY_SECONDS`, `SMTP_TIMEOUT_SECONDS`, `SMTP_EHLO_NAME` |
| Pause the schedule | `AzureWebJobs.scheduled_report.Disabled` = `true` |
| Run now, or test to chosen addresses | `POST /api/send` with the function key; optional body `{"recipients": [...]}` |
| Chargeback rules | `api/rules.json`, through a pull request |

## Measured usage for shared resources

| Shared service | Signal | App setting |
|---|---|---|
| Cosmos DB | Request units per container (Azure Monitor metrics) | `USAGE_COSMOS_ACCOUNT_IDS` |
| AI Search | Queries per index (operation logs in the workspace) | `USAGE_SEARCH_SERVICES` |
| Log Analytics | Billable data per source resource | `USAGE_LAW_RESOURCE_NAME` |

Usage keys (container, index, source resource ID) map to use cases with `usageMapping` in `api/rules.json`
(case-insensitive "contains"; the first match wins, so specific entries go first):

- `acc-cae` and `acc-trc` (containers in database `aip-acc`) go to ACC and its agents; `acc-` to ACC; `tst-` to the
  test use case.
- Foundry's own agent storage (database `enterprise_memory`) has containers named after each **Foundry project's ID**.
  Add one entry per project when a use case is onboarded, for example
  `{"contains": "<project id>", "workloadid": "acc"}`. Until then, that usage is split by the agreed rule and the
  workbook warns with the percentage.

If collection fails, the report still runs, with the agreed rule and a warning.

## Working in the client's VS Code

Open the folder and accept the recommended extensions (`.vscode/extensions.json`). Create a Python 3.11 environment,
`pip install -r api/requirements.txt -r devops/requirements-dev.txt` (use the client's package feed if the public index is blocked), and run
the tests from the Testing panel. GitHub Copilot follows `.github/copilot-instructions.md`. Keep client values
(subscription IDs, recipients, mail server details) out of the repository, and work through pull requests.
