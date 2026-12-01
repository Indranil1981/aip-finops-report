<#
.SYNOPSIS
  Checks the tags on the AI Platform DEV resource groups, and on every resource in them, against the AI Platform
  Resource Tagging Standard v1.0 (with the shared-Foundry layout of the POC brief). Read-only: changes nothing.
  Prints one line per problem and exits with code 1 if there is any.

.EXAMPLE
  ./scripts/check-tags.ps1
  ./scripts/check-tags.ps1 -ResourceGroups RG-AZEU-AIP-SHD-DEV
#>
param(
  [string] $Subscription = "DT AI Platform",
  [string[]] $ResourceGroups = @("RG-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-ACC-DEV", "RG-AZEU-AIP-FINOPS-DEV")
)
$ErrorActionPreference = "Stop"

# Standard, section 2: eleven mandatory tags; nine of them are set on the resource group.
$groupLevel = @("platform", "workloadid", "environment", "owner", "costcenter", "criticality",
                "dataclassification", "supportgroup", "lifecyclestatus")
$mandatory  = $groupLevel + @("service", "sharedresource")
$standard   = $mandatory + @("agentid", "chargebackmodel", "expirydate", "managedby")   # the 15 tags the standard governs
$allowed = @{
  environment        = @("sandbox", "dev", "test", "preprod", "prod")
  criticality        = @("critical", "high", "medium", "low")
  dataclassification = @("public", "internal", "confidential", "restricted")
  lifecyclestatus    = @("pilot", "build", "live", "deprecated", "decommissioning")
  sharedresource     = @("true", "false")
  chargebackmodel    = @("shared-consumption", "platform-baseline")
}

$problems = New-Object System.Collections.Generic.List[object]
function Add-Problem([string] $group, [string] $name, [string] $issue) {
  $problems.Add([pscustomobject]@{ Group = $group; Name = $name; Issue = $issue })
}

# Tag names and values exactly as stored (case preserved), plus a check that names are lowercase.
function Get-Tags($tagObject, [string] $group, [string] $name) {
  $map = @{}
  if ($null -ne $tagObject) {
    foreach ($p in $tagObject.PSObject.Properties) {
      $key = $p.Name.ToLower()
      if ($key.StartsWith("hidden-") -or $standard -notcontains $key) { continue }   # Azure's own tags and other tags: not governed
      if ($p.Name -cne $key) { Add-Problem $group $name "tag name '$($p.Name)' must be lowercase ('$key')" }
      $map[$key] = [string] $p.Value
    }
  }
  return $map
}

function Test-Tags([hashtable] $t, [string[]] $required, [string] $group, [string] $name) {
  foreach ($k in $required) {
    if (-not $t.ContainsKey($k) -or [string]::IsNullOrWhiteSpace($t[$k])) { Add-Problem $group $name "missing tag '$k'" }
  }
  foreach ($k in @($t.Keys)) {
    $v = $t[$k]
    if ($k -ne "costcenter" -and $v -cne $v.ToLower()) { Add-Problem $group $name "value of '$k' is not lowercase: '$v'" }
    if ($allowed.ContainsKey($k) -and $allowed[$k] -notcontains $v.ToLower()) {
      Add-Problem $group $name "'$k' = '$v' is not an allowed value ($($allowed[$k] -join ', '))"
    }
  }
  if ($t.ContainsKey("owner") -and $t["owner"] -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') {
    Add-Problem $group $name "owner is not an email address: '$($t["owner"])'"
  }
  $needsExpiry = ($t["lifecyclestatus"] -in @("pilot", "decommissioning")) -or ($t["environment"] -eq "sandbox")
  if ($needsExpiry -and -not $t.ContainsKey("expirydate")) { Add-Problem $group $name "missing 'expirydate' (required for pilot, decommissioning and sandbox)" }
  if ($t.ContainsKey("expirydate") -and $t["expirydate"] -notmatch '^\d{4}-\d{2}-\d{2}$') {
    Add-Problem $group $name "expirydate must be YYYY-MM-DD: '$($t["expirydate"])'"
  }
}

az account set --subscription $Subscription
foreach ($rg in $ResourceGroups) {
  $groupJson = az group show --name $rg -o json 2>$null
  if (-not $groupJson) { Add-Problem $rg "(resource group)" "resource group not found"; continue }
  $groupTags = Get-Tags ($groupJson | ConvertFrom-Json).tags $rg "(resource group)"
  Test-Tags $groupTags $groupLevel $rg "(resource group)"

  $resources = az resource list --resource-group $rg -o json | ConvertFrom-Json
  Write-Host ("{0}: {1} resources" -f $rg, @($resources).Count)
  foreach ($r in $resources) {
    $t = Get-Tags $r.tags $rg $r.name
    Test-Tags $t $mandatory $rg $r.name

    # Resources carry their group's values (standard, section 5): flag any that differ.
    foreach ($k in $groupLevel) {
      if ($t.ContainsKey($k) -and $groupTags.ContainsKey($k) -and $t[$k] -ne $groupTags[$k]) {
        Add-Problem $rg $r.name "'$k' = '$($t[$k])' differs from its group ('$($groupTags[$k])')"
      }
    }
    # Shared resources and chargeback model (standard, sections 4.11 and 4.12).
    $shared = $t["workloadid"] -eq "platform-shared"
    if ($t["sharedresource"] -eq "true" -and -not $shared) { Add-Problem $rg $r.name "sharedresource = true, but workloadid isn't platform-shared" }
    if ($shared -and -not $t.ContainsKey("chargebackmodel")) { Add-Problem $rg $r.name "platform-shared resource without 'chargebackmodel'" }
    if ($t.ContainsKey("chargebackmodel") -and -not $shared) { Add-Problem $rg $r.name "'chargebackmodel' is only for platform-shared resources" }
    if ($t.ContainsKey("agentid") -and $shared) { Add-Problem $rg $r.name "'agentid' on a platform-shared resource" }
  }
}

Write-Host ""
if ($problems.Count -eq 0) {
  Write-Host "All tags are valid."
  exit 0
}
$problems | Sort-Object Group, Name | Format-Table -AutoSize -Wrap
Write-Host ("{0} problem(s) found." -f $problems.Count)
exit 1
