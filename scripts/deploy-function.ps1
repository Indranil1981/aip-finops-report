<#
.SYNOPSIS
  Creates the report's Azure resources in RG-AZEU-AIP-FINOPS-DEV and deploys the Function App code.
  Every resource is created explicitly and tagged to the AI Platform Resource Tagging Standard v1.0,
  including the ones Azure would otherwise create implicitly (Application Insights, the Flex plan).

  Creates:
    stazeuaipfindev<suffix>            export storage account + container "exports"   (service = document-store)
    stazeuaiprptdev<suffix>            Function runtime storage                       (service = app-runtime)
    appi-azeu-aip-finops-report-dev    Application Insights on the shared workspace   (service = observability)
    func-azeu-aip-finops-report-dev-<suffix>  Function App, Flex Consumption, Python 3.11 (service = app-runtime)
    (its Flex Consumption plan)        tagged after creation                          (service = app-runtime)

  Commands follow Microsoft's Flex Consumption guide. Run from the repository root after `az login`.
  Requires: the resource group (Step 1), Contributor on it, and the right to create role assignments on the
  export storage account (or ask Infra to run step 6).

.EXAMPLE
  ./scripts/deploy-function.ps1 -NameSuffix ab12 `
    -LogAnalyticsWorkspaceId "/subscriptions/<id>/resourceGroups/RG-AZEU-AIP-SHD-DEV/providers/Microsoft.OperationalInsights/workspaces/<workspace>"
#>
param(
  [Parameter(Mandatory)] [ValidatePattern('^[a-z0-9]{2,6}$')] [string] $NameSuffix,   # makes global names unique
  [Parameter(Mandatory)] [string] $LogAnalyticsWorkspaceId,                            # the shared workspace in RG-AZEU-AIP-SHD-DEV
  [string] $Subscription = "DT AI Platform",
  [string] $ResourceGroup = "RG-AZEU-AIP-FINOPS-DEV",
  [string] $Location = "westeurope",
  [string] $ExportsContainer = "exports",
  [string] $ExportsPrefix = "",                       # set later, once the export exists (command printed at the end)
  [string] $Owner = "alexandre.brethome@infineum.com",
  [string] $CostCenter = "CC-DnA",
  [string] $SupportGroup = "dna-run-team",
  [string] $ExpiryDate = "2027-03-31"
)
$ErrorActionPreference = "Stop"

# ---- names (storage: 3-24 lowercase letters and digits)
$exportStorage  = "stazeuaipfindev$NameSuffix"
$runtimeStorage = "stazeuaiprptdev$NameSuffix"
$appInsights    = "appi-azeu-aip-finops-report-dev"
$functionApp    = "func-azeu-aip-finops-report-dev-$NameSuffix"
foreach ($n in @($exportStorage, $runtimeStorage)) {
  if ($n.Length -gt 24) { throw "Storage name '$n' is over 24 characters; use a shorter -NameSuffix." }
}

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
az role assignment create --assignee-object-id $principalId --assignee-principal-type ServicePrincipal `
  --role "Storage Blob Data Reader" --scope "$exportsId/blobServices/default/containers/$ExportsContainer" | Out-Null

Write-Host "7/8 App settings"
$blobUrl = (az storage account show --name $exportStorage --resource-group $ResourceGroup --query primaryEndpoints.blob -o tsv).TrimEnd('/')
az functionapp config appsettings set --resource-group $ResourceGroup --name $functionApp --settings `
  "EXPORTS_ACCOUNT_URL=$blobUrl" "EXPORTS_CONTAINER=$ExportsContainer" "EXPORTS_PREFIX=$ExportsPrefix" `
  "AIP_SUBSCRIPTION_IDS=$subscriptionId" | Out-Null

Write-Host "8/8 Package and deploy (remote build installs requirements.txt)"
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
Write-Host "  1. Create the Cost Management export to that storage account and container (brief, section 5)."
Write-Host "  2. Then set its directory:"
Write-Host "     az functionapp config appsettings set -g $ResourceGroup -n $functionApp --settings EXPORTS_PREFIX=<directory>"
Write-Host "  3. Check the tags: ./scripts/check-tags.ps1"
Write-Host "  Note: the role assignment can take a few minutes to apply."
