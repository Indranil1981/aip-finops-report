# CI/CD in Azure DevOps

The pipeline (`azure-pipelines.yml`) tests, packages and publishes the report automatically. Infra creates the Azure
resources first (`infra-handover.md`); the pipeline then keeps the code in them up to date.

## What runs, and when

| When | What happens |
|---|---|
| A pull request into `main` | **Test and package**: the 88 tests run on Python 3.11 and the code package is built. This needs the build validation policy (step 5): on Azure Repos, pull-request runs come from the branch policy, not from the YAML file. A failing test then blocks the merge |
| A merge into `main` | The same, then **Release to DEV**: after an approval on the `aip-finops-dev` environment, the code is published to `func-azeu-aip-finops-dev` and the pipeline checks it answers (`/api/health`) |


## One-time set-up (Infra)

1. **Service connection** (Project settings > Service connections > New > Azure Resource Manager > Workload identity
   federation): scope `RG-AZEU-AIP-FINOPS-DEV`, role Contributor on that group only. Why: the pipeline publishes the code
   to the Function App, and nothing outside the FinOps group. No secret is stored.
2. **Environment** (Pipelines > Environments > New): name `aip-finops-dev`, with an approval check by Infra or Alex.
   Why: nothing reaches DEV without a person approving it.
3. **Variable group** (Pipelines > Library > + Variable group): name `aip-finops-dev`, with:

| Variable | Value | Why |
|---|---|---|
| `serviceConnection` | The service connection's name | How the pipeline signs in to Azure |
| `subscriptionId` | DT AI Platform subscription ID | Where the resources are |
| `resourceGroup` | `RG-AZEU-AIP-FINOPS-DEV` | The FinOps group |
| `location` | `westeurope` | The region |
| `functionAppName` | `func-azeu-aip-finops-dev` | Where the code is published |

   Allow the pipeline to use the group when asked on the first run.
4. **Pipeline** (Pipelines > New pipeline > Azure Repos Git > `aip-finops-report` > Existing Azure Pipelines YAML file >
   `/azure-pipelines.yml`), then run it once.
5. **Build validation on `main` (needed for pull-request runs):** Repos > Branches > `main` > Branch policies > Build
   validation > + > this pipeline, trigger Automatic, policy Required. Why: Azure Repos ignores the YAML file's pull
   request triggers; this policy is what runs the tests on every pull request and blocks a failing one.

## Settings the pipeline doesn't touch

The report's schedule, recipients and mail server are Function App settings (`REPORT_*`, `SMTP_*`), set by Infra in
the portal. The pipeline publishes only the code, so changing who receives the report or when it runs needs no
pipeline run and no release.

## Later environments

PREPROD and PROD follow the same pattern: copy the `DEV` stage, and give each its own service connection, environment
(with approval) and variable group, pointing at that environment's subscription and resources.
