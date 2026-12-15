"""One subscription, three environments: each environment's report covers only its own resources.

A resource's environment comes from its environment tag (mandatory in the tagging standard) or, failing that, from its
name's suffix as in the platform's naming (cosmos-azeu-aip-shd-aif-qa, POOL-AIP-DEV, func-azeu-aip-finops-prd;
storage accounts and container registries, whose names can't contain hyphens, end without one: azeuaipfinopsdev).
Rows of other environments, and rows whose environment can't be told, are left out of the report but counted, so the
report still reconciles: this environment + other environments + no environment = the export's total.
"""

from __future__ import annotations

import re
from collections import defaultdict

ALIASES = {
    "dev": "dev",
    "development": "dev",
    "qa": "qa",
    "prod": "prod",
    "prd": "prod",
    "production": "prod",
}
NAMES = ("dev", "qa", "prod")
_SUFFIX = re.compile(r"[-_](dev|development|qa|prod|prd|production)$", re.I)
_BARE_SUFFIX = re.compile(
    r"(dev|qa|prod|prd)$", re.I
)  # for names that can't contain hyphens
NO_HYPHEN_TYPES = (
    "microsoft.storage/storageaccounts",
    "microsoft.containerregistry/registries",
)


def normalise(value: str) -> str:
    """'DEV' -> 'dev', 'prd' -> 'prod'. Raises ValueError for anything else (the setting's check)."""
    v = (value or "").strip().lower()
    if v not in ALIASES:
        raise ValueError(
            f"REPORT_ENVIRONMENT must be dev, qa or prod (it is {value!r})"
        )
    return ALIASES[v]


def environment_of(row) -> str | None:
    """The row's environment: its environment tag (normalised; another value is kept as it is), else the resource
    name's suffix, else None."""
    tag = (row.tags.get("environment") or "").strip().lower()
    if tag:
        return ALIASES.get(tag, tag)
    name = row.resource_name or (
        row.resource_id.rstrip("/").rsplit("/", 1)[-1] if row.resource_id else ""
    )
    m = _SUFFIX.search(name or "")
    if not m and (row.resource_type or "").lower() in NO_HYPHEN_TYPES:
        m = _BARE_SUFFIX.search(name or "")
    return ALIASES[m.group(1).lower()] if m else None


def split(rows, environment: str, largest: int = 5):
    """(rows of this environment, summary). The summary has the included total, the totals left out by environment,
    the total with no environment and its largest resources."""
    kept, others, unknown, unknown_by_resource = (
        [],
        defaultdict(float),
        0.0,
        defaultdict(float),
    )
    for row in rows:
        env = environment_of(row)
        if env == environment:
            kept.append(row)
        elif env:
            others[env] += row.cost
        else:
            unknown += row.cost
            unknown_by_resource[
                row.resource_name or row.resource_id or "(no resource)"
            ] += row.cost
    ranked = sorted(unknown_by_resource.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[
        :largest
    ]
    summary = {
        "environment": environment,
        "included": round(sum(r.cost for r in kept), 2),
        "otherEnvironments": {k: round(v, 2) for k, v in sorted(others.items())},
        "noEnvironment": round(unknown, 2),
        "noEnvironmentLargest": [
            {"resource": k, "cost": round(v, 2)} for k, v in ranked
        ],
    }
    summary["exportTotal"] = round(
        summary["included"] + sum(others.values()) + unknown, 2
    )
    return kept, summary
