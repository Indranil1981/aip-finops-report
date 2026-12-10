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
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

log = logging.getLogger("aip.finops.report")

SEARCH_QUERY = (
    'AzureDiagnostics | where ResourceProvider == "MICROSOFT.SEARCH" and OperationName == "Query.Search" '
    '| where Resource =~ "{name}" | summarize Units = count() by Key = tostring(IndexName_s)'
)
# Billable data per source resource, as in Microsoft's "Analyze usage in a Log Analytics workspace" (find ... project):
# project keeps only the standard columns, so no table's own columns can clash (union ... withsource = SourceTable
# failed on a workspace where a table already has a SourceTable column). The month is passed as the query's timespan.
LAW_QUERY = (
    "find where _IsBillable == true project _ResourceId, _BilledSize "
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


def short_reason(exc: BaseException, access_hint: str = "", host: str = "") -> str:
    """One plain reason for a note in the report; the full error goes to the log. Recognises the usual causes.
    For a certificate failure, host (the API called) lets it name who issued the certificate actually received."""
    names = {c.__name__ for c in type(exc).__mro__}
    text = str(exc)
    status = getattr(exc, "status_code", None)
    if names & {"SSLError", "SSLCertVerificationError"} or "CERTIFICATE_VERIFY_FAILED" in text:
        from chargeback import tls
        issuer = tls.issuer_of(host) if host else None
        received = f" (the certificate received from {host} was issued by '{issuer}')" if issuer else ""
        if tls.STATUS["extraCertificates"]:
            return "certificate check failed although the company certificate is loaded" + received
        return "the company proxy's certificate isn't trusted; add it to api/certs" + received
    if status in (401, 403) or names & {"ClientAuthenticationError", "CredentialUnavailableError"} or \
            any(w in text for w in ("AuthorizationFailed", "InsufficientAccessError", "Forbidden")):
        return "access refused" + (f": the app's identity needs {access_hint}" if access_hint else "")
    if any(w in text for w in ("BadArgumentError", "SemanticError", "SyntaxError")):
        return "Log Analytics rejected the query"
    if status == 404 or any(w in text for w in ("ResourceNotFound", "WorkspaceNotFound", "PathNotFound")):
        return "not found: check the USAGE_* settings"
    if names & {"ServiceRequestError", "ServiceResponseError", "ConnectionError", "TimeoutError", "gaierror"} or \
            "timed out" in text:
        return "Azure Monitor couldn't be reached"
    return type(exc).__name__


def _not_collected(notes: list, what: str, exc: BaseException, access_hint: str, host: str = "") -> None:
    notes.append(f"{what} usage not collected ({short_reason(exc, access_hint, host)}); its cost was split by the agreed "
                 "rule.")
    log.warning("%s usage not collected (%s): %s", what, type(exc).__name__, exc, exc_info=exc)


def _rows(resp, notes: list, what: str) -> list:
    """Rows from a logs query; a partial result (data plus an error) keeps its data, with a short note."""
    tables = getattr(resp, "tables", None)
    if tables is None:
        tables = getattr(resp, "partial_data", None) or []
        error = getattr(resp, "partial_error", None)
        notes.append(f"{what} usage partially collected; the rest of its cost was split by the agreed rule.")
        log.warning("%s usage partially collected: %s", what, error)
    return [(r[0], r[1]) for t in tables for r in t.rows]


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
        except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
            _not_collected(notes, f"Cosmos DB ({resource_name(rid)})", exc, "Monitoring Reader on the Cosmos DB account",
                           "management.azure.com")
    if settings.usage_law_workspace_id:
        for name in settings.usage_search_services:
            try:
                resp = logs_client.query_workspace(settings.usage_law_workspace_id, SEARCH_QUERY.format(name=name),
                                                   timespan=(start, end))
                rows = _rows(resp, notes, f"AI Search ({name})")
                usage[name] = {"signal": "AI Search queries per index", "units": aggregate_rows(rows)}
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                _not_collected(notes, f"AI Search ({name})", exc, "Log Analytics Reader on the workspace",
                               "api.loganalytics.io")
        if settings.usage_law_resource_name:
            try:
                resp = logs_client.query_workspace(settings.usage_law_workspace_id, LAW_QUERY, timespan=(start, end))
                rows = _rows(resp, notes, "Log Analytics")
                usage[settings.usage_law_resource_name] = {"signal": "Log Analytics billable data per source resource",
                                                           "units": aggregate_rows(rows)}
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                _not_collected(notes, "Log Analytics", exc, "Log Analytics Reader on the workspace", "api.loganalytics.io")
    return usage, notes


def collect_from_env(settings, period: str) -> tuple[dict, list]:  # pragma: no cover - needs Azure
    if not (settings.usage_cosmos_account_ids or settings.usage_law_workspace_id):
        return {}, []
    from azure.identity import DefaultAzureCredential
    from azure.monitor.query import LogsQueryClient, MetricsQueryClient

    cred = DefaultAzureCredential()
    return collect(settings, period, MetricsQueryClient(cred), LogsQueryClient(cred))
