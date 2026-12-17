# AI Platform chargeback report (Excel by email): POC package

An Excel chargeback report for the AI Platform, built and emailed by **one Azure Function App**, on a schedule or on
demand. It shows each use case's cost: its direct cost, its model cost through the Foundry project tag, and its share
of shared services, charged by measured usage only: each use case pays its share of what it uses, and nothing for what
it doesn't. What can't be measured is kept by the platform, with the reason; usage that can't be attributed awaits
mapping. Every figure reconciles to the Azure bill.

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
| `api/rules.json` | Chargeback rules: Foundry project to use case, agents, usage mapping, the tagging standard's allowed values |
| `scripts/` | `setup-function.ps1` (optional script for Infra) and `check-tags.ps1` (read-only tag check) |
| `docs/` | Infra handover, manual setup in the portal, email, CI/CD pipeline, test plan, architecture |
| `tools/` | `make_package.py` builds the code package |
| `tests/` | Automated tests (pytest): unit tests, the full chain on generated data, every scenario combination, the pipeline files. All test data is generated in code (`tests/factories.py`, `tests/conftest.py`) |
| `pyproject.toml`, `uv.lock` | Dependencies, managed with uv: the app's packages, plus the `test` and `dev` groups. `api/requirements.txt` is exported from `uv.lock` (Azure Functions installs only from a requirements file) |
| `devops/pipelines/` | The CI/CD pipelines, in the AI Platform's structure: `finops/` (settings, pull request checks, DEV, QA and PROD releases), `templates/` (static analysis, tests, security scan, build, release stages), `scripts/` (requirements export, security gating, health check) |

## Run it locally (no Azure needed)

With [uv](https://docs.astral.sh/uv/) installed. Behind the company proxy, add `--system-certs` to uv commands (or set
`UV_SYSTEM_CERTS=1` once), so uv trusts the proxy's certificate from the machine's certificate store.

```powershell
uv sync --group test                                  # the locked packages: app, tests and code-quality tools
uv run pytest                                         # the full test suite
uv run pre-commit run --all-files                     # the code checks the pipeline runs (Static Analysis)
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

`devops/pipelines/finops/test-finops.yml` runs on every pull request (through the build validation policy on `main`):
the static analysis (the pre-commit hooks, ruff included) and the tests with coverage.
`devops/pipelines/finops/cve-scan-finops.yml` is a separate weekly scan of `main` for new CVE findings: GitHub Advanced
Security (CodeQL and dependency scanning) with a gate that fails on open High or Critical dependency vulnerabilities.
`devops/pipelines/finops/deploy-finops-dev.yml` runs on every merge into `main`: static analysis and
tests, builds the package once, and releases that same package to DEV, then QA, then PROD, each after its
environment's approval, checking each Function App answers. QA, PROD and the security gate in this pipeline switch on
in `finops-config.yml` (see `docs/pipeline.md`). To test a branch in DEV before it's merged, run the pipeline by hand on that branch
and tick **Release this branch to DEV**; QA and PROD never release from a branch. The tests run on a Microsoft-hosted agent (`ubuntu-latest`); the build and release stages run on the self-hosted pool inside the network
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
| Subject and wording | `REPORT_SUBJECT_TEMPLATE`, `REPORT_GREETING`, `REPORT_INTRO`, `REPORT_SIGN_OFF`, `REPORT_FOOTER`, `REPORT_MAX_NOTES` |
| Attachment rules | `REPORT_ATTACH_WORKBOOK`, `REPORT_MAX_ATTACHMENT_MB`, `REPORT_SEND_WHEN_NOT_RECONCILED` |
| Retries and timeouts | `SMTP_RETRIES`, `SMTP_RETRY_DELAY_SECONDS`, `SMTP_TIMEOUT_SECONDS`, `SMTP_EHLO_NAME` |
| Pause the schedule | `AzureWebJobs.scheduled_report.Disabled` = `true` |
| Run now, or test to chosen addresses | `POST /api/send` with the function key; optional body `{"recipients": [...]}` |
| Chargeback rules | `api/rules.json`, through a pull request |

## One subscription, three environments

DEV, QA and PROD share one subscription, so each environment's Function App reports only its own resources:
`REPORT_ENVIRONMENT` = `dev`, `qa` or `prod` (empty: no filter). The environments are divided by resource group, so a
resource's environment is its **resource group's** (`RG-AZEU-AIP-ACC-DEV`, and Azure's managed groups such as
`me_aca-azeu-aip-shd-dev_…`); only when the group names none, its `environment` tag, then its name's suffix (`-dev`,
`-qa`, `-prod`, `-prd`; storage accounts and container registries end without a hyphen, as in `azeuaipfinopsdev`). An
`environment` tag that contradicts the resource group is called out on Tag compliance, and the resource counts as the
group's environment. Each environment's report calls out only its own resources: QA and PROD are not mentioned in the
DEV report. The rest is left out but counted on the Summary sheet (other environments, and no
environment, whose largest resources are listed in the notes), so the report still reconciles to the export. The file
name and the email subject carry the environment (`aip-chargeback-dev-2026-12.xlsx`, "AI Platform chargeback (DEV)").
Each environment's `USAGE_*` settings point at that environment's shared resources.

## One rounding, every sheet the same

Every figure the workbook shows in more than one place is the same to the cent. Amounts are rounded once, against the
figure they belong to, and every other sheet that shows the same money splits those rounded figures instead of
rounding again: a use case's direct cost against its statement figure, a shared resource's parts against its Shared
chargeback figures, the Foundry sheet against the Resources rows. `tests/consistency.py` lists every cross-check
(the Summary, the reconciliation, Resources, Shared chargeback, Awaiting mapping, Foundry, the breakdowns and the Export
check), and `tests/test_consistency.py` runs it on sample and randomised exports as LibreOffice recalculates them.

## Resource types in the FOCUS export

Microsoft's FOCUS export puts a display name in `ResourceType` ("Azure Cosmos DB account") and the Azure Resource
Manager type code in `x_ResourceType` (`microsoft.documentdb/databaseaccounts`). The report's rules (Foundry, container
apps, private endpoints, the shared resources it measures) use the code, so it reads `x_ResourceType`; without it, the
type comes from the `ResourceId`, and only then from `ResourceType`. Foundry's project-level rows are named
`resource@project@…`: the project comes from Foundry's `project` tag or, without it, from that name.

## The report matches the Cost Management export, and shows it

The report reads the newest run of the FOCUS export for the month and accounts for every row and cost in its files:
the month's rows (the report), rows of other months, rows of other subscriptions (`AIP_SUBSCRIPTION_IDS`) and rows with
no charge period add up to the files' total, to the cent. A cost that isn't a number is counted and named, never
dropped silently. Cost Management writes a `manifest.json` with every export run, listing its files and the rows in each:
the report checks that it read every file listed and exactly that number of rows. The Notes sheet's **Export check**
line says whether the read was complete, and gives the files' total in both cost columns: `EffectiveCost` (amortised,
used by the report) and `BilledCost` (the portal's "Actual cost" view). If the run wasn't read completely, or a cost
couldn't be read, the email shows **Doesn't match the Azure bill** with the reason, and
`REPORT_SEND_WHEN_NOT_RECONCILED = false` stops the send. The Summary states the dates covered, so a comparison with
Cost analysis can use exactly the same days.

Beside the statement, the Summary's **Reconciliation** table shows the whole chain, each step a formula: the export
file's total; less rows of other months, other subscriptions and with no charge period; the month in the export; less
other environments and cost with no environment; this report; and its parts (charged to use cases, kept by the platform
as platform cost or as unmeasured shared cost, awaiting mapping, unattributed). Two checks say Yes when the parts add up
to this report and this report equals the statement's total. Every line adds up to the cent: a rounding cent between
the file's total and the month is carried by the largest part left out, so the report's own figures stay as shown.

Only the AI Platform's subscription is reported: `AIP_SUBSCRIPTION_IDS` (required, on each Function App) names it, and
any other subscription's cost in the export is left out and shown. The **Export check** sheet is the evidence for the
export total: the run folder read and the manifest result; each file of the run with when it was written, its rows
read, the rows the manifest lists, and its EffectiveCost and BilledCost; the month's cost by subscription, each marked
in this report or not;
and each day of the month by environment (Every environment, DEV, QA, PROD, Other or none, with this report's
environment named), every table adding up by formula to the Summary's reconciliation. `docs/verify-export-total.md`
explains how to check these figures independently: against the downloaded files (a PowerShell script), and against
Cost analysis, day by day and environment by environment.

## How shared cost is charged: measured usage only

**Each consumer (every use case, FinOps included, and the platform itself) pays its measured share of a shared
resource, and nothing for a shared resource it doesn't use.** There's no proportional or fixed rule. For each shared
resource (tagged `workloadid = platform-shared` and `chargebackmodel = shared-consumption`):

| Shared resource | Basis | If the basis isn't available |
|---|---|---|
| Cosmos DB | Billed throughput per database and container (Azure Monitor); request units consumed if unreadable | Kept by the platform, with the reason |
| Log Analytics | Billable data per source resource; each source resource's own `workloadid` tag decides who pays (FinOps pays exactly its own logs) | Kept by the platform, with the reason |
| AI Search | Index size per index; queries per index if sizes are unreadable | Kept by the platform, with the reason |
| Foundry (shared account) | Model usage per project: Foundry tags each model charge with its `project`, and the project's own `workloadid` tag names the use case (charged directly, Summary) | Usage without a project (Marketplace and other partner models) is kept by the platform; a project without a use case's `workloadid` awaits mapping and is called out |
| Private endpoints | **Follow the resource they serve**: `pe-<resource>` (or `pe-<resource>-<subresource>`) is split exactly like that resource | A name that points to no resource awaits mapping |
| Container Apps load balancer and environment | **Follow the apps**: split by each consumer's share of the container apps' cost in the report | Kept by the platform if no apps' cost is recorded |
| Shared MCP server, container registry, Key Vault, shared storage, anything else | No usage per consumer is recorded | Kept by the platform, with the reason (Basis column) |

Within a measured resource, the platform's own usage and usage shared by design (`shared-<purpose>` containers) are
**kept by the platform**; usage that matches no one **awaits mapping**.

### Foundry: one shared resource, one project per use case, each project tagged

There is one shared Foundry resource (`AIF-AZEU-AIP-SHD-DEV`), with one project per use case. **Each project carries its
use case's tags**, like every resource: `workloadid` = the use case (never `platform-shared`: a project always belongs to
one use case), and `agentid` for an agent's project. Microsoft's Foundry automatically tags each model charge with the
`project` that made it (models sold by Azure, including Azure OpenAI; not Marketplace or other partner models), and with
`agent.name` for agent calls from November 2026. On each run the report reads the projects and their tags from Azure
(read-only, the same lookup that matches agent storage to projects), so a charge goes: its `project` tag → that
project's own `workloadid` → the use case, whatever tags the Foundry resource itself carries. **Nothing is kept by hand:**
a new project, use case or environment needs only the project's tags. A project without a use case's `workloadid` (none,
or `platform-shared`) is called out on Tag compliance, and its model cost and agent storage await mapping until it's
tagged; if the projects can't be read in a month, that's said instead, and no project is blamed.

**Three kinds of cost that no use case pays, each shown separately:**

| Category | Meaning | Where it's shown |
|---|---|---|
| Kept by the platform | Platform cost (`platform-baseline`), and shared cost whose usage per consumer isn't recorded, each with the reason | Summary; Shared platform; Shared chargeback (Basis column) |
| Awaiting mapping | Usage exists but can't be attributed yet, because names don't follow the standard or aren't mapped in `rules.json` | Its own sheet, with the items, the reason and the fix; one line in the Summary |
| Unattributed | Resources without a valid `workloadid` tag | Tag compliance |

### Naming, so usage can be attributed

From the AI Platform Resource Tagging Standard, **section 5.2 (things that can't carry tags)**:

- **AI Search indexes**: names start with `<workloadid>-` (for example `acc-tender-documents`). An index that doesn't
  (such as Foundry's `ks-file-52-index`) awaits mapping until it's renamed or mapped in `usageMapping`.
- **Blob containers and Data Lake folders**: names start with the workloadid.
- **Foundry**: one project per use case (or per agent), each tagged with its `workloadid` (and `agentid`): see above.

Cosmos DB naming convention (this README; it isn't in the standard document): a database `aip-<workloadid>` belongs to
that use case; in a shared database, a container `<workloadid>-<purpose>` belongs to that use case and `shared-<purpose>`
is shared by design. Each usage key is attributed by the first rule that applies: a container named after a Foundry
project's ID → that project's own `workloadid`; an explicit `usageMapping` line (exceptions, agent splits); a source
resource ID → that resource's own `workloadid`; the database or container name rules above. The use-case rules apply
only to use cases the report knows (with cost, or in the rules), so a container such as `app-logs` isn't guessed.

Foundry's agent service stores each project's threads, agents and run state in Cosmos DB containers named after the
project's internal ID (`<ID>-thread-message-store`, `<ID>-run-state-v1`, …). With `USAGE_FOUNDRY_ACCOUNT_IDS` set, the
report looks up each project's ID and tags (read-only), and those containers go to the project's own `workloadid`, as
its model cost does. Containers named after a project ID that matches no project in the declared account are orphaned agent
storage: they await mapping, with their share.

Cosmos DB is split by **billed throughput**, because the account is billed for the throughput each container reserves,
used or not. For each database and container, the report sums the hourly `ProvisionedThroughput` (manual containers at
the RU/s set, autoscale ones at the highest RU/s scaled to, never below 10% of their maximum) and weights autoscale
containers by 1.5, the autoscale rate; if that can't be read, it falls back to request units consumed, with a note.

`usageMapping` in `api/rules.json` maps usage keys (container, index, source resource ID) to use cases and agents
(case-insensitive "contains"; the first match wins, so specific entries go first). Map an index or container there only
as an exception; the lasting fix is the name.

**The report decides from conditions, on every run, not from switches.** A new shared resource, correctly tagged, is
measured from the next report, with the best basis available; each fallback is noted with its reason. If usage
collection fails, the report still runs: the platform keeps the cost that needs usage that month, and the email says
so in one line.

### What the workbook shows

Summary (statement, key figures, chart, reconciliation), **Resources** (every resource of the report from the export,
one row per part where a resource is shared by parts: Foundry projects, Cosmos DB containers, AI Search indexes, Log
Analytics sources; its readable resource type and service, resource group, subscription, workloadid tag, who it's
charged to, the first and last day with cost (the first and last day the export has a cost row for it, never assumed;
a last day before the report's, highlighted, means it stopped costing then, for example deleted), the
sheet that shows the same cost from another angle, charged to use cases, kept by the platform, awaiting mapping,
unattributed, and its resource ID; checks by formula that each column is the Summary's figure, and that the rows marked
Shared chargeback and Foundry are those sheets' totals), By service, By agent, By environment, By cost centre, Shared
platform,
**Foundry** (every Foundry resource and project: who pays and how),
Shared chargeback (charged by usage and kept by the platform, each resource with its basis or reason), **Awaiting
mapping** (its own sheet), **Tag compliance** (the findings against the tagging standard, one row per kind of finding:
the tag, the value found, what the standard expects, what to do, the section, how many resources and the cost),
**Tag findings** (one row per resource and finding, with filters) and **Notes**:
the data source, **"Where the cost went"** as a table and a chart, then only **Warnings** (data and collection) and
**Policy** (what the platform keeps, what awaits mapping, what's charged to no one).

### The email

For business stakeholders: one page, plain words, each figure once. It opens with "Dear all," and a line saying the
workbook is attached, and closes with "Thanks and Regards, DT AI Platform Team" (`REPORT_GREETING`, `REPORT_SIGN_OFF`).
Between them: a header with the month and **Matches the Azure bill** (green, or red if the figures don't); four headline
figures (total cost, charged to use cases, held by the platform, not yet assigned); then two columns: **cost by use
case** beside **daily cost** (a column chart and the daily average), and **what the money is spent on** (the top three
services, in plain words such as "AI models") beside **points to note** (at most three, in plain words: figures that
don't match the bill or usage that couldn't be measured first, then cost not yet assigned or without an environment when
it's 2% or more). No resource, tag or sheet names: every detail is in the attached workbook. The charts are tables of
coloured cells, with no images; a plain-text version carries the same content.

### Call-outs: tags and policy

The report calls out, and never fixes, anything wrong in the tags. The findings (Tag compliance by kind, Tag findings
by resource; missing mandatory tags are one of them) are checked
against the tagging standard, whose allowed values `tagStandard` in `api/rules.json` carries, with the standard's
section numbers: values outside the lists (including environments such as `qa`), upper-case values, unregistered use
cases and agents, platform resources without the platform cost centre (5.1), tags that contradict each other, a missing,
malformed or past `expirydate`, `owner` or `managedby` in the wrong form, a use case with more than one cost centre,
partly tagged resources (with the dates), and use cases charged only through usage. Resources without an environment
whose parent or resource group points to this report's environment are named. Update `tagStandard` when the standard
changes. Decisions are tracked in the FinOps decision log, not in the report.

### Definitions

- **Direct cost**: cost of resources tagged with the use case's workloadid, plus model usage on the shared Foundry
  resource carrying the use case's project tag.
- **Shared pool**: cost of platform-shared resources tagged `chargebackmodel = shared-consumption`; charged to use cases by
  measured usage, kept by the platform where usage per consumer isn't recorded, or awaiting mapping.
- **Platform baseline**: cost of platform-shared resources tagged `chargebackmodel = platform-baseline`, kept by the platform.
- **Unattributed**: cost of resources without a valid workloadid tag (see Tag compliance).
- **Foundry attribution**: Foundry tags model usage with `project` (and `agent.name` for agent requests, from November
  2026) for models sold by Azure, including Azure OpenAI. The project tag is a preview feature; partner models aren't
  attributed to projects and are kept by the platform.
- **Tagging standard**: AI Platform Resource Tagging Standard v1.0 (wiki 8.1).
- **Rounding**: amounts are rounded to the cent. Every total is the sum of the amounts shown, and each amount is within a
  cent of its exact value (largest-remainder rounding).

### Not checked by this report

- Tags on resource groups, and whether they reach the resources: the export carries each resource's own tags only.
- Resources with no cost in the period: they aren't in the export.
- Tags as they are today: the report uses each day's tags, as the export records them.
- Use cases' cost-centre codes against the use-case register: the codes aren't in rules.json.
- Who uses a shared resource where usage isn't measured: that cost is kept by the platform, with the reason.
- Costs outside this subscription's Cost Management export.

## Working in the client's VS Code

Open the folder and accept the recommended extensions (`.vscode/extensions.json`). Run `uv sync --group test
--system-certs` (it creates `.venv` with Python 3.11), select `.venv` as the interpreter, and run the tests from the
Testing panel (pytest). `uv run pre-commit run --all-files` runs the pipeline's code checks; `uv run pre-commit
install` runs them on every commit. GitHub Copilot follows `.github/copilot-instructions.md`. Keep client values
(subscription IDs, recipients, mail server details) out of the repository, and work through pull requests.
