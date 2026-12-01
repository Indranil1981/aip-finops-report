<#
.SYNOPSIS
  Deploys one report workflow (Logic App) from a parameter file. One parameter file per report.

.EXAMPLE
  Copy-Item logicapp/parameters.monthly-dev.example.json logicapp/parameters.monthly-dev.json   # then edit it
  ./scripts/deploy-logicapp.ps1 -FunctionAppName func-azeu-aip-finops-report-dev-<suffix> `
    -ParametersFile logicapp/parameters.monthly-dev.json
#>
param(
  [Parameter(Mandatory)] [string] $FunctionAppName,
  [Parameter(Mandatory)] [string] $ParametersFile,
  [string] $Subscription = "DT AI Platform",
  [string] $ResourceGroup = "RG-AZEU-AIP-FINOPS-DEV"
)
$ErrorActionPreference = "Stop"
az account set --subscription $Subscription
$template = Join-Path $PSScriptRoot "..\logicapp\workflow.template.json"
$hostName = az functionapp show --resource-group $ResourceGroup --name $FunctionAppName --query defaultHostName -o tsv
$key = az functionapp keys list --resource-group $ResourceGroup --name $FunctionAppName --query functionKeys.default -o tsv

az deployment group create --resource-group $ResourceGroup --template-file $template `
  --parameters "@$ParametersFile" --parameters "functionUrl=https://$hostName" "functionKey=$key" `
  --query "properties.outputs" -o json

Write-Host ""
Write-Host "Next:"
Write-Host " - sendMode 'outlook': Azure portal > API connections > <workflow name>-office365 > Edit API connection > Authorize > Save."
Write-Host " - Run now: Azure portal > the Logic App > Overview > Run > Run."
