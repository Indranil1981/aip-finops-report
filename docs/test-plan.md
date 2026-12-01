# POC test plan (DEV)

Infra creates and owns every resource. Accenture provides the code package, the templates and this checklist, generates
test usage and checks the results. Nothing here is created by Accenture.

## Order of work

| # | Who | What | Done when |
|---|---|---|---|
| 1 | Infra | Groups, tags and the use-case test resources (the Infra task); tag inheritance on | `scripts/check-tags.ps1` reports no problems apart from the deliberately untagged storage account |
| 2 | Infra | Report resources and their settings (`docs/infra-handover.md`); `scripts/setup-function.ps1` can do it | The Function App answers its health check |
| 3 | Infra | The Cost Management export into the export storage account | The first daily files arrive in `exports/aip/focus-daily` |
| 4 | Infra | The monthly report Logic App (`scripts/setup-logicapp.ps1`, sendMode `outlook`); the Office 365 connection signed in by the sending mailbox | A manual run sends the email |
| 5 | Accenture | Test model calls through the ACC project; usage in the `trc-` and `cae-` Cosmos DB containers and in AI Search indexes | Usage visible in Azure Monitor and the workspace |
| 6 | Accenture with Infra | Check the workbook against Cost Management (same scope, month and cost type) | The checks below pass |

## Acceptance checks

| # | Check | Passes when |
|---|---|---|
| 1 | Reconciliation | The Summary sheet says the statement reconciles with the export total |
| 2 | Model cost per use case | Cost analysis on the shared Foundry, filtered by the project tag, matches ACC's model cost in the report |
| 3 | Per agent | The By agent sheet shows TRC and CAE |
| 4 | Measured usage | The Shared chargeback sheet shows Method = measured for Cosmos DB and AI Search, and the share of shared cost allocated by measured usage |
| 5 | Tag compliance | The deliberately untagged storage account appears on the Tag compliance sheet |
| 6 | Recipients | Changing `recipients` in the Logic App changes who receives the report; an address outside `allowedDomain` is dropped |
| 7 | Failure alert | A forced failure (wrong function key) emails the report owner |
| 8 | On demand | Running the Logic App manually sends the report at once |
