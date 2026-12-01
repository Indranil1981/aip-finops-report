"""Measured usage per use case for shared resources, from Azure Monitor (metrics and logs).

Signals (all documented by Microsoft):
  Cosmos DB      request units per container          metric TotalRequestUnits, dimension CollectionName
  AI Search      queries per index                     resource logs: OperationName "Query.Search", IndexName_s
  Log Analytics  billable data per source resource     _BilledSize by _ResourceId in the workspace's tables

Output, per shared resource name: {"signal": "...", "units": {usage key: amount}}. The engine maps usage keys
(container, index, resource ID) to use cases with rules.json "usageMapping". The Azure calls are a thin layer
(azure-monitor-query, managed identity); the aggregation below is plain Python and unit-tested.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import datetime, timedelta, timezone

SEARCH_QUERY = (
    'AzureDiagnostics | where ResourceProvider == "MICROSOFT.SEARCH" and OperationName == "Query.Search" '
    '| where Resource =~ "{name}" | summarize Units = count() by Key = tostring(IndexName_s)'
)
LAW_QUERY = (
    "union withsource = SourceTable * | where _IsBillable == true "
    "| summarize Units = sum(_BilledSize) by Key = tostring(_ResourceId)"
)


def period_bounds(period: str) -> tuple[datetime, datetime]:
    year, month = (int(x) for x in period.split("-"))
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = start + timedelta(days=calendar.monthrange(year, month)[1])
    return start, min(end, datetime.now(timezone.utc))


def resource_name(resource_id: str) -> str:
    return resource_id.rstrip("/").split("/")[-1]


def aggregate_rows(rows) -> dict:
    """Sums (key, units) rows into {key: units}, ignoring empty keys and non-positive amounts."""
    out = defaultdict(float)
    for key, units in rows:
        if key and units and float(units) > 0:
            out[str(key)] += float(units)
    return dict(out)


def aggregate_metric(metric_result, dimension: str) -> dict:
    """Sums an azure-monitor-query metrics result into {dimension value: total}."""
    out = defaultdict(float)
    for metric in getattr(metric_result, "metrics", []) or []:
        for series in getattr(metric, "timeseries", []) or []:
            meta = {str(k).lower(): v for k, v in (getattr(series, "metadata_values", {}) or {}).items()}
            key = meta.get(dimension.lower())
            if not key:
                continue
            out[str(key)] += sum((getattr(p, "total", 0) or 0) for p in (getattr(series, "data", []) or []))
    return {k: v for k, v in out.items() if v > 0}


def collect(settings, period: str, metrics_client=None, logs_client=None) -> tuple[dict, list]:
    """Returns (usage, notes). Each configured signal is collected independently; a failure is noted, not raised."""
    start, end = period_bounds(period)
    usage, notes = {}, []
    for rid in settings.usage_cosmos_account_ids:
        try:
            result = metrics_client.query_resource(rid, metric_names=["TotalRequestUnits"], timespan=(start, end),
                                                   granularity=timedelta(days=1), aggregations=["Total"],
                                                   filter="CollectionName eq '*'")
            usage[resource_name(rid)] = {"signal": "Cosmos DB request units per container",
                                         "units": aggregate_metric(result, "CollectionName")}
        except Exception as exc:  # pragma: no cover - needs Azure
            notes.append(f"Cosmos DB usage not collected for {resource_name(rid)}: {exc}")
    if settings.usage_law_workspace_id:
        for name in settings.usage_search_services:
            try:
                resp = logs_client.query_workspace(settings.usage_law_workspace_id, SEARCH_QUERY.format(name=name),
                                                   timespan=(start, end))
                rows = [(r[0], r[1]) for t in resp.tables for r in t.rows]
                usage[name] = {"signal": "AI Search queries per index", "units": aggregate_rows(rows)}
            except Exception as exc:  # pragma: no cover - needs Azure
                notes.append(f"AI Search usage not collected for {name}: {exc}")
        if settings.usage_law_resource_name:
            try:
                resp = logs_client.query_workspace(settings.usage_law_workspace_id, LAW_QUERY, timespan=(start, end))
                rows = [(r[0], r[1]) for t in resp.tables for r in t.rows]
                usage[settings.usage_law_resource_name] = {"signal": "Log Analytics billable data per source resource",
                                                           "units": aggregate_rows(rows)}
            except Exception as exc:  # pragma: no cover - needs Azure
                notes.append(f"Log Analytics usage not collected: {exc}")
    return usage, notes


def collect_from_env(settings, period: str) -> tuple[dict, list]:  # pragma: no cover - needs Azure
    if not (settings.usage_cosmos_account_ids or settings.usage_law_workspace_id):
        return {}, []
    from azure.identity import DefaultAzureCredential
    from azure.monitor.query import LogsQueryClient, MetricsQueryClient

    cred = DefaultAzureCredential()
    return collect(settings, period, MetricsQueryClient(cred), LogsQueryClient(cred))
