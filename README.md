# AI Platform chargeback report (Excel by email): POC package

An Excel chargeback report for the AI Platform, emailed on a schedule or on demand. It shows each use case's cost:
its direct cost, its model cost through the Foundry project tag, and its share of shared services, split by measured
usage where Azure gives a signal and by an agreed rule otherwise. Every figure reconciles to the Azure bill.

**Who does what:** Infra creates, configures and owns every Azure resource. Accenture provides this package (the code,
the templates, the setup scripts and the test checklist), generates test usage and checks the results.

**Infra starts here: [docs/infra-handover.md](docs/infra-handover.md)**: what to create, why, the names, the settings
and the permissions, in plain words.

## What's in this package

| Folder | What it is |
|---|---|
| `api/` | The report program: an Azure Function (Python 3.11) that reads the daily cost files and builds the Excel |
| `api/rules.json` | Chargeback rules: Foundry project to use case, agents, usage mapping, the shared-cost rule |
| `logicapp/` | The scheduler and email template (Logic App), with example settings files for a monthly and a weekly report |
| `scripts/` | Optional setup scripts Infra can use: `setup-function.ps1`, `setup-logicapp.ps1`, `check-tags.ps1` (read-only) |
| `docs/` | Infra handover, test plan and acceptance checks, architecture, production email |
| `tools/` | `make_package.py` builds the ready-to-publish code package; `make_sample_export.py` makes test data |
| `tests/` | Automated tests (59) |

## Run it locally (no Azure needed)

```powershell
python -m pip install xlsxwriter openpyxl          # openpyxl is only needed for the tests
python -m unittest discover -s tests -v             # 59 tests
python tools/make_sample_export.py --out sample-export --month 2026-11
cd api; python -m report --exports ../sample-export --period 2026-11 --out ../aip-chargeback-2026-11.xlsx; cd ..
```

Open `aip-chargeback-2026-11.xlsx`. The sample data is made up.

To see shared costs split between two use cases by measured usage (sample usage and rules in `tools/samples/`):

```powershell
python tools/make_sample_export.py --out sample2 --month 2026-11 --second-use-case
cd api; python -m report --exports ../sample2 --period 2026-11 --rules ../tools/samples/rules-demo.json `
  --usage ../tools/samples/usage-demo.json --out ../measured-2026-11.xlsx; cd ..
```

## Build the code package for Infra

```powershell
python tools/make_package.py          # writes dist/func-azeu-aip-finops-dev-package.zip
```

Infra publishes that zip to the Function App (the handover document gives the command); `setup-function.ps1` also
does it in one step.

## Change things without code

| To change | Where (update the Logic App afterwards, or change it in the portal) |
|---|---|
| Who receives it | `recipients` (addresses outside `allowedDomain` are dropped) |
| When it runs | `recurrence`, for example weekly on Monday at 08:00 |
| Which month | `period`: `previous-month`, `month-to-date` or `YYYY-MM` |
| A new report | A new settings file with a different `workflowName` (see the weekly example) |
| Send from a shared mailbox | `sendMode` = `graph` and `senderMailbox` (see docs/production-email.md) |
| Run now | Azure portal > the Logic App > Overview > Run |
| Chargeback rules | `api/rules.json`, through a pull request |

## Measured usage for shared resources

| Shared service | Signal | App setting |
|---|---|---|
| Cosmos DB | Request units per container (Azure Monitor metrics) | `USAGE_COSMOS_ACCOUNT_IDS` |
| AI Search | Queries per index (operation logs in the workspace) | `USAGE_SEARCH_SERVICES` |
| Log Analytics | Billable data per source resource | `USAGE_LAW_RESOURCE_NAME` |

Usage keys (container, index, source resource ID) map to use cases with `usageMapping` in `api/rules.json`. TRC's and
CAE's containers (`trc-`, `cae-`) belong to ACC, with each agent shown. If collection fails, the report still runs,
with the agreed rule and a warning.

## Test the Function directly

`https://<function host>/api/report?period=previous-month&format=xlsx&code=<function key>` downloads the workbook.
Without `format=xlsx` it returns the JSON the Logic App uses.

## Working in the client's VS Code

Open the folder and accept the recommended extensions (`.vscode/extensions.json`). Create a Python 3.11 environment,
`pip install -r api/requirements.txt openpyxl` (use the client's package feed if the public index is blocked), and run
the tests from the Testing panel. GitHub Copilot follows `.github/copilot-instructions.md`. Keep client values
(subscription IDs, recipients) in files that `.gitignore` excludes, and work through pull requests.
