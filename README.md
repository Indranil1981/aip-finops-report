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
| `api/rules.json` | Chargeback rules: Foundry project to use case (ACC, and the POC's test use case `tst`), agents, usage mapping, the shared-cost rule, the tagging standard's allowed values, open decisions |
| `scripts/` | `setup-function.ps1` (optional script for Infra) and `check-tags.ps1` (read-only tag check) |
| `docs/` | Infra handover, manual setup in the portal, email, CI/CD pipeline, test plan, architecture |
| `tools/` | `make_package.py` builds the code package |
| `tests/` | Automated tests (pytest): unit tests, the full chain on generated data, every scenario combination, the pipeline files. All test data is generated in code (`tests/factories.py`, `tests/conftest.py`) |
| `pyproject.toml`, `uv.lock` | Dependencies, managed with uv: the app's packages, plus the `test` and `dev` groups. `api/requirements.txt` is exported from `uv.lock` (Azure Functions installs only from a requirements file) |
| `devops/pipelines/` | The CI/CD pipelines, in the AI Platform's structure: `finops/` (settings, pull request checks, DEV, QA and PROD releases), `templates/` (test and lint, security scan, build, release stages), `scripts/` (requirements export, security gating, health check) |

## Run it locally (no Azure needed)

With [uv](https://docs.astral.sh/uv/) installed. Behind the company proxy, add `--system-certs` to uv commands (or set
`UV_SYSTEM_CERTS=1` once), so uv trusts the proxy's certificate from the machine's certificate store.

```powershell
uv sync --group test                                  # the locked packages: app, tests and code-quality tools
uv run pytest                                         # the full test suite
uv run ruff check . ; uv run ruff format --check .    # the code checks the pipeline runs
uv run python tests/factories.py --out sample-export --month 2026-11
cd api; uv run python -m report --exports ../sample-export --period 2026-11 --out ../aip-chargeback-2026-11.xlsx; cd ..
```

Open `aip-chargeback-2026-11.xlsx`. The sample data is made up. Nothing here touches Azure or sends email.

To see shared costs split between two use cases by measured usage (the generator also writes demo rules and usage):

```powershell
uv run python tests/factories.py --out sample2 --month 2026-11 --second-use-case
cd api; uv run python -m report --exports ../sample2 --period 2026-11 --rules ../sample2/demo-rules.json `
  --usage ../sample2/demo-usage.json --out ../measured-2026-11.xlsx; cd ..
```

## Test data

All test data is generated in code (`tests/factories.py`); nothing is hard-coded or read from data files. The sample
platform is built from rules: its use cases and agents from `api/rules.json`, resource names from the naming standard,
tags from the tagging standard. Amounts (costs, usage, container volumes) come from a seeded random generator, so
they're realistic and identical on every run. The tests compute their expectations from the generated data (for
example `factories.expected_figures`), so they hold whatever the seed: change `SEED` to try another sample.
`tests/conftest.py` generates every combination of the scenario settings (`factories.SCENARIO_AXES`).

## Changing dependencies

Dependencies live in `pyproject.toml`; `uv.lock` pins every version. After a change:

```bash
uv lock --system-certs                                  # update uv.lock
bash devops/pipelines/scripts/export-requirements.sh    # regenerate api/requirements.txt from it
```

Commit all three files. The pipeline fails if `api/requirements.txt` no longer matches `uv.lock`.

## CI/CD in Azure DevOps

`devops/pipelines/finops/test-finops.yml` runs on every pull request (through the build validation policy on `main`),
and weekly on `main`: the tests with coverage, the code checks (ruff), and GitHub Advanced Security (CodeQL and
dependency scanning) with a gate that fails on open High or Critical dependency vulnerabilities. `devops/pipelines/finops/deploy-finops-dev.yml` runs on every merge into `main`: tests, builds the package and,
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

## One subscription, three environments

DEV, QA and PROD share one subscription, so each environment's Function App reports only its own resources:
`REPORT_ENVIRONMENT` = `dev`, `qa` or `prod` (empty: no filter). A resource's environment is its `environment` tag or,
failing that, its name's suffix (`-dev`, `-qa`, `-prod`, `-prd`; storage accounts and container registries end without
a hyphen, as in `azeuaipfinopsdev`). The rest is left out but counted on the Summary sheet (other environments, and no
environment, whose largest resources are listed in the notes), so the report still reconciles to the export. The file
name and the email subject carry the environment (`aip-chargeback-dev-2026-12.xlsx`, "AI Platform chargeback (DEV)").
Each environment's `USAGE_*` settings point at that environment's shared resources.

## Measured usage for shared resources

| Shared service | Signal | App setting |
|---|---|---|
| Cosmos DB | Billed throughput per database and container (Azure Monitor metrics); request units if unreadable | Found from the tags |
| AI Search | Index size (storage plus vectors) per index; queries per index if sizes are unreadable; else the rule | Found from the tags |
| Log Analytics | Billable data per source resource | `USAGE_LAW_RESOURCE_NAME` |

Foundry's agent service stores each project's threads, agents and run state in Cosmos DB containers named after the
project's internal ID (`<ID>-thread-message-store`, `<ID>-run-state-v1`, …). With `USAGE_FOUNDRY_ACCOUNT_IDS` set, the
report looks up each project's ID (read-only) and maps those containers through `foundryProjects` (project name → use
case), the same mapping as the model cost: a new use case's project needs one readable line, no IDs. Besides a use case,
`foundryProjects` and `usageMapping` accept two targets: `shared` (split among use cases by the agreed rule, by design,
without a warning; used for the platform's shared project, `proj-azeu-aip-shd-dev`) and `platform` (kept by the
platform). The Shared chargeback sheet shows each resource's parts, for example "measured 34.6%, shared by design 65.4%".

Cosmos DB is split by **billed throughput**, because the account is billed for the throughput each container reserves,
used or not (storage and backup are a negligible part of its cost). For each database and container, the report sums
the hourly `ProvisionedThroughput` (the RU/s billed in each hour: manual containers at the RU/s set, autoscale ones at the
highest RU/s scaled to, never below 10% of their maximum) and weights autoscale containers by 1.5, the autoscale rate;
if that can't be read, it falls back to request units consumed, with a note. Usage is read per database and container
(`<database>/<container>`, all of them: Azure Monitor returns only 10 series by default, so the query asks for every
one). Containers named after a Foundry project ID that matches no project in the declared account are called out as
orphaned agent storage, with their cost. Each key is attributed by the first rule that applies
(tagging standard, section 4.13): a container named after a Foundry project's ID → that project in `foundryProjects`;
an explicit `usageMapping` line (exceptions, agent splits); a database `aip-<workloadid>` → that use case; a container
`<workloadid>-<purpose>` → that use case; a container `shared-<purpose>` → shared by design. The use case rules apply
only to use cases the report knows (with cost, or in the rules), so a container such as `app-logs` isn't guessed.

**The report decides from conditions, on every run, not from switches.** The shared resources it measures are those
tagged `workloadid = platform-shared` and `chargebackmodel = shared-consumption` in its environment (the `USAGE_*`
lists are optional overrides), so a new shared resource, correctly tagged, is measured from the next report. Each one
uses the best basis available, and each fallback is noted with its reason:

| Service | Basis, in order of preference |
|---|---|
| Cosmos DB | Billed throughput (needs Monitoring Reader); else request units consumed |
| AI Search | Index size (needs Search Service Contributor on the service and a private route); else queries per index (needs its logs in the workspace); else the agreed rule |
| Foundry agent storage | Resolved to the project through the shared Foundry account found from the tags |

Indexes, containers or projects not named by the tagging standard (section 4.13) are called out; their share is split by
the agreed rule. `sharedByDesign` (`api/rules.json`) remains for a shared resource that should be split by the rule on
purpose; it's empty today.

### Call-outs: tags and policy

The report calls out, and never fixes, anything wrong in the tags or worth knowing about the policy. The Notes sheet
lists it in sections: **Warnings** (data and collection), **Tag findings**, **Policy**, **Open decisions** and **Not
checked by this report**; the email counts them.

- **Tag findings** are checked against the AI Platform Resource Tagging Standard, whose allowed values `tagStandard` in
  `api/rules.json` carries, with the standard's section numbers: values outside the lists (including environments such
  as `qa`, which the standard doesn't list), upper-case values, unregistered use cases and agents, platform resources
  without the platform cost centre (5.1), tags that contradict each other (`sharedresource`, `chargebackmodel` on a use
  case, an environment tag against the name), a missing, malformed or past `expirydate`, and `owner` or `managedby` in
  the wrong form. Resources without an environment whose parent or resource group points to this report's environment
  are named. Update `tagStandard` when the standard changes.
- **Policy** shows the effect of the rules: what each use case pays through the agreed rule for shared resources where
  it has no measured usage, and cost charged to no one (unattributed, or with no environment).
- **Open decisions** come from `openDecisions` in `api/rules.json` (decision and owner), reviewed like any rule change.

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

Open the folder and accept the recommended extensions (`.vscode/extensions.json`). Run `uv sync --group test
--system-certs` (it creates `.venv` with Python 3.11), select `.venv` as the interpreter, and run the tests from the
Testing panel (pytest). Optionally, `uv run pre-commit install` runs the code checks on every commit. GitHub Copilot follows `.github/copilot-instructions.md`. Keep client values
(subscription IDs, recipients, mail server details) out of the repository, and work through pull requests.
