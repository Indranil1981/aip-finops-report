<#
.SYNOPSIS
  Creates the report's Azure resources in RG-AZEU-AIP-FINOPS-DEV and publishes the Function App code.
  Every resource is created explicitly and tagged to the AI Platform Resource Tagging Standard v1.0,
  including the ones Azure would otherwise create implicitly (Application Insights, the Flex plan).

  Creates (every name is a parameter; the defaults follow Microsoft's Cloud Adoption Framework abbreviations (st, appi, func)
  in Infineum's order (region, platform, area, environment); confirm them before the first run):
    -ExportStorageName   stazeuaipfinopsdev        export storage account + container "exports" (service = document-store)
    -RuntimeStorageName  stazeuaipfinopsfuncdev    Function runtime storage                     (service = app-runtime)
    -AppInsightsName     appi-azeu-aip-finops-dev  Application Insights on the shared workspace (service = observability)
    -FunctionAppName     func-azeu-aip-finops-dev  Function App, Flex Consumption, Python 3.11  (service = app-runtime)
    (its Flex Consumption plan)                    tagged after creation                        (service = app-runtime)

  Commands follow Microsoft's Flex Consumption guide. Run from the repository root after `az login`.
  Requires: the resource group (Step 1) and Contributor on it. Granting the Function App read access to the export
  needs the right to create role assignments; without it, pass -SkipRoleAssignment and the script prints the one
  role assignment for Infra to make.

.EXAMPLE
  ./scripts/setup-function.ps1 -SkipRoleAssignment `
    -LogAnalyticsWorkspaceId "/subscriptions/<id>/resourceGroups/RG-AZEU-AIP-SHD-DEV/providers/Microsoft.OperationalInsights/workspaces/LAW-AZEU-AIP-SHD-DEV"
#>
param(
  [Parameter(Mandatory)] [string] $LogAnalyticsWorkspaceId,                            # the shared workspace in RG-AZEU-AIP-SHD-DEV
  [ValidatePattern('^[a-z0-9]{3,24}$')] [string] $ExportStorageName = "stazeuaipfinopsdev",
  [ValidatePattern('^[a-z0-9]{3,24}$')] [string] $RuntimeStorageName = "stazeuaipfinopsfuncdev",
  [string] $AppInsightsName = "appi-azeu-aip-finops-dev",
  [ValidatePattern('^[a-z0-9-]{2,60}$')] [string] $FunctionAppName = "func-azeu-aip-finops-dev",
  [string] $Subscription = "DT AI Platform",
  [string] $ResourceGroup = "RG-AZEU-AIP-FINOPS-DEV",
  [string] $Location = "westeurope",
  [string] $ExportsContainer = "exports",
  [string] $ExportsPrefix = "aip/focus-daily",        # the export's folder in the exports container
  [string] $Owner = "alexandre.brethome@infineum.com",
  [string] $CostCenter = "CC-DnA",                     # placeholder: use the cost centre code confirmed by finance
  [string] $SupportGroup = "dna-run-team",
  [string] $ExpiryDate = "2027-03-31",
  [switch] $SkipRoleAssignment,                        # Infra makes the role assignments instead (printed at the end)
  # Measured usage (optional): which shared resources to measure per use case
  [string] $UsageCosmosAccountIds = "",                # comma-separated Cosmos DB account resource IDs
  [string] $UsageSearchServices = "",                  # comma-separated AI Search service names (logs in the workspace)
  [string] $UsageLawWorkspaceId = "",                  # Log Analytics workspace (customer) ID holding the logs
  [string] $UsageLawResourceName = "LAW-AZEU-AIP-SHD-DEV",
  # Schedule and email (the Function App schedules and emails the report itself; see api/report/mailer.py)
  [string] $ReportSchedule = "0 0 7 2 * *",            # NCRONTAB, UTC: 07:00 on the 2nd of each month
  [ValidateSet("previous-month", "month-to-date")] [string] $ReportPeriod = "month-to-date",   # previous-month after the POC
  [string] $ReportRecipients = "",                     # comma-separated Infineum addresses
  [string] $ReportAllowedDomains = "infineum.com",          # comma-separated
  [string] $ReportSender = "",                         # the sender address the mail route allows
  [string] $ReportSubjectPrefix = "AI Platform chargeback",
  [string] $SmtpHost = "",
  [string] $SmtpPort = "587",
  [ValidateSet("starttls", "ssl", "none")] [string] $SmtpSecurity = "starttls",
  [string] $SmtpUsernameSecretUri = "",                # Key Vault secret URI; leave empty for an IP-allowlisted server
  [string] $SmtpPasswordSecretUri = "",                # Key Vault secret URI; leave empty for an IP-allowlisted server
  [hashtable] $ExtraSettings = @{}                     # any optional email setting from docs/email.md, e.g. @{ REPORT_CC = "x@infineum.com" }
)
$ErrorActionPreference = "Stop"

# ---- names: passed in (agreed convention), never generated
$exportStorage  = $ExportStorageName
$runtimeStorage = $RuntimeStorageName
$appInsights    = $AppInsightsName
$functionApp    = $FunctionAppName

# ---- tags: the FinOps group's tags (Step 1) + each resource's own (standard, sections 4 and 6.2)
$groupTags = @("platform=aip", "workloadid=finops", "environment=dev", "owner=$Owner", "costcenter=$CostCenter",
               "criticality=low", "dataclassification=confidential", "supportgroup=$SupportGroup",
               "lifecyclestatus=pilot", "expirydate=$ExpiryDate", "sharedresource=false",
               "managedby=script:aip-finops-report")
function Tags([string] $service) { return $groupTags + @("service=$service") }

Write-Host "0/8 Subscription: $Subscription"
az account set --subscription $Subscription
az extension add --name application-insights --upgrade --only-show-errors   # for az monitor app-insights
$subscriptionId = az account show --query id -o tsv
az group show --name $ResourceGroup --query name -o tsv | Out-Null   # fails early if Step 1 wasn't done

Write-Host "1/8 Export storage account $exportStorage and container '$ExportsContainer'"
az storage account create --name $exportStorage --resource-group $ResourceGroup --location $Location `
  --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 --allow-blob-public-access false `
  --tags (Tags "document-store") | Out-Null
az storage container-rm create --storage-account $exportStorage --resource-group $ResourceGroup `
  --name $ExportsContainer | Out-Null

Write-Host "2/8 Function runtime storage $runtimeStorage"
az storage account create --name $runtimeStorage --resource-group $ResourceGroup --location $Location `
  --sku Standard_LRS --allow-blob-public-access false --tags (Tags "app-runtime") | Out-Null

Write-Host "3/8 Application Insights $appInsights (on the shared Log Analytics workspace)"
az monitor app-insights component create --app $appInsights --resource-group $ResourceGroup --location $Location `
  --workspace $LogAnalyticsWorkspaceId --application-type web --tags (Tags "observability") | Out-Null

Write-Host "4/8 Function App $functionApp (Flex Consumption, Python 3.11)"
az functionapp create --resource-group $ResourceGroup --name $functionApp --storage-account $runtimeStorage `
  --flexconsumption-location $Location --runtime python --runtime-version 3.11 `
  --app-insights $appInsights --tags (Tags "app-runtime") | Out-Null

Write-Host "5/8 Tag the Flex Consumption plan created with the app"
$planId = az functionapp show --resource-group $ResourceGroup --name $functionApp --query serverFarmId -o tsv
if ($planId) { az tag update --resource-id $planId --operation Merge --tags (Tags "app-runtime") | Out-Null }

Write-Host "6/8 Managed identity, with read access to the export container only"
$principalId = az functionapp identity assign --resource-group $ResourceGroup --name $functionApp --query principalId -o tsv
$exportsId = az storage account show --name $exportStorage --resource-group $ResourceGroup --query id -o tsv
$exportsScope = "$exportsId/blobServices/default/containers/$ExportsContainer"
if (-not $SkipRoleAssignment) {
  az role assignment create --assignee-object-id $principalId --assignee-principal-type ServicePrincipal `
    --role "Storage Blob Data Reader" --scope $exportsScope | Out-Null
} else {
  Write-Host "    Skipped: Infra makes this role assignment (printed at the end)."
}

Write-Host "7/8 App settings"
$blobUrl = (az storage account show --name $exportStorage --resource-group $ResourceGroup --query primaryEndpoints.blob -o tsv).TrimEnd('/')
az functionapp config appsettings set --resource-group $ResourceGroup --name $functionApp --settings `
  "EXPORTS_ACCOUNT_URL=$blobUrl" "EXPORTS_CONTAINER=$ExportsContainer" "EXPORTS_PREFIX=$ExportsPrefix" `
  "AIP_SUBSCRIPTION_IDS=$subscriptionId" "USAGE_COSMOS_ACCOUNT_IDS=$UsageCosmosAccountIds" `
  "USAGE_SEARCH_SERVICES=$UsageSearchServices" "USAGE_LAW_WORKSPACE_ID=$UsageLawWorkspaceId" `
  "USAGE_LAW_RESOURCE_NAME=$UsageLawResourceName" | Out-Null

$smtpUser = if ($SmtpUsernameSecretUri) { "@Microsoft.KeyVault(SecretUri=$SmtpUsernameSecretUri)" } else { "" }
$smtpPass = if ($SmtpPasswordSecretUri) { "@Microsoft.KeyVault(SecretUri=$SmtpPasswordSecretUri)" } else { "" }
az functionapp config appsettings set --resource-group $ResourceGroup --name $functionApp --settings `
  "REPORT_SCHEDULE=$ReportSchedule" "REPORT_PERIOD=$ReportPeriod" "REPORT_RECIPIENTS=$ReportRecipients" `
  "REPORT_ALLOWED_DOMAINS=$ReportAllowedDomains" "REPORT_SENDER=$ReportSender" "REPORT_SUBJECT_PREFIX=$ReportSubjectPrefix" `
  "SMTP_HOST=$SmtpHost" "SMTP_PORT=$SmtpPort" "SMTP_SECURITY=$SmtpSecurity" `
  "SMTP_USERNAME=$smtpUser" "SMTP_PASSWORD=$smtpPass" | Out-Null
if ($ExtraSettings.Count -gt 0) {
  $extra = $ExtraSettings.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }
  az functionapp config appsettings set --resource-group $ResourceGroup --name $functionApp --settings @extra | Out-Null
}

Write-Host "8/8 Package and publish the code (remote build installs requirements.txt)"
$zip = Join-Path ([System.IO.Path]::GetTempPath()) "aip-finops-report-api.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path (Join-Path $PSScriptRoot "..\api\*") -DestinationPath $zip
az functionapp deployment source config-zip --resource-group $ResourceGroup --name $functionApp --src $zip `
  --build-remote true | Out-Null

$hostName = az functionapp show --resource-group $ResourceGroup --name $functionApp --query defaultHostName -o tsv
Write-Host ""
Write-Host "Done."
Write-Host "  Function URL : https://$hostName   (health: /api/health)"
Write-Host "  Export target: storage account $exportStorage, container $ExportsContainer"
Write-Host "Next:"
Write-Host "  1. Create the Cost Management export into that storage account and container, folder $ExportsPrefix (task, section 5)."
Write-Host "  2. Create the action group and the failed-run alert on Application Insights (task, section 4)."
Write-Host "  3. If any email setting was left empty, set it once the mail route is confirmed (task, sections 7 and 8)."
Write-Host "  4. Check the tags: ./scripts/check-tags.ps1"
if ($SkipRoleAssignment) {
  Write-Host ""
  Write-Host "For Infra (one role assignment): give the Function App's managed identity read access to the export container:"
  Write-Host "  Principal (object) ID : $principalId"
  Write-Host "  Role                  : Storage Blob Data Reader"
  Write-Host "  Scope                 : $exportsScope"
  Write-Host "  Command               : az role assignment create --assignee-object-id $principalId --assignee-principal-type ServicePrincipal --role `"Storage Blob Data Reader`" --scope $exportsScope"
}
Write-Host ""
Write-Host "For measured usage, the same identity ($principalId) also needs (Infra):"
Write-Host "  Monitoring Reader     on RG-AZEU-AIP-SHD-DEV      (Cosmos DB metrics per container)"
Write-Host "  Log Analytics Reader  on LAW-AZEU-AIP-SHD-DEV     (AI Search query logs, ingestion per source)"
Write-Host "  and AI Search diagnostic setting: operation logs sent to LAW-AZEU-AIP-SHD-DEV"
Write-Host "  Note: role assignments can take a few minutes to apply."
