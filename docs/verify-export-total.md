# Checking the export total

The report adds up the Cost Management (FOCUS) export it reads, and shows each step: the Summary's **Reconciliation**
table (from the export file's total down to this report and its parts) and the **Export check** sheet (the run folder,
each file with its rows and totals, and each day of the month by environment). Every table adds up by formula, and the
checks say Yes. These two ways of checking the figures don't depend on the report's code.

## 1. Against the export files

1. On the workbook's **Export check** sheet, note the **Run folder** and each file's **Written** time.
2. In the Azure portal, open the Function App's storage account, container `exports`, and that run folder. Check that the
   files' **Last modified** times are the same as **Written** (the export overwrites its run folder daily: a later write
   holds more days than the report read).
3. Download every file of the folder and `manifest.json` into, for example, `C:\temp\focus`.
4. Run this in PowerShell (no "--" in it, so it can be pasted):

```powershell
$Folder = 'C:\temp\focus'
$Month  = '2026-12'
$inv = [Globalization.CultureInfo]::InvariantCulture
$style = [Globalization.NumberStyles]::Float
$files = @(Get-ChildItem $Folder -File | Where-Object { $_.Name -match '\.csv(\.gz)?$' })
$rows = 0; $eff = 0.0; $bil = 0.0; $inMonth = 0.0; $other = 0.0; $bad = 0
foreach ($f in $files) {
    if ($f.Name -like '*.gz') {
        $in = [IO.File]::OpenRead($f.FullName)
        $gz = New-Object IO.Compression.GzipStream($in, [IO.Compression.CompressionMode]::Decompress)
        $text = (New-Object IO.StreamReader($gz)).ReadToEnd(); $gz.Close()
    } else { $text = [IO.File]::ReadAllText($f.FullName) }
    foreach ($r in ($text -split "`r?`n" | Where-Object { $_ } | ConvertFrom-Csv)) {
        $rows++
        $c = 0.0
        if ($r.EffectiveCost -and -not [double]::TryParse($r.EffectiveCost, $style, $inv, [ref]$c)) { $bad++ }
        $b = 0.0; [void][double]::TryParse($r.BilledCost, $style, $inv, [ref]$b)
        $eff += $c; $bil += $b
        if (([string]$r.ChargePeriodStart).StartsWith($Month)) { $inMonth += $c } else { $other += $c }
    }
}
$m = Get-Content (Join-Path $Folder 'manifest.json') -Raw | ConvertFrom-Json
'Files read:        ' + $files.Count + '   (manifest: ' + $m.blobCount + ')'
'Rows read:         ' + $rows + '   (manifest: ' + $m.dataRowCount + ')'
'EffectiveCost:     ' + $eff.ToString('0.00', $inv)
'  of which month:  ' + $inMonth.ToString('0.00', $inv)
'  other / no date: ' + $other.ToString('0.00', $inv)
'BilledCost:        ' + $bil.ToString('0.00', $inv)
'Costs not numbers: ' + $bad
```

5. Compare:
   - **Files read** and **Rows read** equal the manifest's numbers, and the **Export check** sheet's rows.
   - **EffectiveCost** equals the Reconciliation table's **Export file total**, and the Export check sheet's files'
     total.
   - **of which month** equals the Reconciliation table's **The month in the export** plus **less: rows of other
     subscriptions**; the Export check sheet's subscriptions table splits it by subscription, each marked in this
     report (AIP_SUBSCRIPTION_IDS) or not.
   - **BilledCost** is the same figure as the portal's "Actual cost" view; the report uses EffectiveCost (amortised).

## 2. Against Cost analysis, environment by environment

1. In Cost Management, open **Cost analysis** with the scope **the subscription**.
2. Set **Amortized cost** (the report's EffectiveCost), granularity **Daily**, and exactly the report's dates (the
   Summary, under the title: "dates covered").
3. Without a filter, each day equals the Export check sheet's **Every environment** for that day.
4. To check one environment, add the filter **Resource group name** with the environment's resource groups (names
   ending `-dev`, `-qa` or `-prod`): each day equals that environment's column. The report decides a resource's
   environment by its resource group first, so this filter matches it; cost with no resource group (for example the
   Azure DevOps organisation) is in the **Other or none** column.
5. The last day of a month-to-date report can be lower than Cost analysis shows later: the export ran before Cost
   Management completed that day. Compare closed days, or a closed month.

If any figure differs by even a cent, report which line (without the figures, if they're confidential).
