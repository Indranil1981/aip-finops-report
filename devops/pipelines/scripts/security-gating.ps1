# Security gating: checks the open Azure DevOps Advanced Security alerts for the current branch, and fails the
# pipeline if any match the severity policy below. Taken from the platform's version (aip-acc-tender-response,
# devops/scripts/security-gating.ps1), itself based on:
# https://github.com/microsoft/GHAzDO-Resources/blob/main/src/pr-gating/CIGate.ps1
#
# One difference from the platform's version: dependency (CVE) alerts block at High and Critical only, as agreed
# for FinOps (the platform's version also blocks Medium). Code and secret policies are unchanged.

# Hardcoded alert types and severity policy
$alertTypes = @("dependency", "code", "secret")
$severityPolicy = @{
    "dependency" = @("critical", "high")                     # Not blocking: "medium", "low"
    "code"       = @("critical", "high", "medium", "error")  # Not blocking: "low", "note", "warning"
    "secret"     = @("high", "other")                        # Secret severity is always critical: filter by confidence
}

# Environment variables provided by Azure DevOps (MAPPED_ADO_PAT is the Advanced Security token)
$pat = ${env:MAPPED_ADO_PAT}
$orgUri = ${env:SYSTEM_COLLECTIONURI}
$orgName = $orgUri -replace "^https://dev.azure.com/|/$"
$project = ${env:SYSTEM_TEAMPROJECT}
$repositoryId = ${env:BUILD_REPOSITORY_ID}
$branch = ${env:BUILD_SOURCEBRANCH}

if (-not $pat) {
    Write-Host "##[error] MAPPED_ADO_PAT environment variable is not set."
    exit 1
}
if (-not $orgUri) {
    Write-Host "##[error] SYSTEM_COLLECTIONURI environment variable is not set."
    exit 1
}
if (-not $project) {
    Write-Host "##[error] SYSTEM_TEAMPROJECT environment variable is not set."
    exit 1
}
if (-not $repositoryId) {
    Write-Host "##[error] BUILD_REPOSITORY_ID environment variable is not set."
    exit 1
}
if (-not $branch) {
    Write-Host "##[error] BUILD_SOURCEBRANCH environment variable is not set."
    exit 1
}

Write-Host "Using org: $orgUri"
Write-Host "Using project: $project"
Write-Host "Using branch: $branch"
Write-Host "Using repositoryId: $repositoryId"

# Remove refs/heads/ if present
if ($branch -like "refs/heads/*") {
    $branch = $branch.Substring(11)
}
Write-Host "Normalized branch: $branch"

# Alerts - List API: https://learn.microsoft.com/en-us/rest/api/azure/devops/advancedsecurity/alerts/list
# (criteria.states = 1 means open alerts; criteria.alertType doesn't support several values, so all types are
# fetched and filtered below)
$urlAlerts = "https://advsec.dev.azure.com/$orgName/$project/_apis/Alert/repositories/$repositoryId/Alerts?top=500&orderBy=lastSeen&criteria.ref=$branch&criteria.states=1&api-version=7.2-preview.1"

# Disable .NET HTTP caching to avoid stale responses from a local cache
[System.Net.WebRequest]::DefaultCachePolicy = New-Object System.Net.Cache.RequestCachePolicy([System.Net.Cache.RequestCacheLevel]::NoCacheNoStore)

$headers = @{
    Authorization   = "Basic $([System.Convert]::ToBase64String([System.Text.Encoding]::ASCII.GetBytes(($pat.Contains(':') ? $pat : ":$pat"))))"
    'Cache-Control' = 'no-cache, no-store, must-revalidate'
    'Pragma'        = 'no-cache'
    'Expires'       = '0'
}

Write-Host "Final request URL: $urlAlerts"

try {
    $alertsResponse = Invoke-WebRequest -Uri $urlAlerts -Headers $headers -Method Get
} catch {
    # In PowerShell 7, Invoke-WebRequest disposes the response before the catch block runs, so the body is read
    # from $_.ErrorDetails.Message, which the cmdlet fills before disposal.
    $responseBody = $_.ErrorDetails.Message
    if ($responseBody) {
        Write-Host "##[error] Failed to retrieve Azure DevOps Security alerts: $($_.Exception.Message) Response body: $responseBody"
    } else {
        Write-Host "##[error] Failed to retrieve Azure DevOps Security alerts: $($_.Exception.Message)"
    }
    exit 1
}

if ($alertsResponse.StatusCode -ne 200) {
    Write-Host "##[error] Error getting alerts from Azure DevOps Advanced Security: $($alertsResponse.StatusCode) $($alertsResponse.StatusDescription)"
    exit 1
}

$alerts = ($alertsResponse.Content | ConvertFrom-Json).value

# Filter alerts by type and severity
$dependencyAlerts = 0
$codeAlerts = 0
$secretAlerts = 0

foreach ($alert in $alerts) {
    $alertType = $alert.alertType
    $severity = $alert.severity
    $firstSeen = $alert.firstSeenDate
    if (-not $firstSeen) { $firstSeen = "(none)" }
    $title = $alert.title -replace "\r|\n", " "
    if ($severity -eq $null) {
        $severity = "medium"
        Write-Host "##[warning] Severity not set for $alertType alert #$($alert.alertId) : $title. Defaulting to 'medium'."
    }
    $severityLower = $severity.ToLower()
    if ($severityPolicy[$alertType] -contains $severityLower) {
        Write-Host "##[error] $severity severity $alertType alert detected #$($alert.alertId) : $title violates policy (first seen: $firstSeen)."
        # Fetch the full alert details to display the proposed fix
        $urlAlertDetail = "https://advsec.dev.azure.com/$orgName/$project/_apis/Alert/repositories/$repositoryId/Alerts/$($alert.alertId)?ref=$branch&api-version=7.2-preview.1"
        try {
            $alertDetailResponse = Invoke-WebRequest -Uri $urlAlertDetail -Headers $headers -Method Get
            $alertDetail = $alertDetailResponse.Content | ConvertFrom-Json
            $fixMessages = @()
            foreach ($tool in $alertDetail.tools) {
                foreach ($rule in $tool.rules) {
                    if ($rule.description) {
                        $fixMessages += $rule.description
                    }
                }
            }
            if ($fixMessages.Count -gt 0) {
                Write-Host "Proposed fix for alert #$($alert.alertId):"
                foreach ($fix in $fixMessages) {
                    Write-Host "  $fix"
                }
            }
        } catch {
            Write-Host "##[warning] Could not retrieve fix details for alert #$($alert.alertId): $($_.Exception.Message)"
        }
        switch ($alertType) {
            "dependency" { $dependencyAlerts++ }
            "code" { $codeAlerts++ }
            "secret" { $secretAlerts++ }
        }
    } else {
        Write-Host "##[warning] $severity severity $alertType alert detected #$($alert.alertId) : $title is not in severity policy and will not fail the pipeline."
    }
}

if (($dependencyAlerts + $codeAlerts + $secretAlerts) -gt 0) {
    Write-Host "##[error] Security alert policy violation: dependency #: $dependencyAlerts / code #: $codeAlerts / secret #: $secretAlerts. Please fix or dismiss these alerts."
    exit 1
} else {
    Write-Host "No alert policy violations found - all is fine"
    exit 0
}
