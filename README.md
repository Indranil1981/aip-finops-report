# AI Platform chargeback report (Excel by email)

The AI Platform chargeback report as an Excel workbook, emailed on a schedule or on demand, to configurable
recipients. Built for minimum code: schedules, recipients and email are configuration in an Azure Logic App; the
only code is a small Function App that builds the workbook with the chargeback engine.

- **Workbook sheets:** Summary (key figures, the chargeback statement, a reconciliation check and a chart), By service,
  By agent, By environment, By cost centre, Shared platform, Tag compliance, Notes.
- **Figures:** the same engine as the dashboard: shared platform costs split by the rule in `api/rules.json`; Foundry
  usage charged to its use case through the project tag; the statement reconciles to the export total.

Architecture: [docs/architecture.md](docs/architecture.md) · One-week test plan: [docs/test-plan.md](docs/test-plan.md)
· Production email: [docs/production-email.md](docs/production-email.md)

## Working in the client's VS Code

1. Create the repository in the client's Azure DevOps project and add these files (the transfer route the client allows).
2. Open the folder in VS Code and accept the recommended extensions (`.vscode/extensions.json`): Python, Azure
   Functions, Azure Resources, PowerShell, and GitHub Copilot.
3. Create a Python 3.11 environment and install the packages:
   `python -m venv .venv`, activate it, then `pip install -r api/requirements.txt openpyxl`.
   If the client's network blocks the public package index, point pip at the client's package feed.
4. Run the tests from VS Code's **Testing** panel (already configured in `.vscode/settings.json`), or with
   `python -m unittest discover -s tests -v`.
5. **GitHub Copilot reads `.github/copilot-instructions.md` automatically**: the project's rules (tags, chargeback
   rules only in `rules.json`, no secrets, no `terraform apply`) apply to every suggestion and change it makes.
6. Keep client-specific values (subscription IDs, tenant ID, recipients) in files that `.gitignore` excludes, and
   work through pull requests.

## 1. Run locally (no Azure needed)

```powershell
python -m pip install xlsxwriter openpyxl        # openpyxl is only needed for the tests
python -m unittest discover -s tests -v           # 43 tests
python tools/make_sample_export.py --out sample-export --month 2026-11
cd api; python -m report --exports ../sample-export --period 2026-11 --out ../aip-chargeback-2026-11.xlsx; cd ..
```

Open `aip-chargeback-2026-11.xlsx`. The sample data is synthetic.

## 2. Deploy for the test week (DEV)

Prerequisites: Azure CLI (`az login`), the three DEV resource groups tagged (Step 1 of the POC brief), Contributor on
`RG-AZEU-AIP-FINOPS-DEV`, and the right to create role assignments on the export storage account (or ask Infra to run
step 6 of the script). Everything goes into the **DT AI Platform** (DEV) subscription; both scripts default to it.

```powershell
# 1. Report resources, all tagged: export storage + container, runtime storage, Application Insights (on the shared
#    workspace), Function App (Flex Consumption, Python 3.11) and its plan
./scripts/deploy-function.ps1 -NameSuffix <2-6 lowercase letters or digits> `
  -LogAnalyticsWorkspaceId "/subscriptions/<id>/resourceGroups/RG-AZEU-AIP-SHD-DEV/providers/Microsoft.OperationalInsights/workspaces/<workspace>"

# 2. Create the Cost Management export to the storage account and container the script prints, then set its directory:
az functionapp config appsettings set -g RG-AZEU-AIP-FINOPS-DEV -n func-azeu-aip-finops-report-dev-<suffix> --settings EXPORTS_PREFIX=<directory>

# 3. One Logic App per report
Copy-Item logicapp/parameters.monthly-dev.example.json logicapp/parameters.monthly-dev.json   # edit recipients etc.
./scripts/deploy-logicapp.ps1 -FunctionAppName func-azeu-aip-finops-report-dev-<suffix> -ParametersFile logicapp/parameters.monthly-dev.json

# 4. Check every tag in the three DEV groups (read-only; exit code 1 lists problems)
./scripts/check-tags.ps1
```

With sendMode `outlook`, authorise the connection once: Azure portal > API connections >
`<workflow name>-office365` > Edit API connection > Authorize > Save.

## 3. Change things without code

| To change | Edit, then redeploy step 2 (or change it in the portal) |
|---|---|
| Who receives it | `recipients` (addresses outside `allowedDomain` are dropped) |
| When it runs | `recurrence`, for example `{"frequency": "Week", "interval": 1, "schedule": {"weekDays": ["Monday"], "hours": [8], "minutes": [0]}, "timeZone": "GMT Standard Time"}` |
| Which month | `period`: `previous-month`, `month-to-date` or `YYYY-MM` |
| A new report | A new parameter file with a different `workflowName` (see the weekly month-to-date example) |
| Send from a shared mailbox | `sendMode` = `graph`, `senderMailbox` (see docs/production-email.md) |
| Run now | Azure portal > the Logic App > Overview > Run |
| Chargeback rules | `api/rules.json`, through a pull request |

## 4. Test the Function directly

In a browser: `https://<function host>/api/report?period=previous-month&format=xlsx&code=<function key>` downloads the
workbook. Without `format=xlsx` it returns the JSON the Logic App uses.
