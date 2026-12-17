# Infra handover: FinOps chargeback POC (#602)

> **Source of truth:** Azure DevOps task **636**, *Create and tag the DEV resources for the shared-Foundry FinOps POC*. If this page and the task differ, the task wins. One correction to the task: it gives both FinOps storage accounts the name `azeuaipfinopsdev`; storage names are globally unique, so the Function App's storage is `azeuaipfinopsfuncdev` here.

The same content as the Azure DevOps task *Create and tag the DEV resources for the FinOps chargeback POC (#602)*.
Step-by-step portal instructions: [infra-manual-setup.md](infra-manual-setup.md). Email route and every email setting: [email.md](email.md).

## Background

The POC tests whether use cases can share **one Foundry**, with a project per use case, and still see their own costs, including a **fair split of shared services between use cases**.

To show that split, the POC uses **two use cases**: ACC, and a small **test use case** (`tst`). The report is an Excel workbook, built by **one Function App** on a schedule (timer) or on request. It's emailed through an **SMTP route on the AWS side**, still to be confirmed (section 7). There's no Logic App.

The report charges each cost by its **tags**, so the tags must match exactly as written. Resource names follow the agreed convention. The report's own resources (section 4) use Microsoft CAF abbreviations, **pending Alex's confirmation**. Portal or Terraform: your choice.

**How to enter tags:** every tag is written as **`tag name` = `tag value`**. In the portal's **Tags** tab, enter the part before **=** as the **Name**, and the part after it as the **Value**. Use lowercase, exactly as written, except cost centre codes, which are entered exactly as finance gives them.

### Tags on every resource (all three groups)

| Tag name | Tag value |
|---|---|
| `platform` | `aip` |
| `environment` | `dev` |
| `owner` | `alexandre.brethome@infineum.com` |
| `costcenter` | `dna` (as in task 636); the test use case's Foundry project: `aiplatform` |
| `criticality` | `low` |
| `dataclassification` | `confidential` |
| `supportgroup` | `dna-run-team` |
| `lifecyclestatus` | `build` in the shared and ACC groups; `pilot` in the FinOps group |
| `expirydate` | `2027-03-31`, in the FinOps group only |

Each resource **also** gets the extra tags listed for it in sections 2 to 4.

**What the `chargebackmodel` tag value means** (shared resources only):

- `shared-consumption`: the cost grows with use, so it's **split between use cases**;
- `platform-baseline`: a small or fixed platform cost, **kept by the platform**.

### 1. Pre-checks

| Check | Why |
|---|---|
| Resource providers registered: `Microsoft.Web`, `Microsoft.Storage`, `Microsoft.Insights`, `Microsoft.OperationalInsights`, `Microsoft.CognitiveServices`, `Microsoft.App`, `Microsoft.Search`, `Microsoft.DocumentDB`, `Microsoft.CostManagementExports`, `Microsoft.KeyVault`, `Microsoft.Network` | A resource type can't be created until its provider is registered |
| Quota in West Europe for one small Azure OpenAI model, pay-per-token | Without it there's no model cost to test |
| Azure Policy: is shared key access on storage disabled? Is public network access denied? Is outbound traffic restricted? Note any exemption needed in the completion comment (section 15) | Decides the extra roles in section 6, and the network set-up in section 10 |
| Flex Consumption available in West Europe | The Function App's plan |

### 2. Shared resources in RG-AZEU-AIP-SHD-DEV (create if missing, otherwise just tag)

| Resource | Name | Settings | Extra tags (tag name = tag value) |
|---|---|---|---|
| Foundry | `AIF-AZEU-AIP-SHD-DEV` | Foundry resource with projects | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `model-hosting` |
| Azure OpenAI model | In the Foundry | A small model, pay-per-token | None (can't be tagged) |
| Foundry project for ACC | `PROJ-AZEU-AIP-ACC-DEV` | Connected to the storage, Cosmos DB, AI Search and Application Insights below | `workloadid` = `acc` · `sharedresource` = `false` · `service` = `model-hosting` · `costcenter` = `dna` |
| Storage account | `azeuaipshdaifdev` | Standard LRS | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `document-store` |
| Cosmos DB | `cosmos-azeu-aip-shd-aif-dev` | Provisioned throughput, autoscale (existing account); in database `<database>` (name from Vinoth): ACC's containers (in DEV: `acc-cae`, `acc-trc` in database `aip-acc`), partition keys as Vinoth agrees. Foundry's agent storage (database `enterprise_memory`, containers named after each project's ID) is treated as shared between use cases. The test use case's container is in section 2a | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `data-platform` |
| AI Search | `srch-azeu-aip-shd-aif-dev` | Standard; API access control **Both** (section 9); test index `acc-documents`, created by Accenture. The test use case's index is in section 2a | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `knowledge-retrieval` |
| Application Insights (only if shared; decision A7) | `AI-AZEU-AIP-SHD-AIF-DEV` | On `LAW-AZEU-AIP-SHD-DEV` | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `observability` |
| Log Analytics | `LAW-AZEU-AIP-SHD-DEV` | Pay-as-you-go; **retention at least 90 days; 1 year ideally** | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `observability` |
| Container Apps environment | `ACA-AZEU-AIP-SHD-DEV` | Consumption plan | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `app-runtime` |
| Platform MCP server (optional) | `ca-azeu-aip-shd-mcp-dev` | Image `mcr.microsoft.com/k8se/quickstart:latest`; minimum replicas 1 | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `shared-consumption` · `service` = `app-runtime` |
| Key Vault | `KV-AZEU-AIP-SHD-AIF-DEV` | Standard | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `platform-baseline` · `service` = `secrets` |
| Container Registry | `crazeuaipshddev` | Existing | `workloadid` = `platform-shared` · `sharedresource` = `true` · `chargebackmodel` = `platform-baseline` · `service` = `container-registry` |

**Naming inside shared services (not a tag):** Cosmos DB containers and AI Search indexes start with their owner (`trc-` and `cae-` for ACC's agents, `acc-` for ACC, `tst-` for the test use case). The report recognises each container's or index's owner from that prefix, to split shared costs by actual use.

### 2a. The test use case (tst): what it is and what to create

**What it is:** a pretend second use case, used **only for the POC**. It has no team and no application. It exists so the report can show shared costs being split **between two use cases** (ACC and `tst`), which is the key thing #602 must prove. It's removed after the POC.

**Create only these three items, all inside existing shared resources:**

| Item | Name | Where | Settings | Extra tags (tag name = tag value) |
|---|---|---|---|---|
| Foundry project | `PROJ-AZEU-AIP-TST-DEV` (name pending Alex's confirmation) | In `AIF-AZEU-AIP-SHD-DEV` | **No connections** to storage, Cosmos DB or AI Search are needed. It uses the Azure OpenAI model already in the Foundry, so no separate model either | `workloadid` = `tst` · `sharedresource` = `false` · `service` = `model-hosting` · `costcenter` = `aiplatform` (no business owner, so the platform pays) · `expirydate` = `2027-03-31` |
| Cosmos DB container | `tst-telemetry` | In `cosmos-azeu-aip-shd-aif-dev`, **in the same database as ACC's containers** (name from Vinoth) | In its own database `aip-tst`, throughput on the database, autoscale with a maximum of 1000 RU/s (the lowest provisioned option, scaling between 100 and 1000 RU/s); partition key `/id` | None: containers can't be tagged; the `tst-` prefix identifies it |
| AI Search index | `tst-documents` | In `srch-azeu-aip-shd-aif-dev` | **Created by Accenture,** not Infra. Infra only sets API access control to **Both** (section 9) | None: indexes can't be tagged; the `tst-` prefix identifies it |

- **Don't create anything else for `tst`:** no resource group, no Container Apps, no Application Insights, no storage account, no identities.
- **Access:** the POC team's roles for `tst` are in section 12: Foundry User on the project, the Cosmos DB data role on `tst-telemetry`, and the AI Search roles.
- **What it costs:** almost nothing. The project costs only what test calls consume (pay-per-token), the database scales down to 100 RU/s when idle, and the index uses the existing AI Search service.
- **After the POC:** delete the project `PROJ-AZEU-AIP-TST-DEV`, the container `tst-telemetry` and the index `tst-documents`. The `expirydate` tag marks the project for clean-up.

### 3. ACC resources in RG-AZEU-AIP-ACC-DEV

| Resource | Name | Settings | Extra tags (tag name = tag value) |
|---|---|---|---|
| CAE agent | `ca-azeu-aip-acc-cae-agt-dev` | In `ACA-AZEU-AIP-SHD-DEV`; image `mcr.microsoft.com/k8se/quickstart:latest`; minimum replicas 1 | `workloadid` = `acc` · `sharedresource` = `false` · `agentid` = `cae` · `service` = `app-runtime` |
| TRC agent | `ca-azeu-aip-acc-trc-agt-dev` | As above | `workloadid` = `acc` · `sharedresource` = `false` · `agentid` = `trc` · `service` = `app-runtime` |
| ACC MCP server | `ca-azeu-aip-acc-mcp-dev` | As above | `workloadid` = `acc` · `sharedresource` = `false` · `service` = `app-runtime` |
| Application Insights (per use case) | `AI-AZEU-AIP-ACC-AIF-DEV` | On `LAW-AZEU-AIP-SHD-DEV` | `workloadid` = `acc` · `sharedresource` = `false` · `service` = `observability` |
| Test storage, deliberately untagged (task 636 places it in `RG-AZEU-AIP-SHD-DEV`) | `azeuaipshddev` | Standard LRS | **None.** Common tags only; leave out `workloadid` on purpose |

- **Why one replica:** no agent code exists yet. One replica keeps the apps running, so they produce hosting cost for the report.
- **Why the untagged storage:** it proves the report finds untagged cost.
- **ACC resources have no `chargebackmodel` tag:** their cost goes straight to ACC.
- **No user-assigned identities are needed.**

### 4. New resources in RG-AZEU-AIP-FINOPS-DEV

**Always:**

| Resource | Name | Why | Settings | Extra tags (tag name = tag value) |
|---|---|---|---|---|
| Resource group | `RG-AZEU-AIP-FINOPS-DEV` | Keeps the report's resources and cost together | West Europe | `workloadid` = `finops` |
| Storage account (cost data) | `azeuaipfinopsdev` | Receives the daily cost export | Standard LRS; private container `exports`; with a firewall, allow trusted Microsoft services | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `document-store` |
| Storage account (Function App) | `azeuaipfinopsfuncdev` | The Function App's own storage: code package, timer state | Standard LRS | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `app-runtime` |
| Function App | `func-azeu-aip-finops-dev` | Builds, schedules and emails the report | Flex Consumption; Python 3.11; system-assigned identity **on**; Application Insights `ai-azeu-aip-finops-dev` | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `app-runtime` |
| Flex Consumption plan | `asp-azeu-aip-finops-dev` | Hosts the Function App | Created with it; keep Azure's name if it can't be set | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `app-runtime` |
| Application Insights | `ai-azeu-aip-finops-dev` | Logs every run; detects failures | Workspace-based, on `LAW-AZEU-AIP-SHD-DEV` | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `observability` |
| Action group | `ag-azeu-aip-finops-dev` | Who is told when a run fails | Email to the report owner | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `observability` |
| Alert rule | `func-azeu-aip-finops-dev-failed-runs` | Raises the alert when a run fails | Log search alert on failed runs in `ai-azeu-aip-finops-dev`, to `ag-azeu-aip-finops-dev` | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `observability` |

**Only if needed by the AWS email route (section 7):**

| Resource | Name | When | Settings | Extra tags (tag name = tag value) |
|---|---|---|---|---|
| Key Vault | `kv-azeu-aip-finops-dev` | The SMTP server uses a **username and password** | Standard; role-based access | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `secrets` |
| Virtual network, with a subnet for the Function App | `vnet-azeu-aip-finops-dev` | The SMTP server accepts only **known IP addresses** | Subnet delegated to the Function App; Function App connected to it | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `network` |
| NAT gateway | `ng-azeu-aip-finops-dev` | As above | Attached to the Function App's subnet | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `network` |
| Public IP | `pip-azeu-aip-finops-dev` | As above | Static; attached to the NAT gateway. This is the address the SMTP server allows | `workloadid` = `finops` · `sharedresource` = `false` · `service` = `network` |

### 5. At subscription level

| Item | Name | Why | Settings |
|---|---|---|---|
| Cost Management export | `aip-focus-daily` | Daily cost data with tags: the report's input | Cost and usage (FOCUS); daily month-to-date; into `azeuaipfinopsdev`, container `exports`, folder `aip/focus-daily`; Parquet or CSV; then **Run now** |
| Tag inheritance | (setting) | Group tags carry over to the cost of resources missing them | Cost Management > Settings > Manage subscription > Tag inheritance > Automatically apply subscription and resource group tags to new data; keep the resource's own tag when tags clash. Needs Cost Management Contributor |
| Test budget | `aip-finops-dev-budget` | Early warning on test spend | Monthly; alert at 80% to the owner |

### 6. Roles for the Function App's managed identity

| Role | Scope | Why |
|---|---|---|
| Storage Blob Data Reader | Container `exports` in `azeuaipfinopsdev` | Read the cost data |
| Monitoring Reader | `RG-AZEU-AIP-SHD-DEV` | Read Cosmos DB usage per container |
| Log Analytics Reader | `LAW-AZEU-AIP-SHD-DEV` | Read AI Search and log usage |
| **Only if the SMTP server uses a username and password:** Key Vault Secrets User | `kv-azeu-aip-finops-dev` | Read the SMTP credentials |
| **Only if storage key access is disabled:** Storage Blob Data Owner, and Storage Queue Data Contributor | `azeuaipfinopsfuncdev` | So the Function App uses its own storage with its identity instead of a key |

### 7. Email through the AWS SMTP route (to be confirmed)

| Item | Why |
|---|---|
| Get from the email owner: the SMTP host, port (587 or 465), encryption (STARTTLS or TLS), how it authenticates (username and password, or IP allowlist), and the allowed sender address | The Function App needs these to send |
| **If it uses a username and password:** store them as two secrets, `smtp-username` and `smtp-password`, in `kv-azeu-aip-finops-dev` | The password never sits in settings or code |
| **If it uses an IP allowlist:** create the network resources in section 4, connect the Function App to the subnet, and send the public IP to the email owner | The SMTP server only accepts known addresses |
| Confirm the sender address's domain is verified on the AWS side | So the email isn't marked as spam |
| Confirm any recipient restrictions (for example a test mode that only delivers to approved addresses), and rules on Excel attachments with cost data | Otherwise the email may not arrive |

**If email isn't ready in time, the POC can still go ahead:** the workbook can be downloaded directly from the Function App, and the cost evidence doesn't depend on email.

### 8. Function App settings

| Setting | Value | Why |
|---|---|---|
| `EXPORTS_ACCOUNT_URL` | `https://azeuaipfinopsdev.blob.core.windows.net` | Where the cost files are |
| `EXPORTS_CONTAINER` | `exports` | The export's container |
| `EXPORTS_PREFIX` | `aip/focus-daily` | The export's folder |
| `AIP_SUBSCRIPTION_IDS` | **Required:** the DT AI Platform subscription's ID (on each Function App, never in the code) | Only this subscription's cost is reported; any other subscription in the export is left out and shown (Summary reconciliation, Export check). Without it, an export holding several subscriptions is reported whole, with a warning |
| `REPORT_ENVIRONMENT` | `dev` (QA: `qa`, PROD: `prod`) | Limits the report to this environment's resources (by resource group; else the environment tag, else the name's suffix) |
| `USAGE_COSMOS_ACCOUNT_IDS` | Optional: leave unset | The shared Cosmos DB accounts are found from their tags (platform-shared, shared-consumption); a value here overrides that |
| `USAGE_SEARCH_SERVICES` | Optional: leave unset | The shared AI Search services, found the same way |
| `USAGE_LAW_WORKSPACE_ID` | Workspace ID (a GUID) of `LAW-AZEU-AIP-SHD-DEV` | Where the logs are |
| `USAGE_LAW_RESOURCE_NAME` | `LAW-AZEU-AIP-SHD-DEV` | Log volume per source |
| `USAGE_FOUNDRY_ACCOUNT_IDS` | Optional: leave unset (found from the tags; a value overrides) | Reads the shared Foundry's projects and their own tags: each project's `workloadid` (never `platform-shared`) decides who pays its model cost and its agent storage in Cosmos DB, so every project must carry its use case's tags (read-only lookup; the app's Monitoring Reader role on the resource group covers it) |
| `REPORT_SCHEDULE` | `0 0 7 2 * *` (07:00 UTC on the 2nd of each month) | When the report runs; Flex Consumption runs schedules on UTC |
| `REPORT_PERIOD` | **`month-to-date` during the POC**; `previous-month` afterwards | During the POC, the previous month has no tagged test usage yet |
| `REPORT_RECIPIENTS` | The agreed Infineum addresses, comma-separated | Who receives it |
| `REPORT_ALLOWED_DOMAINS` (the older name `REPORT_ALLOWED_DOMAIN` also works) | `infineum.com` (several allowed, comma-separated) | Addresses outside them are dropped |
| `REPORT_SENDER` | The sender address the email owner allows | Who it's sent from |
| `REPORT_SUBJECT_PREFIX` | `AI Platform chargeback` | The start of the email subject |
| `SMTP_HOST` | From the email owner | The SMTP server |
| `SMTP_PORT` | `587` (or `465`) | Its port |
| `SMTP_SECURITY` | `starttls` (or `ssl`) | Its encryption |
| `SMTP_USERNAME` | `@Microsoft.KeyVault(SecretUri=https://kv-azeu-aip-finops-dev.vault.azure.net/secrets/smtp-username/)`, or empty for an IP allowlist | Read from the Key Vault, never stored in plain text |
| `SMTP_PASSWORD` | `@Microsoft.KeyVault(SecretUri=https://kv-azeu-aip-finops-dev.vault.azure.net/secrets/smtp-password/)`, or empty for an IP allowlist | As above |

**Optional email settings.** Infra can leave all of these unset; the defaults apply. Each can be changed later in the portal without a code release (full list with defaults: `docs/email.md` in the repository).

| Setting | Default | What it changes |
|---|---|---|
| `REPORT_SENDER_NAME` | none | Display name of the sender, for example `AI Platform FinOps` |
| `REPORT_CC`, `REPORT_BCC` | none | Copies, filtered to the allowed domains; Bcc addresses stay hidden |
| `REPORT_REPLY_TO` | none | Where replies go (in the allowed domains) |
| `REPORT_SUBJECT_TEMPLATE` | `{prefix}: {period_label}{month_to_date}` | The whole subject; placeholders `{prefix}`, `{period}`, `{period_label}`, `{month_to_date}`, `{total}`, `{currency}` |
| `REPORT_GREETING`, `REPORT_SIGN_OFF` | `Dear all,`; `Thanks and Regards,\nDT AI Platform Team` | The email's first line, and its closing lines (`\n`: a new line) |
| `REPORT_INTRO`, `REPORT_FOOTER` | none; an automatic-email line | Text before the dashboard, and the last small line |
| `REPORT_MAX_NOTES` | `10` | A cap on the email's Attention lines (never more than three; 0: none) |
| `REPORT_ATTACH_WORKBOOK`, `REPORT_MAX_ATTACHMENT_MB` | `true`, `10` | Whether, and up to what size, the workbook is attached |
| `REPORT_SEND_WHEN_NOT_RECONCILED` | `true` | `false` holds back a report that doesn't reconcile, and raises the alert instead |
| `SMTP_TIMEOUT_SECONDS`, `SMTP_RETRIES`, `SMTP_RETRY_DELAY_SECONDS` | `30`, `2`, `5` | Patience and automatic retries for temporary mail-server errors |
| `SMTP_EHLO_NAME` | none | The name the Function App gives the mail server, if the relay requires one |
| `AzureWebJobs.scheduled_report.Disabled` | not set | `true` pauses the schedule without a release |

### 9. Other settings

| Setting | Where | Why |
|---|---|---|
| Diagnostic setting: send **Operation Logs** to `LAW-AZEU-AIP-SHD-DEV`. **Switch it on before any test searches** | `srch-azeu-aip-shd-aif-dev` | Searches per index, for the measured split. Logs exist only from the moment it's switched on |
| API access control: **Both** (keys and role-based access). Search service > Settings > Keys | `srch-azeu-aip-shd-aif-dev` | The data roles in section 12 work only when role-based access is enabled |

### 10. Network (only if Infineum restricts it)

| Direction | Requirement | Why |
|---|---|---|
| Out of the Function App | Reach the **SMTP host on its port (587 or 465)**, `management.azure.com`, `api.loganalytics.io` and both storage accounts. Azure normally blocks port 25 | Email, usage data and cost data |
| Into the Function App | If public access is denied, a self-hosted pipeline agent with network access | The pipeline publishes the code |

### 11. Azure DevOps (Infra or a project administrator)

| Item | Setting | Why |
|---|---|---|
| Agent pool | `POOL-AIP-DEV` (self-hosted, inside the network), as the AI Platform's other pipelines | The Function App rejects public traffic, so only in-network agents can publish to it |
| Service connection | `SP-AZ-AIP-ACC-DEV` with **Website Contributor** on `func-azeu-aip-finops-dev` added, or a FinOps-only connection (to decide) | The pipeline publishes the code, with no stored secret |
| Environment | `DEV` (existing), with its approval check | Nothing reaches DEV without approval |
| Pipelines | `devops/pipelines/finops/deploy-finops-dev.yml` (release), `devops/pipelines/finops/test-finops.yml` (pull request check: static analysis and tests) and `devops/pipelines/finops/cve-scan-finops.yml` (weekly scan of main for new CVE findings) | Settings are in `devops/pipelines/finops/finops-config.yml`; no variable group needed |
| Branch policy | `test-finops.yml` as a required build validation on `main` | Every pull request runs the tests |

### 12. Access for the POC team

| Group | Role | Scope | Why |
|---|---|---|---|
| `AIP_SHARED_CONTRIBUTOR_DEV` | Reader | `RG-AZEU-AIP-FINOPS-DEV` | See runs and logs |
| `AIP_SHARED_CONTRIBUTOR_DEV` | Cost Management Reader | DT AI Platform subscription | Compare the report with Cost Management |
| `AIP_ACC_CONTRIBUTOR_DEV` | Foundry User (previously Azure AI User) | `PROJ-AZEU-AIP-ACC-DEV` and `PROJ-AZEU-AIP-TST-DEV` | Create the test agents, and run test model calls in both projects |
| `AIP_ACC_CONTRIBUTOR_DEV` | **Cosmos DB Built-in Data Contributor** (a Cosmos DB data role, assigned with Azure CLI, see below) | Containers `trc-telemetry`, `cae-telemetry`, `tst-telemetry` only | Write test data, creating usage per container |
| `AIP_ACC_CONTRIBUTOR_DEV` | Search Service Contributor, and Search Index Data Contributor | `srch-azeu-aip-shd-aif-dev` | Create the `acc-documents` and `tst-documents` test indexes, load test documents and run searches |
| **To decide:** `AIP_SHARED_CONTRIBUTOR_DEV` | Website Contributor | `func-azeu-aip-finops-dev` only | Run the report on demand (it needs the function key). Otherwise Infra runs it on request |

**Cosmos DB data role.** It isn't in the portal's Access control (IAM) page; use Azure CLI, once per container:

```
az cosmosdb sql role assignment create --account-name cosmos-azeu-aip-shd-aif-dev --resource-group RG-AZEU-AIP-SHD-DEV --role-definition-name "Cosmos DB Built-in Data Contributor" --principal-id <object ID of AIP_ACC_CONTRIBUTOR_DEV> --scope "/dbs/<database>/colls/tst-telemetry"
```

Repeat with `trc-telemetry` and `cae-telemetry`. If Vinoth's team creates real usage in the ACC containers instead, those two assignments aren't needed.

### 13. Inputs needed from others, and what each one holds up

Everything not listed here can start straight away.

| Input | From | Holds up | Can work start without it? |
|---|---|---|---|
| Names for the report's resources (section 4), and for the test use case (`tst`, `PROJ-AZEU-AIP-TST-DEV`) | Alex | Creating section 4, and the test project in section 2a. Azure names can't be changed after creation, so a wrong name means deleting and re-creating | **No:** wait for these |
| Cosmos DB database name, and partition keys for ACC's containers | Vinoth | Creating the containers in sections 2 and 2a | **No,** for the containers only |
| The AWS email route: host, port, encryption, authentication, sender | The email owner, with Alex | Section 7, the optional resources in section 4, and the `SMTP_*` settings | **Yes:** the POC can use the download fallback until then |
| Real cost centre codes: ACC's, and the AI Platform's | Alex, with finance | The `costcenter` tag values | **Yes:** create and tag with placeholders, then update (tags can be changed at any time) |
| Application Insights: shared or per use case (A7) | Alex | One entry, in section 2 or section 3 | **Yes,** apart from that entry |
| Recipients of the report | Alex | The `REPORT_RECIPIENTS` setting | **Yes:** set later |
| On-demand runs: Website Contributor for the POC team, or Infra runs them | Alex and Cristian | One entry in section 12 | **Yes** |
| Test usage in ACC's containers: from the POC team, or real usage from Vinoth's team | Vinoth and Accenture | Two Cosmos DB role assignments in section 12 | **Yes** |

### 14. Done by Accenture (not in this task)

| Item | Why |
|---|---|
| The Function App code change: timer, "send now" endpoint, and email through SMTP, using the settings in section 8 | The Function App replaces the Logic App |
| The chargeback rules: map `PROJ-AZEU-AIP-ACC-DEV` to `acc` and `PROJ-AZEU-AIP-TST-DEV` to `tst`, plus the `trc-`, `cae-`, `acc-` and `tst-` prefixes | So the report charges each cost to the right use case |
| Two Foundry agents in `PROJ-AZEU-AIP-ACC-DEV`, named `cae` and `trc`, run with test calls | Shows model cost per agent |
| Test usage: model calls in both projects, data in the containers, searches on both indexes | Creates the costs and usage the POC measures |
| The first pipeline run and the acceptance checks, with Infra | Proves the result |

### 15. When you're done

Add a comment on this task with:

| Item | Why |
|---|---|
| Confirmation that each section is complete, or which parts aren't, and why | So the POC team knows what it can start testing |
| Anything done differently from this task (for example a name or setting changed by policy) | So the report's settings and the findings match what actually exists |
| Any policy exemptions granted, with their expiry | So they're removed after the POC |

### 16. Definition of done

1. **Pre-checks** passed (section 1).
2. **Shared, test and ACC resources** exist and are tagged exactly as in sections 2, 2a and 3, with the confirmed cost centre codes. The tag check query (setup guide 2.7) returns only the deliberately untagged storage account.
3. **FinOps resources** exist and are tagged as in section 4, including the ones the email route needs, and the first export files have arrived (section 5).
4. **Roles, settings, logs, search access and retention** are in place (sections 6, 8 and 9).
5. **The email route is configured** (section 7) and a test email arrives. Or, if the AWS route isn't confirmed yet, the download fallback is agreed for the POC.
6. **The Azure DevOps set-up** is complete (section 11), and the pipeline's first run has published the code. `https://<default domain>/api/health` answers OK.
7. **POC team access** is granted (section 12).
8. **A completion comment** has been added (section 15).

**No longer needed, compared with earlier versions:** the Logic App, its Office 365 connection, the connection's sign-in, the Exchange shared mailbox, the Mail.Send assignment, and Microsoft Graph access.
