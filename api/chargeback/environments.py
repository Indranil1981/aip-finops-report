"""One subscription, three environments: each environment's report covers only its own resources.

A resource's environment comes from its environment tag (mandatory in the tagging standard) or, failing that, from its
name's suffix as in the platform's naming (cosmos-azeu-aip-shd-aif-qa, POOL-AIP-DEV, func-azeu-aip-finops-prd;
storage accounts and container registries, whose names can't contain hyphens, end without one: azeuaipfinopsdev).
Rows of other environments, and rows whose environment can't be told, are left out of the report but counted, so the
report still reconciles: this environment + other environments + no environment = the export's total.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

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


_HINT = re.compile(r"[-_](dev|development|qa|prod|prd|production)(?=$|[-_/])", re.I)


def name_environment(row) -> str | None:
    """The environment the resource's own name ends in (-dev, -qa, -prod), or None."""
    name = row.resource_name or (
        row.resource_id.rstrip("/").rsplit("/", 1)[-1] if row.resource_id else ""
    )
    m = _SUFFIX.search(name or "")
    if not m and (row.resource_type or "").lower() in NO_HYPHEN_TYPES:
        m = _BARE_SUFFIX.search(name or "")
    return ALIASES[m.group(1).lower()] if m else None


def likely_environment(row):
    """(environment, where) for a resource with no environment: its parent resource's name or its resource group's
    name ends in an environment, for example a child resource of srch-...-dev. (None, "") if nothing points to one."""
    parts = [x for x in (row.resource_id or "").split("/") if x]
    lowered = [x.lower() for x in parts]
    if "providers" in lowered:
        segments = parts[
            lowered.index("providers") + 1 : -1
        ]  # the parents in the resource ID, not the resource
        for seg in reversed(segments):
            m = _HINT.search(seg)
            if m:
                return ALIASES[m.group(1).lower()], f"parent {seg}"
    name = row.resource_name or ""
    if "/" in name:  # child names such as parent/child
        m = _HINT.search(name.rsplit("/", 1)[0])
        if m:
            return ALIASES[m.group(1).lower()], f"parent {name.rsplit('/', 1)[0]}"
    m = _HINT.search(row.resource_group or "")
    if m:
        return ALIASES[m.group(1).lower()], f"resource group {row.resource_group}"
    return None, ""


def split(rows, environment: str, largest: int = 5):
    """(rows of this environment, summary). The summary has the included total, the totals left out by environment,
    the total with no environment and its largest resources. Sums are exact (math.fsum), whatever the order of rows,
    and the rounded parts add up to the rounded export total: a cent of drift goes to the largest part left out (the
    included total must stay equal to the statement's)."""
    kept, others, unknown, unknown_by_resource, every = (
        [],
        defaultdict(list),
        [],
        defaultdict(list),
        [],
    )
    services = defaultdict(Counter)  # resource with no environment -> service -> cost
    likely = defaultdict(
        lambda: {"cost": [], "environment": "", "where": ""}
    )  # no environment, but a hint of one
    for row in rows:
        every.append(row.cost)
        env = environment_of(row)
        if env == environment:
            kept.append(row)
        elif env:
            others[env].append(row.cost)
        else:
            unknown.append(row.cost)
            name = row.resource_name or row.resource_id or "(no resource)"
            unknown_by_resource[name].append(row.cost)
            services[name][row.service_name or ""] += abs(row.cost)
            env_hint, where = likely_environment(row)
            if env_hint:
                likely[name]["cost"].append(row.cost)
                likely[name]["environment"], likely[name]["where"] = env_hint, where
    by_resource = {k: math.fsum(v) for k, v in unknown_by_resource.items()}
    ranked = sorted(by_resource.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:largest]
    summary = {
        "environment": environment,
        "included": round(math.fsum(r.cost for r in kept), 2),
        "otherEnvironments": {
            k: round(math.fsum(v), 2) for k, v in sorted(others.items())
        },
        "noEnvironment": round(math.fsum(unknown), 2),
        "noEnvironmentLargest": [
            {
                "resource": k,
                "service": services[k].most_common(1)[0][0] if services[k] else "",
                "cost": round(v, 2),
            }
            for k, v in ranked
        ],
        "exportTotal": round(math.fsum(every), 2),
        "noEnvironmentLikely": sorted(
            (
                {
                    "resource": k,
                    "environment": v["environment"],
                    "where": v["where"],
                    "cost": round(math.fsum(v["cost"]), 2),
                }
                for k, v in likely.items()
            ),
            key=lambda x: (-abs(x["cost"]), x["resource"]),
        ),
    }
    drift = round(
        summary["exportTotal"]
        - summary["included"]
        - sum(summary["otherEnvironments"].values())
        - summary["noEnvironment"],
        2,
    )
    if drift:
        parts = [(abs(v), k) for k, v in summary["otherEnvironments"].items()] + [
            (abs(summary["noEnvironment"]), "")
        ]
        _, key = max(parts)
        if key:
            summary["otherEnvironments"][key] = round(
                summary["otherEnvironments"][key] + drift, 2
            )
        else:
            summary["noEnvironment"] = round(summary["noEnvironment"] + drift, 2)
    return kept, summary
