# POC test plan (DEV)

Infra creates and owns every resource (the Azure DevOps task, also in `docs/infra-handover.md`). Accenture provides the
code, generates test usage and checks the results with Infra.

## Order of work

| # | Who | What | Done when |
|---|---|---|---|
| 1 | Infra | Groups, tags, shared, test (`tst`) and ACC resources; tag inheritance on | The tag check query returns only the deliberately untagged storage account |
| 2 | Infra | Report resources and settings; the Azure DevOps set-up | The pipeline's first run is green, and `/api/health` answers OK |
| 3 | Infra | The Cost Management export | The first daily files arrive in `exports/aip/focus-daily` |
| 4 | Infra | The email route, once confirmed (`docs/email.md`) | `POST /api/send` answers 200 and the email arrives |
| 5 | Accenture | Two Foundry agents (`cae`, `trc`) in the ACC project; test model calls in both projects; test data in `trc-`, `cae-` and `tst-` containers; searches on `acc-documents` and `tst-documents` | Usage visible in Azure Monitor and the workspace |
| 6 | Accenture with Infra | Wait one to two days, run the report, check it against Cost Management (same scope, month and cost type) | The checks below pass |

During the POC, `REPORT_PERIOD` is `month-to-date`: the previous month has no tagged test usage yet.

## Acceptance checks

| # | Check | Passes when |
|---|---|---|
| 1 | Reconciliation | The Summary sheet says the statement reconciles with the export total, and the Notes sheet's Export check says "Complete": every file and row in the export run's manifest read, the files' total matching |
| 2 | Model cost per use case | Cost analysis on the shared Foundry, grouped by the project tag, matches ACC's and `tst`'s model cost in the report |
| 3 | Per agent | The By agent sheet shows TRC and CAE |
| 4 | Split between use cases | The Shared chargeback sheet shows Method = measured for Cosmos DB and AI Search, with cost divided between ACC and `tst` |
| 5 | Tag compliance | The deliberately untagged storage account appears on the Tag findings sheet, as missing mandatory tags, and the Tag compliance sheet counts it |
| 6 | Recipients | Changing `REPORT_RECIPIENTS` changes who receives the report; an address outside `REPORT_ALLOWED_DOMAIN` is dropped |
| 7 | Failure alert | A forced failure (for example a wrong `SMTP_HOST`, then the timer or `POST /api/send`) emails the report owner |
| 8 | On demand | `POST /api/send` sends the report at once; `/api/report?format=xlsx` downloads it |
