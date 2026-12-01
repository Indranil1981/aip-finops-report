# Infra handover: what to create for the FinOps report POC, and why

Infra creates, configures and owns everything below. Accenture provides this package and checks the results.
Names follow Microsoft's Cloud Adoption Framework (CAF) abbreviations, in Infineum's order: region, platform, area,
environment. Every resource carries the FinOps group's tags from the Infra task, plus `sharedresource = false`.

## 1. How the report works

1. Each day, Azure writes the month's costs so far, with their tags, to a file (Cost Management export).
2. The files are kept in a storage account.
3. The report builder (Function App) reads them and makes the Excel.
4. The scheduler (Logic App) runs it each month, or on request, and emails it.

## 2. Resources to create, in RG-AZEU-AIP-FINOPS-DEV

| Step | Azure resource | Name | Why it's needed | Settings |
|---|---|---|---|---|
| 1 | Cost Management export | `aip-focus-daily` | The report's input: daily cost data with tags | Cost and usage details (FOCUS); daily; month to date; DT AI Platform subscription; into `stazeuaipfinopsdev`, container `exports`, folder `aip/focus-daily`; Parquet |
| 2 | Storage account | `stazeuaipfinopsdev` | Keeps the daily cost files | Standard, locally redundant; container `exports`; no public access |
| 3 | Function App | `func-azeu-aip-finops-dev` | Builds the Excel from the cost files | Flex Consumption (pay only when it runs); Python 3.11; system-assigned managed identity on |
| 3 | Storage account (for the Function App) | `stazeuaipfinopsfuncdev` | The Function App needs its own storage to run | Standard, locally redundant |
| 4 | Logic App | `logic-azeu-aip-finops-monthly-dev` | Runs the report and emails it | From `logicapp/workflow.template.json` |
| 4 | Office 365 connection | `logic-azeu-aip-finops-monthly-dev-office365` | Lets the Logic App send email from a mailbox | Created by the template; signed in once by the sending mailbox |
| All | Application Insights | `appi-azeu-aip-finops-dev` | A log of every run, to find problems | Connected to `LAW-AZEU-AIP-SHD-DEV` |
| All | Action group | `ag-azeu-aip-finops-monthly-dev` | Who is told when a run fails | Created by the template; email to `alertEmail` |
| All | Alert rule | `logic-azeu-aip-finops-monthly-dev-failed-runs` | Raises the alert when a run fails | Created by the template |

Optional weekly report: a second Logic App from the same template (`logic-azeu-aip-finops-weekly-dev`), with its own
connection, action group and alert, named the same way.

## 3. Permissions and settings

| For | Role or setting | Where | Why |
|---|---|---|---|
| Function App's managed identity | Storage Blob Data Reader | Container `exports` in `stazeuaipfinopsdev` | Read the daily cost files |
| Function App's managed identity | Monitoring Reader | `RG-AZEU-AIP-SHD-DEV` | Read Cosmos DB usage per container |
| Function App's managed identity | Log Analytics Reader | `LAW-AZEU-AIP-SHD-DEV` | Read AI Search queries and log volume per source |
| AI Search `srch-azeu-aip-shd-aif-dev` | Diagnostic setting: send operation logs | To `LAW-AZEU-AIP-SHD-DEV` | Shows which use case's index each search used |
| DT AI Platform subscription | Tag inheritance (Cost Management settings) | Subscription | A resource missing a tag still reaches the right use case |
| POC team `AIP_SHARED_CONTRIBUTOR_DEV` | Reader | `RG-AZEU-AIP-FINOPS-DEV` | Check the report's runs and outputs |
| POC team `AIP_SHARED_CONTRIBUTOR_DEV` | Cost Management Reader | Subscription | Compare the report with Cost Management |
| POC team `AIP_ACC_CONTRIBUTOR_DEV` | Foundry User | ACC project | Run test model calls |

## 4. Function App settings

| Setting | Value | Why |
|---|---|---|
| `EXPORTS_ACCOUNT_URL` | `https://stazeuaipfinopsdev.blob.core.windows.net` | Where the cost files are |
| `EXPORTS_CONTAINER` | `exports` | The container the export writes to |
| `EXPORTS_PREFIX` | `aip/focus-daily` | The export's folder |
| `AIP_SUBSCRIPTION_IDS` | DT AI Platform subscription ID | Limits the report to this subscription |
| `USAGE_COSMOS_ACCOUNT_IDS` | Resource ID of `cosmos-azeu-aip-shd-aif-dev` | Measure Cosmos DB usage per container |
| `USAGE_SEARCH_SERVICES` | `srch-azeu-aip-shd-aif-dev` | Measure AI Search queries per index |
| `USAGE_LAW_WORKSPACE_ID` | Workspace ID (a GUID) of `LAW-AZEU-AIP-SHD-DEV` | Where the AI Search and other logs are |
| `USAGE_LAW_RESOURCE_NAME` | `LAW-AZEU-AIP-SHD-DEV` | Measure log volume per source |

## 5. Logic App settings (from `logicapp/parameters.monthly-dev.example.json`)

| Setting | Value for the POC | Why |
|---|---|---|
| `workflowName` | `logic-azeu-aip-finops-monthly-dev` | The Logic App's name; the connection, action group and alert are named from it |
| `recurrence` | Monthly, on the 2nd at 07:00 UK time | When the report runs |
| `functionUrl` | `https://func-azeu-aip-finops-dev.azurewebsites.net` | The report builder |
| `functionKey` | The Function App's key, given during set-up | Never stored in a file |
| `period` | `previous-month` | Which month the report covers |
| `recipients` | The agreed Infineum addresses | Who receives it |
| `allowedDomain` | `infineum.com` | Addresses outside it are dropped |
| `sendMode` | `outlook` for the test | Send through the Office 365 connection |
| `alertEmail` | The report owner | Who is told when a run fails |
| `tags` | The FinOps group's tags | As every resource |

## 6. Two ways to create it

**With the scripts (PowerShell 7 and the Azure CLI, signed in to the DT AI Platform subscription):**

```powershell
./scripts/setup-function.ps1 -LogAnalyticsWorkspaceId "<resource ID of LAW-AZEU-AIP-SHD-DEV>" `
  -UsageCosmosAccountIds "<resource ID of cosmos-azeu-aip-shd-aif-dev>" -UsageSearchServices "srch-azeu-aip-shd-aif-dev" `
  -UsageLawWorkspaceId "<workspace ID of LAW-AZEU-AIP-SHD-DEV>"
# Then create the Cost Management export (section 2, step 1), and:
./scripts/setup-logicapp.ps1 -FunctionAppName func-azeu-aip-finops-dev -ParametersFile logicapp/parameters.monthly-dev.json
./scripts/check-tags.ps1     # read-only tag check
```

The first script creates the storage accounts, Application Insights and the Function App, switches on its managed
identity, assigns Storage Blob Data Reader, sets the app settings and publishes the code. It prints the two read
roles for measured usage, if they still need assigning.

**In the portal or with Terraform:** create the resources in sections 2 to 5 as listed, then publish the code package
from Accenture (`dist/func-azeu-aip-finops-dev-package.zip`):

```powershell
az functionapp deployment source config-zip -g RG-AZEU-AIP-FINOPS-DEV -n func-azeu-aip-finops-dev `
  --src func-azeu-aip-finops-dev-package.zip --build-remote true
```

After creating the Logic App, sign in the Office 365 connection once: Azure portal > API connections >
`logic-azeu-aip-finops-monthly-dev-office365` > Edit API connection > Authorize > Save.

## 7. Email: to agree before set-up

1. Which mailbox sends the report? (Test: a named person's mailbox. Later: a shared mailbox.)
2. Is the Office 365 connector allowed in Logic Apps?
3. Is there already an approved way for applications to send email?
4. Can Exchange admins give the report's own login access to one mailbox only? (Needed for `sendMode` = `graph`.)
5. Who receives the report? (Infineum addresses only.)
6. Any rules for emailing files with cost data?

## 8. When it's done

Run the acceptance checks in [test-plan.md](test-plan.md). Accenture checks the figures with you against Cost
Management.
