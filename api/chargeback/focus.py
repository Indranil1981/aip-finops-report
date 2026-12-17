"""Reads rows of a Cost Management FOCUS export and normalises what the chargeback needs.

Only standard FOCUS columns are used (plus x_ResourceGroupName, a Microsoft extension), so the code keeps
working across export schema versions.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
from dataclasses import dataclass

GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


@dataclass(frozen=True)
class CostRow:
    period: str  # YYYY-MM, from ChargePeriodStart
    cost: float  # EffectiveCost or BilledCost
    currency: str
    subscription_id: str  # lower-case GUID, from SubAccountId
    resource_id: str
    resource_name: str
    resource_type: str
    service_name: str
    resource_group: str
    charge_category: str
    tags: dict  # keys lower-cased; values stripped
    day: str = ""  # YYYY-MM-DD, from ChargePeriodStart (when the export gives it)
    resource_type_name: str = (
        ""  # the export's readable ResourceType ("Azure Cosmos DB account"), for people
    )
    subscription_name: str = (
        ""  # the export's SubAccountName (the subscription's name), for people
    )


def parse_tags(raw) -> dict:
    """Tags arrive as a JSON object string. Also accepts a dict, empty values, or JSON without braces."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        text = str(raw).strip()
        if not text or text in ("{}", "null"):
            return {}
        if not text.startswith("{"):
            text = "{" + text + "}"
        try:
            items = json.loads(text).items()
        except (ValueError, AttributeError):
            return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in items if v is not None}


def _num(value) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _subscription(value) -> str:
    m = GUID.search(str(value or ""))
    return m.group(0).lower() if m else ""


def type_from_id(resource_id: str) -> str:
    """The Azure Resource Manager type from a resource ID, lower case: .../providers/Microsoft.DocumentDB/databaseAccounts/x
    -> microsoft.documentdb/databaseaccounts; nested: .../accounts/a/projects/p -> microsoft.cognitiveservices/accounts/projects.
    "" when the ID has no provider part."""
    rid = (resource_id or "").strip().strip("/")
    i = rid.lower().rfind("/providers/")
    if i < 0:
        return ""
    parts = rid[i + len("/providers/") :].split("/")
    if len(parts) < 3:
        return ""
    return "/".join([parts[0]] + parts[1::2][: (len(parts) - 1) // 2]).lower()


def resource_type(rec: dict) -> str:
    """The resource's Azure Resource Manager type, as a code (microsoft.documentdb/databaseaccounts). FOCUS's ResourceType
    is a display name ("Azure Cosmos DB account"), so Microsoft puts the code in x_ResourceType; without it, the type comes
    from the resource ID, and only then from ResourceType."""
    code = str(rec.get("x_ResourceType") or "").strip()
    return (
        code
        or type_from_id(str(rec.get("ResourceId") or ""))
        or str(rec.get("ResourceType") or "").strip()
    ).lower()


def to_row(rec: dict, cost_column: str) -> CostRow | None:
    start = str(rec.get("ChargePeriodStart") or "")
    if len(start) < 7:
        return None
    return CostRow(
        period=start[:7],
        day=start[:10] if len(start) >= 10 else "",
        cost=_num(rec.get(cost_column)),
        currency=str(rec.get("BillingCurrency") or ""),
        subscription_id=_subscription(rec.get("SubAccountId")),
        resource_id=str(rec.get("ResourceId") or ""),
        resource_name=str(rec.get("ResourceName") or ""),
        resource_type=resource_type(rec),
        service_name=str(rec.get("ServiceName") or ""),
        resource_group=str(rec.get("x_ResourceGroupName") or ""),
        charge_category=str(rec.get("ChargeCategory") or ""),
        tags=parse_tags(rec.get("Tags")),
        resource_type_name=str(rec.get("ResourceType") or "").strip(),
        subscription_name=str(rec.get("SubAccountName") or "").strip(),
    )


def read_records(name: str, data: bytes):
    """Yields dict records from one export file: CSV, gzip CSV, or Parquet (Parquet needs pyarrow)."""
    lower = name.lower()
    if lower.endswith(".parquet"):
        try:
            import pyarrow.parquet as pq  # installed in Azure via requirements.txt
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise RuntimeError("Parquet exports need the pyarrow package") from exc
        table = pq.read_table(io.BytesIO(data))
        yield from table.to_pylist()
        return
    if lower.endswith(".gz"):
        data = gzip.decompress(data)
    text = data.decode("utf-8-sig")
    yield from csv.DictReader(io.StringIO(text))


def is_data_file(name: str) -> bool:
    lower = name.lower()
    return lower.endswith((".csv", ".csv.gz", ".parquet"))
