# Manual setup in the Azure portal: step by step

> **Source of truth:** Azure DevOps task **636**, *Create and tag the DEV resources for the shared-Foundry FinOps POC*. If this page and the task differ, the task wins. One correction to the task: it gives both FinOps storage accounts the name `azeuaipfinopsdev`; storage names are globally unique, so the Function App's storage is `azeuaipfinopsfuncdev` here.

For Infra, creating the FinOps report's resources by hand in the portal. The order matters: some steps need
something from an earlier one. Every resource gets the FinOps group's tags from the Infra task, plus
`sharedresource = false`. Region: West Europe. Subscription: DT AI Platform.

The use-case test estate (Foundry project, model, Cosmos DB containers, agents) is covered by the Infra task, not here.

## Prerequisite: resource layout and tags

The POC's test use case (`tst`: a Foundry project, a Cosmos DB container and an AI Search index) is described in
[infra-handover.md](infra-handover.md), section 2a.

The report charges each cost by its **tags**, not by its resource group. Groups still matter: tag inheritance copies
a group's tags onto the cost of resources missing them. A resource's own tag always wins.

| Resource group | What goes there | Charged |
|---|---|---|
| `RG-AZEU-AIP-SHD-DEV` | Shared Foundry (one project per use case), Cosmos DB, AI Search, storage, Log Analytics, Application Insights if shared, Container Apps environment, platform MCP server, Key Vault, Container Registry, API Management | Split between use cases (`shared-consumption`) or kept by the platform (`platform-baseline`); Foundry projects to their use case |
| `RG-AZEU-AIP-ACC-DEV` | TRC and CAE agent apps (`agentid` trc, cae), ACC's own MCP server, identities, Application Insights if per use case | Directly to ACC (`workloadid = acc`) |
| `RG-AZEU-AIP-FINOPS-DEV` | The report's resources (below) | FinOps |

- Shared resources: `workloadid = platform-shared`, `sharedresource = true`, and `chargebackmodel` (Key Vault, Container
  Registry and API Management: `platform-baseline`; all others: `shared-consumption`). The ACC Foundry project:
  `workloadid = acc`, `sharedresource = false`.
- One Foundry project per use case (ACC: `PROJ-AZEU-AIP-ACC-DEV`), using models sold by Azure; agree new project names
  with Accenture so `rules.json` maps them.
- Containers and indexes in shared Cosmos DB, AI Search and storage start with their owner's prefix (`trc-`, `cae-`,
  `acc-`), so usage maps to the right use case.
- Existing resources can stay where they are if tagged correctly. Check in Resource Graph Explorer:

```kusto
resources
| where resourceGroup in~ ('rg-azeu-aip-shd-dev',
    'rg-azeu-aip-acc-dev', 'rg-azeu-aip-finops-dev')
| extend workloadid = tostring(tags.workloadid),
    chargebackmodel = tostring(tags.chargebackmodel)
| where isempty(workloadid)
    or (workloadid == 'platform-shared' and isempty(chargebackmodel))
| project name, type, resourceGroup, workloadid, chargebackmodel
```

An empty result means the layout and tags are ready.

## Part 1: foundations

**Step 1. Resource group `RG-AZEU-AIP-FINOPS-DEV`**
Portal > Resource groups > Create. Add the FinOps group's tags (`workloadid = finops`, `lifecyclestatus = pilot`,
`expirydate`, and the common tags).
*Why:* keeps the report's resources together, with their own cost.

**Step 2. Tag inheritance**
Portal > Cost Management (not Cost Management + Billing), scope: DT AI Platform subscription > Settings > Manage subscription >
Tag inheritance > Edit > Automatically apply subscription and resource group tags to new data. If asked about clashing tags,
keep the resource's own tag. Needs Cost Management Contributor on the subscription.
*Why:* copies resource group tags onto cost data, so a resource missing a tag still reaches the right use case.
Needs an Enterprise Agreement or Microsoft Customer Agreement.

## Part 2: cost data

**Step 3. Storage account `azeuaipfinopsdev`**
Portal > Storage accounts > Create. Standard performance; locally redundant (LRS). Advanced tab: anonymous access off.
Then Data storage > Containers > + Container: `exports` (private).
*Why:* keeps the daily cost files the report reads.

**Step 4. Cost Management export `aip-focus-daily`**
Portal > Cost Management (scope: DT AI Platform subscription) > Exports > Create. Choose **Cost and usage (FOCUS)**,
**daily export of month-to-date costs**. Destination: `azeuaipfinopsdev`, container `exports`, directory
`aip/focus-daily`. Format: Parquet (or CSV). Name: `aip-focus-daily`.
*Why:* the report's input: each day's costs so far this month, with their tags. The first files arrive within a day.

## Part 3: the report builder

**Step 5. Storage account `azeuaipfinopsfuncdev`**
As step 3 (Standard, LRS), no container needed.
*Why:* the Function App needs its own storage to run.

**Step 6. Application Insights `ai-azeu-aip-finops-dev`**
Portal > Application Insights > Create. Workspace-based, on `LAW-AZEU-AIP-SHD-DEV`.
*Why:* a log of every report run, to find problems.

**Step 7. Function App `func-azeu-aip-finops-dev`**
Portal > Function App > Create > **Flex Consumption**. Runtime: Python 3.11. Storage: `azeuaipfinopsfuncdev`.
Monitoring: `ai-azeu-aip-finops-dev`. Its plan is created with it.
Then: Settings > Identity > System assigned > **On**.
*Why:* builds the Excel from the cost files; its own Azure login (managed identity) means no stored password.

**Step 8. Function App settings**
Function App > Settings > Environment variables > App settings > + Add each:

| Setting | Value |
|---|---|
| `EXPORTS_ACCOUNT_URL` | `https://azeuaipfinopsdev.blob.core.windows.net` |
| `EXPORTS_CONTAINER` | `exports` |
| `EXPORTS_PREFIX` | `aip/focus-daily` |
| `AIP_SUBSCRIPTION_IDS` | DT AI Platform subscription ID |
| `REPORT_ENVIRONMENT` | `dev` (QA: `qa`, PROD: `prod`) |
| `USAGE_COSMOS_ACCOUNT_IDS` | Optional: found from the tags if unset |
| `USAGE_SEARCH_SERVICES` | Optional: found from the tags if unset |
| `USAGE_LAW_WORKSPACE_ID` | Workspace ID (a GUID) of `LAW-AZEU-AIP-SHD-DEV` |
| `USAGE_LAW_RESOURCE_NAME` | `LAW-AZEU-AIP-SHD-DEV` |
| `USAGE_FOUNDRY_ACCOUNT_IDS` | Optional: found from the tags if unset |

*Why:* tells the report where the cost files are, and which shared resources to measure.

**Step 9. Read access for the Function App**
In each place: Access control (IAM) > Add role assignment > role > Members: managed identity >
`func-azeu-aip-finops-dev`.

| Role | Where | Why |
|---|---|---|
| Storage Blob Data Reader | Container `exports` in `azeuaipfinopsdev` | Read the cost files |
| Monitoring Reader | `RG-AZEU-AIP-SHD-DEV` | Read Cosmos DB usage per container |
| Log Analytics Reader | `LAW-AZEU-AIP-SHD-DEV` | Read AI Search and log usage |

**Step 10. AI Search logs**
`srch-azeu-aip-shd-aif-dev` > Monitoring > Diagnostic settings > Add. Tick **Operation Logs**; send to the Log
Analytics workspace `LAW-AZEU-AIP-SHD-DEV`.
*Why:* shows which use case's index each search used.

**Step 11. The report code**
Published by the Azure DevOps pipeline (`pipeline.md`), not by hand. Once the pipeline has run, open
`https://<Function App default domain>/api/health`: it should answer OK.
*Why:* the portal doesn't upload code to a Flex Consumption app; the pipeline does it on every merge into `main`.

## Part 4: schedule and email

**Step 12. The email route (only what the confirmed route needs; see `email.md`)**
- If the SMTP server uses a **username and password**: create Key Vault `kv-azeu-aip-finops-dev` (Standard,
  role-based access), add secrets `smtp-username` and `smtp-password`, and give the Function App's managed identity
  **Key Vault Secrets User** on it.
- If the SMTP server accepts only **known IP addresses**: create virtual network `vnet-azeu-aip-finops-dev` with a
  subnet delegated to the Function App, NAT gateway `ng-azeu-aip-finops-dev` with static public IP
  `pip-azeu-aip-finops-dev`, connect the Function App to the subnet (Function App > Networking > Virtual network
  integration), and send the public IP to the email owner.

*Why:* the Function App sends the report itself through the AWS mail route; credentials never sit in settings or code.

**Step 13. Schedule and email settings**
Function App > Settings > Environment variables > App settings > + Add each:

| Setting | Value |
|---|---|
| `REPORT_SCHEDULE` | `0 0 7 2 * *` (07:00 UTC on the 2nd of each month; Flex Consumption runs schedules on UTC) |
| `REPORT_PERIOD` | `month-to-date` during the POC; `previous-month` afterwards |
| `REPORT_RECIPIENTS` | The agreed Infineum addresses, comma-separated |
| `REPORT_ALLOWED_DOMAIN` | `infineum.com` |
| `REPORT_SENDER` | The sender address the email owner allows |
| `REPORT_SUBJECT_PREFIX` | `AI Platform chargeback` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY` | From the email owner, for example `587` and `starttls` |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Key Vault references, for example `@Microsoft.KeyVault(SecretUri=https://kv-azeu-aip-finops-dev.vault.azure.net/secrets/smtp-username/)`; empty for an IP allowlist |

*Why:* the schedule, recipients and mail server change without a code release.

**Step 14. The failure alert**
1. Portal > Monitor > Alerts > Action groups > Create: name `ag-azeu-aip-finops-dev`, in `RG-AZEU-AIP-FINOPS-DEV`;
   notification: email to the report owner.
2. Application Insights `ai-azeu-aip-finops-dev` > Alerts > Create > Alert rule > Custom log search, with:

```kusto
requests
| where cloud_RoleName =~ "func-azeu-aip-finops-dev" and success == false
```

   Measure: table rows, count; threshold greater than 0; check every 5 minutes over the last 5 minutes. Action:
   `ag-azeu-aip-finops-dev`. Name: `func-azeu-aip-finops-dev-failed-runs`.

*Why:* a failed run (scheduled or send-now) emails the owner. Without email configured, the scheduled run fails and the
alert says so.

## Part 5: access and a first run

**Step 15. Access for the POC team**

| Group | Role | Where |
|---|---|---|
| `AIP_SHARED_CONTRIBUTOR_DEV` | Reader | `RG-AZEU-AIP-FINOPS-DEV` |
| `AIP_SHARED_CONTRIBUTOR_DEV` | Cost Management Reader | DT AI Platform subscription |
| `AIP_ACC_CONTRIBUTOR_DEV` | Foundry User (previously Azure AI User) | The ACC and test (`tst`) projects |
| `AIP_ACC_CONTRIBUTOR_DEV` | Cosmos DB Built-in Data Contributor (Azure CLI; see the handover, section 12) | Containers `trc-telemetry`, `cae-telemetry`, `tst-telemetry` |
| `AIP_ACC_CONTRIBUTOR_DEV` | Search Service Contributor, and Search Index Data Contributor | `srch-azeu-aip-shd-aif-dev` |
| To decide: `AIP_SHARED_CONTRIBUTOR_DEV` | Website Contributor | `func-azeu-aip-finops-dev` only (to run the report on demand) |

**Step 16. First run**
Once the export has delivered its first files (step 4) and test usage has run for a day or two:
- With email configured: `POST https://<default domain>/api/send` with the function key. The answer reports how many
  recipients were sent to; the email arrives with the workbook.
- Without email: open `https://<default domain>/api/report?format=xlsx&code=<function key>` to download the workbook.

Then work through the acceptance checks in `test-plan.md`.
