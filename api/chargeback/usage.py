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
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from .config import PROJECTS_KEY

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
    start = datetime(year, month, 1, tzinfo=UTC)
    end = start + timedelta(days=calendar.monthrange(year, month)[1])
    return start, min(end, datetime.now(UTC))


def resource_name(resource_id: str) -> str:
    return resource_id.rstrip("/").split("/")[-1]


def aggregate_rows(rows) -> dict:
    """Sums (key, units) rows into {key: units}, ignoring empty keys and non-positive amounts."""
    out = defaultdict(float)
    for key, units in rows:
        if key and units and float(units) > 0:
            out[str(key)] += float(units)
    return dict(out)


def aggregate_metric(
    metric_result, dimension, value: str = "total", metric_name: str = ""
) -> dict:
    """Sums an azure-monitor-query metrics result into {key: sum of the data points' value}. dimension: one name, or
    several (for example ("DatabaseName", "CollectionName")), whose values are joined with "/" (a missing value is
    left out). value: the aggregation to sum ("total", "maximum"); metric_name: only that metric, if given."""
    dims = (dimension,) if isinstance(dimension, str) else tuple(dimension)
    out = defaultdict(float)
    for metric in getattr(metric_result, "metrics", []) or []:
        if (
            metric_name
            and str(getattr(metric, "name", "")).lower() != metric_name.lower()
        ):
            continue
        for series in getattr(metric, "timeseries", []) or []:
            meta = {
                str(k).lower(): v
                for k, v in (getattr(series, "metadata_values", {}) or {}).items()
            }
            key = "/".join(str(meta[d.lower()]) for d in dims if meta.get(d.lower()))
            if not key:
                continue
            out[str(key)] += sum(
                (getattr(p, value, 0) or 0) for p in (getattr(series, "data", []) or [])
            )
    return {k: v for k, v in out.items() if v > 0}


SHARED_TYPES = {
    "microsoft.documentdb/databaseaccounts": "cosmos",
    "microsoft.search/searchservices": "search",
    "microsoft.cognitiveservices/accounts": "foundry",
    "microsoft.cognitiveservices/accounts/projects": "foundry",
}


def discover_shared(rows, project_tag: str = "project") -> dict:
    """The shared resources to measure, from the cost data: resources tagged workloadid = platform-shared and
    chargebackmodel = shared-consumption (tagging standard, section 4.12), by kind; and any Foundry resource whose
    charges carry Foundry's project tag, whatever its own tags (its projects' tags decide who pays). Rows are this
    report's environment only, so each environment finds its own.
    {"cosmos": [resource IDs], "search": [names], "foundry": [resource IDs]}"""
    found = {"cosmos": {}, "search": {}, "foundry": {}}
    for row in rows:
        kind = SHARED_TYPES.get((row.resource_type or "").lower())
        tags = {k: str(v).strip().lower() for k, v in (row.tags or {}).items()}
        rid = row.resource_id or ""
        if kind == "foundry":
            cut = rid.lower().find(
                "/projects/"
            )  # a project's ID -> its Foundry resource's
            rid = rid[:cut] if cut >= 0 else rid
            if tags.get(project_tag):
                found["foundry"].setdefault(rid.lower(), rid)
                continue
        if (
            not kind
            or tags.get("workloadid") != "platform-shared"
            or tags.get("chargebackmodel") != "shared-consumption"
        ):
            continue
        found[kind].setdefault(
            rid.lower(), resource_name(rid) if kind == "search" else rid
        )
    return {k: sorted(v.values()) for k, v in found.items()}


SEARCH_API = "2024-07-01"


def index_sizes(service: str, get_json) -> dict:
    """{index name: bytes} for one AI Search service: each index's storage plus its vector index (the service's
    partition capacity is what indexes occupy). get_json(url) calls the service with the app's identity."""
    base = f"https://{service}.search.windows.net"
    names = [
        i["name"]
        for i in get_json(f"{base}/indexes?api-version={SEARCH_API}&$select=name").get(
            "value", []
        )
    ]
    sizes = {}
    for name in names:
        stats = get_json(
            f"{base}/indexes/{quote(name, safe='')}/stats?api-version={SEARCH_API}"
        )
        sizes[name] = (stats.get("storageSize") or 0) + (
            stats.get("vectorIndexSize") or 0
        )
    return sizes


AUTOSCALE_RATE = (
    1.5  # autoscale RU/s are billed at 1.5 times the standard (manual) rate
)


def billed_capacity(metric_result, dims=("DatabaseName", "CollectionName")) -> dict:
    """{database/container: billed throughput weight} from the ProvisionedThroughput and AutoscaleMaxThroughput metrics
    at hourly grain. ProvisionedThroughput is the RU/s billed each hour (manual: the RU/s set; autoscale: the highest
    RU/s scaled to in the hour); summed over the hours it gives RU/s-hours, and autoscale containers (those with an
    AutoscaleMaxThroughput) are weighted by the autoscale rate, as the throughput meter bills them."""
    hours = aggregate_metric(metric_result, dims, "maximum", "ProvisionedThroughput")
    autoscale = aggregate_metric(
        metric_result, dims, "maximum", "AutoscaleMaxThroughput"
    )
    return {
        k: v * (AUTOSCALE_RATE if autoscale.get(k) else 1.0) for k, v in hours.items()
    }


def short_reason(exc: BaseException, access_hint: str = "", host: str = "") -> str:
    """One plain reason for a note in the report; the full error goes to the log. Recognises the usual causes.
    For a certificate failure, host (the API called) lets it name who issued the certificate actually received."""
    names = {c.__name__ for c in type(exc).__mro__}
    text = str(exc)
    status = getattr(exc, "status_code", None)
    if (
        names & {"SSLError", "SSLCertVerificationError"}
        or "CERTIFICATE_VERIFY_FAILED" in text
    ):
        from chargeback import tls

        issuer = tls.issuer_of(host) if host else None
        received = (
            f" (the certificate received from {host} was issued by '{issuer}')"
            if issuer
            else ""
        )
        if tls.STATUS["extraCertificates"]:
            return (
                "certificate check failed although the company certificate is loaded"
                + received
            )
        return (
            "the company proxy's certificate isn't trusted; add it to api/certs"
            + received
        )
    if (
        status in (401, 403)
        or names & {"ClientAuthenticationError", "CredentialUnavailableError"}
        or any(
            w in text
            for w in ("AuthorizationFailed", "InsufficientAccessError", "Forbidden")
        )
    ):
        return "access refused" + (
            f": the app's identity needs {access_hint}" if access_hint else ""
        )
    if any(w in text for w in ("BadArgumentError", "SemanticError", "SyntaxError")):
        return "Log Analytics rejected the query"
    if status == 404 or any(
        w in text for w in ("ResourceNotFound", "WorkspaceNotFound", "PathNotFound")
    ):
        return "not found: check the USAGE_* settings"
    if (
        names
        & {
            "ServiceRequestError",
            "ServiceResponseError",
            "ConnectionError",
            "TimeoutError",
            "gaierror",
        }
        or "timed out" in text
    ):
        return "Azure Monitor couldn't be reached"
    return type(exc).__name__


def _not_collected(
    notes: list, what: str, exc: BaseException, access_hint: str, host: str = ""
) -> None:
    notes.append(
        f"{what} usage not collected ({short_reason(exc, access_hint, host)}); the platform keeps its cost this "
        "month."
    )
    log.warning(
        "%s usage not collected (%s): %s", what, type(exc).__name__, exc, exc_info=exc
    )


def _rows(resp, notes: list, what: str) -> list:
    """Rows from a logs query; a partial result (data plus an error) keeps its data, with a short note."""
    tables = getattr(resp, "tables", None)
    if tables is None:
        tables = getattr(resp, "partial_data", None) or []
        error = getattr(resp, "partial_error", None)
        notes.append(
            f"{what} usage partially collected; its cost was split by the usage that was read."
        )
        log.warning("%s usage partially collected: %s", what, error)
    return [(r[0], r[1]) for t in tables for r in t.rows]


COSMOS_MAX_SERIES = 1000  # database/container pairs per account read from Azure Monitor (its default is 10)
PROJECTS_API = "https://management.azure.com{account}/projects?api-version=2025-06-01"


def list_projects(account_id: str, get_json) -> dict:
    """{project name: {"internal": internal ID without dashes, "tags": the project's own tags}} for one Foundry account
    (Azure Resource Manager, read-only). Each use case's project carries its use case's tags (workloadid, and agentid
    for an agent's project), as every resource does: the report reads them, so no list is kept anywhere. The agent
    service names a project's Cosmos DB containers after its internal ID. get_json(url) returns the parsed response;
    nextLink pages are followed."""
    projects, url = {}, PROJECTS_API.format(account=account_id.rstrip("/"))
    while url:
        page = get_json(url)
        for p in page.get("value", []):
            name = str(p.get("name", "")).split("/")[-1].lower()
            if not name:
                continue
            internal = (
                str((p.get("properties") or {}).get("internalId") or "")
                .replace("-", "")
                .lower()
            )
            tags = {
                str(k).strip().lower(): str(v).strip()
                for k, v in (p.get("tags") or {}).items()
            }
            projects[name] = {"internal": internal, "tags": tags}
        url = page.get("nextLink")
    return projects


def collect(
    settings,
    period: str,
    metrics_client=None,
    logs_client=None,
    projects_lister=None,
    index_reader=None,
) -> tuple[dict, list]:
    """Returns (usage, notes). Each configured signal is collected independently; a failure is noted, not raised."""
    start, end = period_bounds(period)
    usage, notes = {}, []
    for rid in settings.usage_cosmos_account_ids:
        try:
            # max_results: with a filter, Azure Monitor returns only the top 10 series unless told otherwise
            result = metrics_client.query_resource(
                rid,
                metric_names=["TotalRequestUnits"],
                timespan=(start, end),
                granularity=timedelta(days=1),
                aggregations=["Total"],
                filter="DatabaseName eq '*' and CollectionName eq '*'",
                max_results=COSMOS_MAX_SERIES,
            )
            consumed = aggregate_metric(result, ("DatabaseName", "CollectionName"))
            usage[resource_name(rid)] = {
                "signal": "Cosmos DB request units consumed per database and container",
                "units": consumed,
            }
        except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
            _not_collected(
                notes,
                f"Cosmos DB ({resource_name(rid)})",
                exc,
                "Monitoring Reader on the Cosmos DB account",
                "management.azure.com",
            )
            continue
        # The account is billed for the throughput each container reserves, used or not: split by that when available.
        try:
            capacity = billed_capacity(
                metrics_client.query_resource(
                    rid,
                    metric_names=["ProvisionedThroughput", "AutoscaleMaxThroughput"],
                    timespan=(start, end),
                    granularity=timedelta(hours=1),
                    aggregations=["Maximum"],
                    filter="DatabaseName eq '*' and CollectionName eq '*'",
                    max_results=COSMOS_MAX_SERIES,
                )
            )
        except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
            capacity = {}
            notes.append(
                f"Cosmos DB ({resource_name(rid)}) billed throughput not read ({short_reason(exc)}); "
                "split by request units consumed instead."
            )
            log.warning(
                "Cosmos DB billed throughput not read (%s): %s",
                type(exc).__name__,
                exc,
                exc_info=exc,
            )
        if capacity:
            usage[resource_name(rid)] = {
                "signal": "Cosmos DB billed throughput per database and container "
                "(RU/s-hours; autoscale at 1.5x)",
                "units": capacity,
                "consumed": consumed,
            }
    # AI Search: by index size when the service can be read (its cost is fixed capacity, which indexes occupy); else
    # by search queries per index from its logs; else the platform keeps it. Each fallback is noted with its reason.
    for name in settings.usage_search_services:
        if index_reader:
            try:
                sizes = index_reader(name)
                usage[name] = {
                    "signal": "AI Search index storage (bytes, vectors included)",
                    "units": {k: v for k, v in sizes.items() if v and v > 0},
                }
                continue
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                then = (
                    "split by search queries instead"
                    if settings.usage_law_workspace_id
                    else "kept by the platform"
                )
                notes.append(
                    f"AI Search ({name}) index sizes not read "
                    f"({short_reason(exc, 'Search Service Contributor on the search service')}); {then}."
                )
                log.warning(
                    "AI Search index sizes not read (%s): %s",
                    type(exc).__name__,
                    exc,
                    exc_info=exc,
                )
        if settings.usage_law_workspace_id:
            try:
                resp = logs_client.query_workspace(
                    settings.usage_law_workspace_id,
                    SEARCH_QUERY.format(name=name),
                    timespan=(start, end),
                )
                rows = _rows(resp, notes, f"AI Search ({name})")
                usage[name] = {
                    "signal": "AI Search queries per index",
                    "units": aggregate_rows(rows),
                }
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                _not_collected(
                    notes,
                    f"AI Search ({name})",
                    exc,
                    "Log Analytics Reader on the workspace",
                    "api.loganalytics.io",
                )
    if settings.usage_law_workspace_id:
        if settings.usage_law_resource_name:
            try:
                resp = logs_client.query_workspace(
                    settings.usage_law_workspace_id, LAW_QUERY, timespan=(start, end)
                )
                rows = _rows(resp, notes, "Log Analytics")
                usage[settings.usage_law_resource_name] = {
                    "signal": "Log Analytics billable data per source resource",
                    "units": aggregate_rows(rows),
                }
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                _not_collected(
                    notes,
                    "Log Analytics",
                    exc,
                    "Log Analytics Reader on the workspace",
                    "api.loganalytics.io",
                )
    cosmos = [
        usage[resource_name(rid)]
        for rid in settings.usage_cosmos_account_ids
        if resource_name(rid) in usage
    ]
    if projects_lister and getattr(settings, "usage_foundry_account_ids", ()):
        projects, all_read = {}, True
        for account in settings.usage_foundry_account_ids:
            try:
                projects.update(projects_lister(account))
            except Exception as exc:  # noqa: BLE001 - noted for the report, details logged
                all_read = False
                notes.append(
                    f"Foundry projects of {resource_name(account)} not read ({short_reason(exc, 'Reader')}); "
                    "their model cost and agent storage can't be matched to use cases, so they await mapping."
                )
                log.warning(
                    "Foundry projects of %s not read (%s): %s",
                    account,
                    type(exc).__name__,
                    exc,
                    exc_info=exc,
                )
        if all_read:  # partly read: no tags at all, so no project is taken for untagged by mistake
            usage[PROJECTS_KEY] = {
                "signal": "Foundry projects and their tags (Azure Resource Manager)",
                "projects": {name: info["tags"] for name, info in projects.items()},
            }
        for entry in cosmos:
            entry["projects"] = {
                info["internal"]: name
                for name, info in projects.items()
                if info["internal"]
            }
    return usage, notes


def collect_from_env(
    settings, period: str
) -> tuple[dict, list]:  # pragma: no cover - needs Azure
    if not (
        settings.usage_cosmos_account_ids
        or settings.usage_law_workspace_id
        or getattr(settings, "usage_foundry_account_ids", ())
    ):
        return {}, []
    from azure.identity import DefaultAzureCredential
    from azure.monitor.query import LogsQueryClient, MetricsQueryClient

    cred = DefaultAzureCredential()

    def getter(scope):
        def get_json(url):
            import requests  # the Azure SDK's own dependency; uses REQUESTS_CA_BUNDLE

            token = cred.get_token(scope).token
            resp = requests.get(
                url, headers={"Authorization": f"Bearer {token}"}, timeout=30
            )
            resp.raise_for_status()
            return resp.json()

        return get_json

    arm, search = (
        getter("https://management.azure.com/.default"),
        getter("https://search.azure.com/.default"),
    )
    return collect(
        settings,
        period,
        MetricsQueryClient(cred),
        LogsQueryClient(cred),
        projects_lister=lambda account: list_projects(account, arm),
        index_reader=lambda service: index_sizes(service, search),
    )
