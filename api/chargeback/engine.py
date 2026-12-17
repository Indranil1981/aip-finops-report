"""Builds the chargeback report for one month from normalised cost rows.

Classification follows the AI Platform Resource Tagging Standard v1.0:
- workloadid = <use case>                                  -> direct cost of that use case
- workloadid = platform-shared, chargebackmodel = shared-consumption -> shared pool, split between use cases
- workloadid = platform-shared, chargebackmodel = platform-baseline  -> kept by the platform
- workloadid = platform-shared with a Foundry project tag mapped in rules.json -> direct cost of that use case,
  per agent when Foundry also tags the agent (agent.name, from November 2026)
  (one Foundry project per use case on a shared Foundry resource; the project tag is a Foundry preview feature)
- no valid workloadid                                      -> unattributed (shown on the tag compliance view)

The statement always reconciles: use cases + platform baseline + kept by the platform + awaiting mapping + unattributed
= total. Shared cost is charged by measured usage only; there's no rule.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime

from .config import (
    PLATFORM_BASELINE,
    PLATFORM_SHARED,
    PLATFORM_TARGET,
    PROJECTS_KEY,
    SHARED_CONSUMPTION,
    SHARED_TARGET,
    Rules,
)
from .environments import ALIASES, NAMES, group_environment, name_environment
from .focus import CostRow

ROUND = 2
NO_AGENT = "(not agent-specific)"  # a use case's resources without an agentid tag
NO_AGENTS = "(no agents)"  # a use case none of whose resources carries an agentid tag
NO_WORKLOAD = "(no workloadid)"
FOUNDRY_TYPE = "microsoft.cognitiveservices/accounts"
NO_PROJECT = "(no project)"  # a Foundry resource's usage without a project
APP_TYPE = "microsoft.app/containerapps"
APP_ENVIRONMENT_TYPES = ("microsoft.app/managedenvironments",)
ENDPOINT_TYPE = "microsoft.network/privateendpoints"
LOAD_BALANCER_TYPE = "microsoft.network/loadbalancers"
SUBRESOURCES = (
    "blob",
    "dfs",
    "file",
    "queue",
    "table",
    "web",
    "vault",
    "sql",
    "registry",
    "account",
    "searchservice",
)
# Why a shared resource with no per-consumer usage is kept by the platform, by resource type.
KEPT_REASONS = {
    APP_TYPE: "a shared app (for example the MCP server): requests per caller aren't recorded yet, so the platform keeps it "
    "until they are",
    "microsoft.containerregistry/registries": "platform tooling: image pulls per consumer aren't recorded, so the platform "
    "keeps it",
    "microsoft.keyvault/vaults": "platform tooling: operations per consumer aren't recorded, so the platform keeps it",
    "microsoft.storage/storageaccounts": "shared storage: usage per consumer isn't recorded, so the platform keeps it",
}
MEASURABLE = {
    "microsoft.search/searchservices": "AI Search",
    "microsoft.documentdb/databaseaccounts": "Cosmos DB",
    "microsoft.operationalinsights/workspaces": "Log Analytics",
}
DEFAULT_KEPT_REASON = "no usage per consumer is recorded for this resource, so the platform keeps it until it is"
FIXES = {
    "microsoft.search/searchservices": "Name each index <workloadid>-<purpose> (tagging standard, section 5.2), or map it to "
    "its use case in rules.json (usageMapping).",
    "microsoft.documentdb/databaseaccounts": "Name databases aip-<workloadid> or containers <workloadid>-<purpose> (naming "
    "convention, README), or map them in rules.json (usageMapping).",
    "microsoft.operationalinsights/workspaces": "Tag each source resource with its workloadid, or map it in rules.json "
    "(usageMapping).",
    FOUNDRY_TYPE: "Tag each Foundry project with its use case's workloadid (and agentid for an agent's project), as "
    "every resource is tagged: the report reads the project's own tags.",
    ENDPOINT_TYPE: "Name the endpoint pe-<resource name>, with -<subresource> where needed, so it follows the resource it "
    "serves.",
}
DEFAULT_FIX = "Map the usage items to their use case in rules.json (usageMapping)."


def _list_names(values, limit: int = 3) -> str:
    ranked = sorted(values)
    more = f", and {len(ranked) - limit} more" if len(ranked) > limit else ""
    return ", ".join(ranked[:limit]) + more


_MANAGEDBY = re.compile(r"^[a-z0-9-]+:[A-Za-z0-9._/-]+$")


def _check_tags(row, tags: dict, std: dict, findings, today: date) -> None:
    """Checks one cost row's tags against the tagging standard (rules.json tagStandard): values outside the allowed
    lists, tags that contradict each other, a missing or past expiry date. Findings are called out, never fixed."""
    if not std:
        return
    name = row.resource_name or row.resource_id or "(no resource)"

    def add(kind, tag, value):
        f = findings[(kind, tag, value)]
        f["cost"] += row.cost
        f["resources"].add(name)
        f["byResource"][name] += row.cost
        f["groups"].setdefault(name, row.resource_group or "")

    allowed = std.get("allowedValues", {})
    env_tag = (tags.get("environment") or "").strip().lower()
    from_group = group_environment(row)
    against_group = bool(
        env_tag and from_group and ALIASES.get(env_tag, env_tag) != from_group
    )
    for tag, values in allowed.items():
        v = (tags.get(tag) or "").strip()
        if tag == "environment" and against_group:
            continue  # called out once, below, as contradicting the resource group
        if v and v.lower() not in values:
            add("value", tag, v)
        elif v and v != v.lower():
            add("case", tag, v)
    registered = set(std.get("registeredUseCases", []))
    w = (tags.get("workloadid") or "").strip().lower()
    if w and registered and w not in registered and w != PLATFORM_SHARED:
        add("value", "workloadid", w)
    agent = (tags.get("agentid") or "").strip().lower()
    if agent and w in registered:
        agents = std.get("agents", {}).get(w)
        if not agents or agent not in agents:
            add("agent", "agentid", f"{agent}|{w}")
    cc = (tags.get("costcenter") or "").strip()
    platform_cc = std.get("platformCostCenter", "")
    if w == PLATFORM_SHARED and platform_cc and cc and cc != platform_cc:
        add("platform-cc", "costcenter", cc)
    shared = (tags.get("sharedresource") or "").strip().lower()
    if w == PLATFORM_SHARED and shared == "false":
        add("shared-flag", "sharedresource", "false|platform-shared")
    elif w and w != PLATFORM_SHARED and shared == "true":
        add("shared-flag", "sharedresource", f"true|{w}")
    model = (tags.get("chargebackmodel") or "").strip()
    if model and w and w != PLATFORM_SHARED:
        add("model-on-use-case", "chargebackmodel", f"{model}|{w}")
    from_name = name_environment(row)
    if against_group:
        add(
            "env-group", "environment", f"{env_tag}|{from_group}"
        )  # the resource group decides the environment
    elif env_tag and from_name and ALIASES.get(env_tag, env_tag) != from_name:
        add("env-name", "environment", f"{env_tag}|{from_name}")
    expiry = (tags.get("expirydate") or "").strip()
    needs = std.get("expiryRequiredFor", {})
    lifecycle = (tags.get("lifecyclestatus") or "").strip().lower()
    if not expiry and (
        lifecycle in needs.get("lifecyclestatus", [])
        or env_tag in needs.get("environment", [])
    ):
        add(
            "expiry-missing",
            "expirydate",
            lifecycle if lifecycle in needs.get("lifecyclestatus", []) else env_tag,
        )
    elif expiry:
        try:
            when = date.fromisoformat(expiry)
        except ValueError:
            when = None
        if when is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expiry):
            add("expiry-format", "expirydate", expiry)
        elif when < today and row.cost:
            add("expired", "expirydate", expiry)
    owner = (tags.get("owner") or "").strip()
    if owner and ("@" not in owner or owner != owner.lower()):
        add("owner", "owner", owner)
    managed = (tags.get("managedby") or "").strip()
    if managed and managed.lower() != "manual" and not _MANAGEDBY.match(managed):
        add("managedby", "managedby", managed)


def _tag_messages(findings: dict, std: dict) -> list:
    """One plain line per finding, largest cost first, naming the standard's section and the resources."""
    version, sections, allowed = (
        std.get("version", ""),
        std.get("sections", {}),
        std.get("allowedValues", {}),
    )
    use_cases = list(std.get("registeredUseCases", [])) + [PLATFORM_SHARED]
    out = []
    for (kind, tag, value), f in sorted(
        findings.items(), key=lambda kv: (-abs(kv[1]["cost"]), kv[0])
    ):
        where = f"tagging standard {version}, section {sections.get(tag, '4')}"
        on = f"{_r(f['cost']):.2f} on {len(f['resources'])} resource(s): {_list_names(f['resources'])}"
        if kind == "value":
            values = use_cases if tag == "workloadid" else allowed.get(tag, [])
            out.append(
                f"Tag {tag} = '{value}' isn't an allowed value ({where}: {', '.join(values)}). {on}."
            )
        elif kind == "case":
            out.append(f"Tag {tag} = '{value}' should be lower case ({where}). {on}.")
        elif kind == "agent":
            agent, w = value.split("|")
            known = ", ".join(std.get("agents", {}).get(w, [])) or "none registered"
            out.append(
                f"Tag agentid = '{agent}' isn't an agent of use case '{w}' ({where}: {known}). {on}."
            )
        elif kind == "platform-cc":
            out.append(
                f"Platform resources (workloadid platform-shared) carry costcenter '{value}'; the {where} requires "
                f"{std.get('platformCostCenter')}. {on}."
            )
        elif kind == "shared-flag":
            flag, w = value.split("|")
            out.append(
                f"Tag sharedresource = '{flag}' contradicts workloadid '{w}' ({where}: platform-shared resources "
                f"are shared, a use case's are not). {on}."
            )
        elif kind == "model-on-use-case":
            model, w = value.split("|")
            out.append(
                f"Tag chargebackmodel = '{model}' is set on use case '{w}'; it applies only to platform-shared "
                f"resources ({where}). {on}."
            )
        elif kind == "env-group":
            env_tag, from_group = value.split("|")
            out.append(
                f"Tag environment = '{env_tag}' contradicts the resource group, which is {from_group.upper()}: the "
                f"report counts these resources as {from_group.upper()} (tagging standard {version}, section "
                f"{sections.get('environment', '4.4')}). {on}."
            )
        elif kind == "env-name":
            env_tag, from_name = value.split("|")
            out.append(
                f"Tag environment = '{env_tag}' contradicts the resource name, which ends in -{from_name} "
                f"(tagging standard {version}, section {sections.get('environment', '4.4')}). {on}."
            )
        elif kind == "expiry-missing":
            out.append(
                f"No expirydate, which is required for '{value}' resources ({where}). {on}."
            )
        elif kind == "expiry-format":
            out.append(
                f"Tag expirydate = '{value}' isn't a date in YYYY-MM-DD form ({where}). {on}."
            )
        elif kind == "expired":
            out.append(
                f"Expiry date {value} has passed, but the resource is still costing ({where}). {on}."
            )
        elif kind == "owner":
            out.append(
                f"Tag owner = '{value}' isn't a lower-case email address ({where}). {on}."
            )
        elif kind == "managedby":
            out.append(
                f"Tag managedby = '{value}' isn't <tool>:<repository> or manual ({where}). {on}."
            )
    return out


def finding(
    name: str,
    tag: str,
    found: str,
    expected: str,
    fix: str,
    section: str,
    resources: list,
    cost: float | None = None,
) -> dict:
    """One finding against the tagging standard, in parts, for the workbook's tables. resources: dicts with resource,
    resourceGroup and cost (exact), and optionally their own found and expected. The resources' costs are rounded so
    they add up exactly to the finding's cost, which is their total unless given (a finding about no one resource)."""
    exact = [r["cost"] for r in resources]
    total = _r(math.fsum(exact)) if cost is None else _r(cost)
    rounded = _apportion(exact, total) if resources else []
    listed = sorted(
        ({**r, "cost": c} for r, c in zip(resources, rounded)),
        key=lambda r: (-abs(r["cost"]), r["resource"]),
    )
    return {
        "finding": name,
        "tag": tag,
        "found": found,
        "expected": expected,
        "fix": fix,
        "section": section,
        "cost": total,
        "resources": listed,
    }


def platform_environment_fix(value: str) -> str:
    """What to do when one of the platform's environments (dev, qa, prod) isn't in the standard's list: the standard
    and the platform disagree, so the decision is the standard's owners', not the resource's."""
    return (
        f"The platform uses {value.upper()}: add {value} to the standard's environments (Infra and the standard's "
        "owner), or tag these resources with one of its values"
    )


def _tag_table(findings: dict, std: dict) -> list:
    """The checks of _check_tags as table rows (finding, tag, found, expected, fix, section, resources)."""
    sections, allowed = std.get("sections", {}), std.get("allowedValues", {})
    use_cases = list(std.get("registeredUseCases", [])) + [PLATFORM_SHARED]
    out = []
    for (kind, tag, value), f in findings.items():
        section = sections.get(tag, "4")
        resources = [
            {"resource": n, "resourceGroup": f["groups"].get(n, ""), "cost": c}
            for n, c in f["byResource"].items()
        ]
        if kind == "value":
            values = use_cases if tag == "workloadid" else allowed.get(tag, [])
            fix = (
                "Use a registered use case, or register it in the standard"
                if tag == "workloadid"
                else platform_environment_fix(value)
                if tag == "environment" and ALIASES.get(value) in NAMES
                else "Use one of the standard's values"
            )
            row = ("Value not in the standard", value, ", ".join(values), fix)
        elif kind == "case":
            row = (
                "Value not in lower case",
                value,
                value.lower(),
                f"Change it to {value.lower()}",
            )
        elif kind == "agent":
            agent, w = value.split("|")
            known = ", ".join(std.get("agents", {}).get(w, [])) or "none registered"
            row = (
                "Agent not registered for its use case",
                f"{agent} (use case {w})",
                f"An agent of {w}: {known}",
                "Correct agentid, or register the agent in the standard",
            )
        elif kind == "platform-cc":
            pcc = std.get("platformCostCenter", "")
            row = (
                "Platform resource with a use case's cost centre",
                value,
                pcc,
                f"Set costcenter = {pcc}",
            )
        elif kind == "shared-flag":
            flag, w = value.split("|")
            right = "true" if w == PLATFORM_SHARED else "false"
            row = (
                "sharedresource contradicts workloadid",
                f"{flag} (workloadid {w})",
                "true for platform-shared, false for a use case",
                f"Set sharedresource = {right}",
            )
        elif kind == "model-on-use-case":
            model, w = value.split("|")
            row = (
                "chargebackmodel on a use case's resource",
                f"{model} (workloadid {w})",
                "Only on platform-shared resources",
                "Remove chargebackmodel",
            )
        elif kind == "env-group":
            env_tag, from_group = value.split("|")
            section = sections.get("environment", "4.4")
            row = (
                "environment tag contradicts the resource group",
                env_tag,
                f"{from_group} (its resource group is {from_group.upper()}; counted as {from_group.upper()})",
                f"Set environment = {from_group}, or move the resource to its environment's resource group",
            )
        elif kind == "env-name":
            env_tag, from_name = value.split("|")
            section = sections.get("environment", "4.4")
            row = (
                "environment contradicts the resource name",
                env_tag,
                f"{from_name} (the name ends in -{from_name})",
                "Correct the environment tag or the name",
            )
        elif kind == "expiry-missing":
            row = (
                "No expirydate where it's required",
                "None",
                f"A date, for '{value}' resources",
                "Add expirydate (YYYY-MM-DD)",
            )
        elif kind == "expiry-format":
            row = (
                "expirydate not in YYYY-MM-DD form",
                value,
                "YYYY-MM-DD",
                "Write the date as YYYY-MM-DD",
            )
        elif kind == "expired":
            row = (
                "Expiry date passed, still costing",
                value,
                "A future date, or the resource removed",
                "Remove the resource, or extend expirydate",
            )
        elif kind == "owner":
            row = (
                "owner isn't a lower-case email address",
                value,
                "A lower-case email address",
                "Use the owner's email address, in lower case",
            )
        else:  # managedby
            row = (
                "managedby not in the standard's form",
                value,
                "<tool>:<repository>, or manual",
                "Use <tool>:<repository>, or manual",
            )
        name, found, expected, fix = row
        out.append(finding(name, tag, found, expected, fix, section, resources))
    return out


def project_tags(usage: dict | None):
    """{project name: its own tags} from the measured usage (the collector reads them from Azure), or None when the
    Foundry projects couldn't be read this month."""
    for key, entry in (usage or {}).items():
        if str(key).lower() == PROJECTS_KEY:
            return {
                str(name).lower(): {
                    str(k).lower(): str(v).strip() for k, v in (tags or {}).items()
                }
                for name, tags in ((entry or {}).get("projects") or {}).items()
            }
    return None


def project_owner(project: str, projects: dict | None) -> tuple:
    """(use case, agentid) from the Foundry project's own tags. A project always belongs to one use case: its workloadid
    is that use case, never platform-shared. (None, "") when the project has no use case's workloadid (none, or
    platform-shared), or its tags couldn't be read; its cost then awaits mapping and the project is called out."""
    tags = (projects or {}).get((project or "").lower()) or {}
    workload = tags.get("workloadid", "").lower()
    if not workload or workload == PLATFORM_SHARED:
        return None, ""
    return workload, tags.get("agentid", "").lower()


def _round_groups(exact: dict, group_of, targets: dict) -> dict:
    """Each amount rounded to cents so that each group adds up exactly to its target (a figure another sheet shows):
    the largest remainders take the odd cents. A group without a target adds up to its own rounded total."""
    groups = defaultdict(list)
    for key in exact:
        groups[group_of(key)].append(key)
    out = {}
    for group, keys in groups.items():
        target = targets.get(group, _r(math.fsum(exact[k] for k in keys)))
        out.update(zip(keys, _apportion([exact[k] for k in keys], target)))
    return out


def _ledger_rows(
    ledger: dict,
    shown_direct: dict,
    shown_baseline: dict,
    shown_unattributed: dict,
    shown_pool: dict,
) -> list:
    """Every resource (and part) of the report with where its cost went, in the cents every other sheet shows: its direct
    cost rounded with its use case's statement figure, its share of a shared resource with that resource's Shared
    chargeback figures, its platform cost and unattributed cost with the Summary's. Costliest resource first."""
    charged, kept, awaiting = (
        defaultdict(lambda: defaultdict(float)),
        defaultdict(float),
        defaultdict(float),
    )
    for (k, w, _), v in shown_direct.items():
        charged[k][w] = _r(charged[k][w] + v)
    for (k, (_, kind, w)), v in shown_pool.items():
        if kind == "charged":
            charged[k][w] = _r(charged[k][w] + v)
        elif kind == "kept":
            kept[k] = _r(kept[k] + v)
        else:
            awaiting[k] = _r(awaiting[k] + v)

    def exact_empty(k):
        e = ledger[k]
        return not (
            any(abs(v) >= 1e-9 for v in e["direct"].values())
            or any(abs(v) >= 1e-9 for v in e["pool"].values())
            or abs(e["baseline"]) >= 1e-9
            or abs(e["unattributed"]) >= 1e-9
        )

    with_parts = {(k[0], k[1]) for k in ledger if k[2]}
    out = []
    for k in ledger:
        if exact_empty(k) and (k[2] or (k[0], k[1]) in with_parts):
            continue  # a resource's own row emptied by its parts, or an empty part
        name, group, part = k
        e = ledger[k]
        to = sorted(
            ((w, a) for w, a in charged[k].items() if abs(a) >= 0.005),
            key=lambda wa: -abs(wa[1]),
        )
        charged_to = (
            "; ".join(f"{w} {a:,.2f}" for w, a in to)
            if len(to) > 1
            else (to[0][0] if to else "")
        )
        agents = e.get("agents") or set()
        if (
            len(to) == 1 and len(agents) == 1 and next(iter(agents))
        ):  # named only when it's one agent's cost
            charged_to += f" (agent {next(iter(agents))})"
        on = [
            s
            for s in (
                "Shared chargeback",
                "Foundry",
                "Shared platform",
                "By service",
                "Tag findings",
            )
            if s in e["on"]
        ]
        row = {
            "resource": name,
            "part": part,
            "resourceGroup": group,
            "subscription": e.get("subscription", ""),
            "firstDay": e.get("first", ""),
            "lastDay": e.get("last", ""),
            "type": e["type"],
            "service": e["service"],
            "workloadid": e["tag"],
            "resourceId": e["id"],
            "chargedTo": charged_to,
            "alsoOn": "; ".join(on),
            "charged": _r(sum(charged[k].values())),
            "kept": _r(kept[k] + shown_baseline.get(k, 0.0)),
            "awaiting": awaiting[k],
            "unattributed": shown_unattributed.get(k, 0.0),
        }
        row["total"] = _r(
            row["charged"] + row["kept"] + row["awaiting"] + row["unattributed"]
        )
        out.append(row)
    resource_total = defaultdict(float)
    for r in out:
        resource_total[(r["resource"], r["resourceGroup"])] += r["total"]
    return sorted(
        out,
        key=lambda r: (
            -abs(resource_total[(r["resource"], r["resourceGroup"])]),
            r["resource"].lower(),
            r["part"] != "",
            -abs(r["total"]),
            r["part"],
        ),
    )


def _foundry_rows(foundry_detail: dict, resources: list) -> list:
    """The Foundry sheet's rows (resource, project, who pays, agent, how), rounded so each resource and project adds up
    exactly to its rows on the Resources sheet."""
    shown = defaultdict(float)
    for r in resources:
        if "Foundry" in r["alsoOn"]:
            shown[(r["resource"], "" if r["part"] == NO_PROJECT else r["part"])] += r[
                "total"
            ]
    rounded = _round_groups(
        dict(foundry_detail),
        lambda key: (key[0], key[1]),
        {k: _r(v) for k, v in shown.items()},
    )
    return [
        {
            "resource": r,
            "project": pr,
            "chargedTo": who,
            "agent": ag,
            "how": how,
            "cost": cost,
        }
        for (r, pr, who, ag, how), cost in sorted(
            rounded.items(), key=lambda kv: (kv[0][0].lower(), -abs(kv[1]), kv[0][1])
        )
    ]


def _apportion(values: list, target: float, step: float = 0.01) -> list:
    """Rounds each value to the step so the rounded values add up exactly to the target (largest-remainder method):
    each value is rounded to the nearest step, then the steps still missing go one by one to the values rounding moved
    furthest from their exact amount. Each result stays within one step of its exact value."""
    if not values:
        return []
    scale = round(1 / step)
    units = [round(v * scale) for v in values]
    missing = round(target * scale) - sum(units)
    # remainders compared to 9 decimals, so floating-point noise never decides a tie: ties go in list order
    remainder = [round(values[i] * scale - units[i], 9) for i in range(len(values))]
    order = sorted(
        range(len(values)), key=lambda i: -remainder[i] if missing > 0 else remainder[i]
    )
    i = 0
    while missing:
        units[order[i % len(order)]] += 1 if missing > 0 else -1
        missing += -1 if missing > 0 else 1
        i += 1
    return [u / scale for u in units]


def _split_rows(
    d: dict,
    key_names: tuple,
    targets: dict,
    group_of=lambda k: None,
    keep_zero: bool = True,
) -> list:
    """The rows of d, rounded so each group's rows add up exactly to its displayed target (the Summary's figure)."""
    groups = defaultdict(list)
    for k, v in d.items():
        groups[group_of(k)].append((k, v))
    rows = []
    for g, items in groups.items():
        target = targets[g] if g in targets else _r(sum(v for _, v in items))
        for (k, v), shown in zip(items, _apportion([v for _, v in items], target)):
            if keep_zero or shown or abs(v) >= 0.005:
                rows.append(
                    dict(
                        zip(key_names, k if isinstance(k, tuple) else (k,)), cost=shown
                    )
                )
    return sorted(rows, key=lambda r: -r["cost"])


def _method_parts(cost: float, parts: list) -> list:
    """Labelled amounts as percentages of the cost, from exact amounts, adding up to 100.0."""
    named = [(label, amount) for label, amount in parts if abs(amount) > 1e-9]
    if not cost or not named:
        return []
    percents = _apportion([100.0 * amount / cost for _, amount in named], 100.0, 0.1)
    return [
        {"label": label, "percent": pct}
        for (label, _), pct in zip(named, percents)
        if pct
    ]


def _r(x: float) -> float:
    return round(x + 0.0, ROUND)


def build_report(
    rows: list[CostRow],
    rules: Rules,
    period: str,
    usage: dict | None = None,
    today: date | None = None,
) -> dict:
    """usage: optional measured usage per shared resource for the period:
    {resource name (case-insensitive): {"signal": "...", "units": {usage key: amount}}}, and under PROJECTS_KEY the
    Foundry projects' own tags ({"projects": {project name: tags}}), which say which use case each project belongs to."""
    projects = project_tags(usage)
    total = 0.0
    direct = defaultdict(float)  # workloadid -> cost
    cost_centres = defaultdict(Counter)  # workloadid -> Counter(costcenter -> cost)
    cc_resources = defaultdict(
        lambda: defaultdict(set)
    )  # workloadid -> costcenter -> resources (for the call-out)
    shared_pool = 0.0
    baseline = 0.0
    unattributed = 0.0
    by_service = defaultdict(float)  # (workloadid, service)
    by_agent = defaultdict(float)  # (workloadid, agentid)
    by_environment = defaultdict(float)  # (workloadid, environment)
    by_costcenter = defaultdict(float)  # costcenter
    shared_by_service = defaultdict(float)  # (service, chargebackmodel)
    missing_cost = 0.0
    missing_by_resource = defaultdict(
        lambda: {"cost": 0.0, "missing": set(), "name": "", "group": ""}
    )
    currencies = Counter()
    warnings = []
    unknown_model_cost = 0.0
    foundry_detail = defaultdict(
        float
    )  # (resource, project, who pays, agent, how) -> cost: the Foundry sheet
    # The Resources sheet: each resource (and part) with its exact amounts by origin, so that each is rounded against
    # the figure it belongs to and every sheet shows the same cents: direct[(use case, "resource" or "project")],
    # baseline (platform cost), unattributed, and pool[(shared resource index, kind, use case)] from the shared split.
    ledger = defaultdict(
        lambda: {
            "type": "",
            "service": "",
            "tag": "",
            "id": "",
            "direct": defaultdict(float),
            "baseline": 0.0,
            "unattributed": 0.0,
            "pool": defaultdict(float),
            "on": set(),
        }
    )
    unknown_models = defaultdict(
        float
    )  # (resource, group, chargebackmodel found) -> platform-shared cost
    cc_resource_cost = defaultdict(
        lambda: defaultdict(float)
    )  # use case -> (resource, group, costcenter) -> cost
    from_project = defaultdict(
        float
    )  # workloadid -> shared Foundry cost charged via the project tag
    unknown_projects = Counter()
    foundry_total = 0.0  # model cost on shared Foundry resources
    pool_by_resource = defaultdict(
        float
    )  # (resource name, resource group, service) -> shared-consumption cost
    foundry_attributed = 0.0  # of which charged to a use case through the project tag
    service_resources = defaultdict(
        lambda: defaultdict(float)
    )  # (service, chargebackmodel) -> resource -> cost
    tag_states = defaultdict(
        lambda: {
            "name": "",
            "group": "",
            "tagged": 0.0,
            "untagged": 0.0,
            "taggedDays": set(),
            "untaggedDays": set(),
        }
    )  # resource -> cost with and without a workloadid
    tag_findings = defaultdict(
        lambda: {
            "cost": 0.0,
            "resources": set(),
            "byResource": defaultdict(float),
            "groups": {},
        }
    )  # checks against the tagging standard
    pool_types = {}  # shared resource -> its resource type
    foundry_pool = defaultdict(
        lambda: defaultdict(float)
    )  # shared Foundry resource -> kind -> cost
    foundry_direct = defaultdict(
        lambda: defaultdict(float)
    )  # Foundry base name -> use case -> project cost
    app_usage = defaultdict(float)  # container apps' cost per consumer
    owner_costs = defaultdict(
        lambda: defaultdict(float)
    )  # resource ID -> owner -> cost
    resource_owner = {}  # resource base name -> owning workload
    by_day = defaultdict(float)  # the whole export's cost per day (dashboard)
    today = today or datetime.now(UTC).date()

    for row in rows:
        c = row.cost
        total += c
        currencies[row.currency] += 1
        tags = row.tags
        workload = tags.get("workloadid", "").lower()
        service = tags.get("service", "").lower() or "(no service tag)"
        environment = tags.get("environment", "").lower() or "(no environment tag)"
        costcenter = tags.get("costcenter", "") or "(no costcenter tag)"
        _check_tags(row, tags, rules.tag_standard, tag_findings, today)
        rtype = (row.resource_type or "").lower()
        if getattr(row, "day", ""):
            by_day[row.day] += c
        if workload:
            owner = PLATFORM_TARGET if workload == PLATFORM_SHARED else workload
            if row.resource_id:
                owner_costs[row.resource_id.lower()][owner] += c
            resource_owner.setdefault(_base_name(row.resource_name), owner)
            if rtype == APP_TYPE:
                app_usage[owner] += c
        resource_key = (
            row.resource_id or f"{row.resource_group}/{row.resource_name}"
        ).lower()
        if resource_key.strip("/"):
            state = tag_states[resource_key]
            state["name"] = state["name"] or row.resource_name or row.resource_id
            state["group"] = state["group"] or row.resource_group or ""
            part = "tagged" if workload else "untagged"
            state[part] += c
            if getattr(row, "day", ""):
                state[part + "Days"].add(row.day)

        missing = [t for t in rules.mandatory_tags if not tags.get(t)]
        if missing:
            missing_cost += c
            key = (
                row.resource_id
                or f"{row.resource_group}/{row.resource_name}"
                or "(no resource id)"
            )
            m = missing_by_resource[key]
            m["cost"] += c
            m["missing"].update(missing)
            m["name"] = row.resource_name
            m["group"] = row.resource_group

        # Foundry tags each model charge with the project that made it (the project tag), and the project's own
        # workloadid names its use case: that decides first, whatever tags the Foundry resource itself carries.
        is_foundry = row.resource_type.lower() in (
            FOUNDRY_TYPE,
            FOUNDRY_TYPE + "/projects",
        )
        project = tags.get(rules.foundry_project_tag, "").lower() or (
            _name_project(row.resource_name) if is_foundry else ""
        )
        target, project_agent = (
            project_owner(project, projects) if project else (None, "")
        )
        agent = project_agent or tags.get(rules.foundry_agent_tag, "").lower()
        name = row.resource_name or row.resource_id or "(unnamed)"
        entry = ledger[
            (
                name.split("@", 1)[0] if is_foundry or project else name,
                row.resource_group or "",
                project or (NO_PROJECT if is_foundry else ""),
            )
        ]
        entry["type"] = entry["type"] or row.resource_type_name or row.resource_type
        entry["service"] = entry["service"] or row.service_name
        entry["tag"] = entry["tag"] or workload
        entry["id"] = entry["id"] or row.resource_id
        entry["subscription"] = (
            entry.get("subscription") or row.subscription_name or row.subscription_id
        )
        if row.day:  # the first and last day the export shows cost for it
            entry["first"] = min(entry.get("first") or row.day, row.day)
            entry["last"] = max(entry.get("last") or row.day, row.day)
        if target:
            entry.setdefault("agents", set()).add(agent or "")
        if is_foundry or project:
            entry["on"].add("Foundry")
        if (
            is_foundry or project
        ):  # the Foundry sheet: every Foundry resource and project, as charged
            if target:
                payer, how = target, "Through the project's workloadid tag"
            elif not workload:
                payer, how = "(unattributed)", "The resource has no workloadid tag"
            elif (
                workload != PLATFORM_SHARED
            ):  # a use case's own Foundry: its own tag decides
                payer, how = workload, "Directly: the resource's own workloadid tag"
            elif project:
                payer = "(awaiting mapping)"
                how = (
                    "The project has no use case's workloadid"
                    if projects is not None
                    else "The projects' tags couldn't be read this month"
                )
            else:
                payer, how = (
                    "(platform)",
                    "No project (Marketplace or other partner models): the platform's shared cost",
                )
            foundry_detail[
                (
                    (row.resource_name or row.resource_id or "(unnamed)").split("@", 1)[
                        0
                    ],
                    project,
                    payer,
                    rules.foundry_agents.get(agent, agent) if agent else "",
                    how,
                )
            ] += c
        if target:
            entry["direct"][(target, "project")] += c
            entry["on"].add("By service")
            foundry_direct[_base_name(row.resource_name)][target] += c
            direct[target] += c
            from_project[target] += c
            foundry_total += c
            foundry_attributed += c
            by_service[(target, service)] += c
            by_agent[
                (target, rules.foundry_agents.get(agent, agent) if agent else NO_AGENT)
            ] += c
            by_environment[(target, environment)] += c
            continue
        if project and workload in ("", PLATFORM_SHARED):
            unknown_projects[project] += (
                c  # its cost waits for the project's workloadid: called out
            )

        if not workload:
            unattributed += c
            entry["unattributed"] += c
            entry["on"].add("Tag findings")
            by_costcenter[costcenter] += c
            by_environment[(NO_WORKLOAD, environment)] += c
            continue

        by_costcenter[costcenter] += c
        by_environment[(workload, environment)] += c

        if workload == PLATFORM_SHARED:
            if is_foundry:
                foundry_total += c
            model = tags.get("chargebackmodel", "").lower()
            if model == SHARED_CONSUMPTION:
                shared_pool += c
                entry["on"].add("Shared chargeback")
                key = (
                    row.resource_name or row.resource_id or "(unnamed)",
                    row.resource_group,
                    service,
                )
                pool_by_resource[key] += c
                pool_types.setdefault(key, rtype)
                if (
                    is_foundry or project
                ):  # the project tag decides, whatever the resource type
                    kind = f"project:{project}" if project else "no-project"
                    foundry_pool[key][kind] += c
            else:
                if model != PLATFORM_BASELINE:
                    unknown_model_cost += c
                    unknown_models[
                        (
                            row.resource_name or row.resource_id or "(no resource)",
                            row.resource_group or "",
                            model or "None",
                        )
                    ] += c
                baseline += c
                entry["baseline"] += c
                entry["on"].add("Shared platform")
                model = model or "(none)"
            shared_by_service[(service, model)] += c
            service_resources[(service, model)][
                row.resource_name or row.resource_id or "(unnamed)"
            ] += c
            continue

        direct[workload] += c
        entry["direct"][(workload, "resource")] += c
        entry["on"].add("By service")
        cost_centres[workload][costcenter] += c
        cc_resources[workload][costcenter].add(row.resource_name or row.resource_id)
        cc_resource_cost[workload][
            (
                row.resource_name or row.resource_id or "(no resource)",
                row.resource_group or "",
                costcenter,
            )
        ] += c
        by_service[(workload, service)] += c
        by_agent[(workload, tags.get("agentid", "").lower() or NO_AGENT)] += c

    extra_tag_findings, extra_table = [], []
    std, sections = rules.tag_standard, rules.tag_standard.get("sections", {})
    untagged_projects = {p: c for p, c in unknown_projects.items() if abs(c) >= 0.005}
    if untagged_projects and projects is not None:

        def found_on(p):
            return (projects.get(p) or {}).get("workloadid") or "None"

        names = ", ".join(f"{p} ({found_on(p)})" for p in sorted(untagged_projects))
        extra_tag_findings.append(
            f"Foundry project(s) without a use case's workloadid: {names}. A project belongs to one "
            f"use case, never platform-shared; their model cost "
            f"({_r(sum(untagged_projects.values())):.2f}) isn't charged to anyone until each project "
            f"carries its use case's workloadid (tagging standard, section "
            f"{sections.get('workloadid', '4.2')})."
        )
        extra_table.append(
            finding(
                "Foundry project without a use case's workloadid",
                "workloadid",
                "None, or platform-shared",
                "Its use case's workloadid (never platform-shared)",
                "Set workloadid = the use case on the project (and agentid for an agent's project)",
                sections.get("workloadid", "4.2"),
                [
                    {
                        "resource": p,
                        "resourceGroup": "",
                        "cost": c,
                        "found": found_on(p),
                    }
                    for p, c in untagged_projects.items()
                ],
            )
        )
    if unknown_models:
        extra_table.append(
            finding(
                "No valid chargebackmodel on a platform-shared resource",
                "chargebackmodel",
                "None, or not allowed",
                ", ".join(std.get("allowedValues", {}).get("chargebackmodel", []))
                or "shared-consumption, platform-baseline",
                "Set chargebackmodel (it's treated as platform-baseline until then)",
                sections.get("chargebackmodel", "4.12"),
                [
                    {"resource": n, "resourceGroup": g, "cost": c, "found": m}
                    for (n, g, m), c in unknown_models.items()
                ],
            )
        )
    if unknown_model_cost:
        extra_tag_findings.append(
            f"{_r(unknown_model_cost)} of platform-shared cost has no valid chargebackmodel; treated as platform-baseline "
            "(tagging standard, section 4.12)."
        )

    # Model cost charged through the project tag follows its use case's cost centre (the charge carries the Foundry
    # resource's, which isn't the use case's).
    for workload, cost in from_project.items():
        cc_counter = cost_centres.get(workload)
        cc = cc_counter.most_common(1)[0][0] if cc_counter else "(no costcenter tag)"
        by_costcenter[cc] += cost

    # ---- share out the shared pool, resource by resource, by measured usage only: no rule. What can't be measured is kept
    # by the platform, with the reason; usage that can't be attributed awaits mapping, and is charged to no one.
    usage_lc = {k.lower(): v for k, v in (usage or {}).items()}
    owners = {
        rid: max(costs.items(), key=lambda kv: kv[1])[0]
        for rid, costs in owner_costs.items()
    }
    known = (
        set(direct)
        | {project_owner(n, projects)[0] for n in projects or {}} - {None}
        | {w for _, w, _ in rules.usage_mapping}
    ) - {SHARED_TARGET, PLATFORM_TARGET}
    results, follow = {}, []
    for key, cost in pool_by_resource.items():
        name, group, _ = key
        rtype = pool_types.get(key, "")
        entry = usage_lc.get((name or "").lower())
        if entry and any(v and v > 0 for v in (entry.get("units") or {}).values()):
            results[key] = _allocate_measured(
                cost, entry, rules, known, owners, rtype, name, projects
            )
        elif key in foundry_pool:
            results[key] = _allocate_foundry(
                cost, foundry_pool[key], projects is not None
            )
        elif rtype == ENDPOINT_TYPE or _endpoint_parents(name):
            follow.append((key, "endpoint"))
        elif rtype in APP_ENVIRONMENT_TYPES or (
            rtype == LOAD_BALANCER_TYPE and (group or "").lower().startswith("me_")
        ):
            follow.append((key, "apps"))
        else:
            results[key] = _kept(cost, rtype, MEASURABLE.get(rtype))

    def split_of(base):
        """Fractions of a resource's cost by consumer (use cases, "__kept__", "__awaiting__"), or None if unknown."""
        amounts = defaultdict(float)
        for k, r in results.items():
            if _base_name(k[0]) == base:
                for w, a in r["alloc"].items():
                    amounts[w] += a
                amounts["__kept__"] += r["kept"]
                amounts["__awaiting__"] += r["awaiting"]
        for w, a in foundry_direct.get(base, {}).items():
            amounts[w] += a
        if not any(amounts.values()) and base in resource_owner:
            owner = resource_owner[base]
            amounts["__kept__" if owner == PLATFORM_TARGET else owner] = 1.0
        whole = sum(amounts.values())
        return {k: v / whole for k, v in amounts.items() if v} if whole > 0 else None

    for key, how in follow:
        cost, name = pool_by_resource[key], key[0]
        if how == "endpoint":
            parent = fractions = None
            for candidate in _endpoint_parents(name):
                fractions = split_of(candidate)
                if fractions:
                    parent = candidate
                    break
            if fractions:
                results[key] = _from_fractions(
                    cost,
                    fractions,
                    f"follows {parent}",
                    f"follows the usage of {parent}: the endpoint exists only to reach it",
                )
            else:
                results[key] = _result(
                    awaiting=cost,
                    method="awaiting mapping",
                    basis="no resource matches its name",
                    awaiting_reason="the endpoint's name doesn't point to a resource in this report",
                    awaiting_items=[(name, 100.0)],
                    fix=FIXES[ENDPOINT_TYPE],
                )
        else:
            whole = sum(app_usage.values())
            if whole > 0:
                fractions = {
                    ("__kept__" if w == PLATFORM_TARGET else w): v / whole
                    for w, v in app_usage.items()
                    if v
                }
                results[key] = _from_fractions(
                    cost,
                    fractions,
                    "follows the apps",
                    "follows the container apps' usage: it serves only them",
                )
            else:
                results[key] = _kept(
                    cost,
                    pool_types.get(key, ""),
                    None,
                    reason="no container apps' usage is recorded, so the platform keeps it",
                )

    shares = defaultdict(float)
    kept_total = awaiting_total = 0.0
    parts = []  # exact amounts per shared resource; rounded once, below
    for key, cost in sorted(pool_by_resource.items(), key=lambda kv: -kv[1]):
        r = results[key]
        for w, a in r["alloc"].items():
            shares[w] += a
        kept_total += r["kept"]
        awaiting_total += r["awaiting"]
        parts.append(
            dict(
                r,
                resource=key[0],
                resourceGroup=key[1],
                service=key[2],
                cost=cost,
                rtype=pool_types.get(key, ""),
            )
        )
        base = key[0].split("@", 1)[0] if key in foundry_pool else key[0]
        if r.get("parts"):
            own = next(
                (
                    v
                    for k, v in ledger.items()
                    if k[0] == base and k[1] == (key[1] or "")
                ),
                None,
            )
            for part in r["parts"]:
                entry = ledger[(base, key[1] or "", part["part"])]
                for field in (
                    "type",
                    "service",
                    "tag",
                    "id",
                    "subscription",
                    "first",
                    "last",
                ):
                    entry[field] = entry.get(field) or (own or {}).get(field, "")
                entry["on"] |= {"Shared chargeback"} | (
                    {"Foundry"} if key in foundry_pool else set()
                )
                i = len(parts) - 1
                if part.get("charged"):
                    entry["pool"][(i, "charged", part["workloadid"])] += part["charged"]
                    entry.setdefault("agents", set()).add(part["agent"] or "")
                entry["pool"][(i, "kept", "")] += part.get("kept", 0.0)
                entry["pool"][(i, "awaiting", "")] += part.get("awaiting", 0.0)
            ledger[
                (base, key[1] or "", "")
            ]  # the resource's own row, emptied by its parts
        else:
            entry, i = ledger[(base, key[1] or "", "")], len(parts) - 1
            for w, a in r["alloc"].items():
                entry["pool"][(i, "charged", w)] += a
            entry["pool"][(i, "kept", "")] += r["kept"]
            entry["pool"][(i, "awaiting", "")] += r["awaiting"]
    measured_cost = sum(shares.values())
    use_cases = sorted(shares, key=lambda w: -shares[w])

    # ---- displayed figures. Rounded once, here, with the largest-remainder method, so every table adds up exactly to
    # the figures it makes up. The Summary is the anchor: the other sheets' rows are split to sum to its figures.
    workloads = sorted(
        set(direct) | set(shares),
        key=lambda w: -(direct.get(w, 0.0) + shares.get(w, 0.0)),
    )
    total_d, pool_d = _r(total), _r(shared_pool)
    pool_split = _apportion(
        [shares.get(w, 0.0) for w in workloads] + [kept_total, awaiting_total], pool_d
    )
    share_d = dict(zip(workloads, pool_split))
    kept_d, awaiting_d = pool_split[-2], pool_split[-1]
    rest_split = _apportion(
        [direct.get(w, 0.0) for w in workloads] + [baseline, unattributed],
        total_d - pool_d,
    )
    direct_d = dict(zip(workloads, rest_split))
    baseline_d, unattributed_d = rest_split[-2], rest_split[-1]
    shown_direct = _round_groups(
        {
            (k, w, via): v
            for k, e in ledger.items()
            for (w, via), v in e["direct"].items()
        },
        lambda key: key[1],
        direct_d,
    )
    shown_baseline = _round_groups(
        {k: e["baseline"] for k, e in ledger.items()}, lambda key: "", {"": baseline_d}
    )
    shown_unattributed = _round_groups(
        {k: e["unattributed"] for k, e in ledger.items()},
        lambda key: "",
        {"": unattributed_d},
    )
    from_project_d = defaultdict(
        float
    )  # "of which Foundry project": the rows charged through a project
    for (k, w, via), v in shown_direct.items():
        if via == "project":
            from_project_d[w] = _r(from_project_d[w] + v)

    statement = []
    for workload in workloads:
        cc_counter = cost_centres.get(workload) or Counter()
        cc = cc_counter.most_common(1)[0][0] if cc_counter else ""
        if len(cc_counter) > 1:

            def _names(values, limit=3):
                ranked = sorted(values)
                more = (
                    f", and {len(ranked) - limit} more" if len(ranked) > limit else ""
                )
                return ", ".join(ranked[:limit]) + more

            listed = "; ".join(
                f"{cc} ({_names(cc_resources[workload][cc])})"
                for cc in sorted(cc_counter)
            )
            extra_tag_findings.append(
                f"Use case '{workload}' carries more than one costcenter value: {listed}. Tags should carry "
                "a single value per use case (tagging standard)."
            )
            extra_table.append(
                finding(
                    "Use case with more than one cost centre",
                    "costcenter",
                    ", ".join(sorted(cc_counter)),
                    "One value per use case",
                    f"Use one cost centre for {workload}",
                    sections.get("costcenter", "5.1"),
                    [
                        {"resource": n, "resourceGroup": g, "cost": c, "found": v}
                        for (n, g, v), c in cc_resource_cost[workload].items()
                    ],
                )
            )
        share = shares.get(workload, 0.0)
        project = from_project.get(workload, 0.0)
        statement.append(
            {
                "workloadid": workload,
                "costcenter": cc,
                "direct": direct_d[workload],
                "fromFoundryProject": from_project_d.get(workload, 0.0),
                "sharedShare": share_d[workload],
                "sharePercent": _r(100.0 * share / shared_pool) if shared_pool else 0.0,
                "total": _r(direct_d[workload] + share_d[workload]),
            }
        )

    charged = sum(direct.values()) + sum(shares.values())
    accounted = charged + baseline + unattributed + kept_total + awaiting_total
    shown = (
        sum(s["total"] for s in statement)
        + baseline_d
        + unattributed_d
        + kept_d
        + awaiting_d
    )
    reconciles = (
        abs(accounted - total) < 0.005 * max(1, len(statement) + 3)
        and abs(shown - total_d) < 0.005
    )
    if not reconciles:  # pragma: no cover - guards against future logic errors
        warnings.append(
            f"Statement does not reconcile: accounted {accounted} against total {total}."
        )

    # ---- shared chargeback, one row per shared resource: what's charged to use cases and what the platform keeps, each
    # column adding up to the Summary's figure. Awaiting mapping has its own sheet.
    cells = {
        w: _apportion([r["alloc"].get(w, 0.0) for r in parts], share_d[w])
        for w in use_cases
    }
    kept_cells = _apportion([r["kept"] for r in parts], kept_d)
    waiting_cells = _apportion([r["awaiting"] for r in parts], awaiting_d)
    anchors = {
        **{
            (i, "charged", w): cells[w][i] for w in use_cases for i in range(len(parts))
        },
        **{(i, "kept", ""): kept_cells[i] for i in range(len(parts))},
        **{(i, "awaiting", ""): waiting_cells[i] for i in range(len(parts))},
    }
    shown_pool = _round_groups(
        {(k, pk): v for k, e in ledger.items() for pk, v in e["pool"].items()},
        lambda key: key[1],
        anchors,
    )
    resource_rows = _ledger_rows(
        ledger, shown_direct, shown_baseline, shown_unattributed, shown_pool
    )
    shared_chargeback, awaiting_rows = [], []
    for i, r in enumerate(parts):
        amounts = sorted(
            (
                (w, cells[w][i])
                for w in use_cases
                if cells[w][i] or abs(r["alloc"].get(w, 0.0)) > 1e-9
            ),
            key=lambda kv: -kv[1],
        )
        charged = sum(r["alloc"].values())
        if amounts or kept_cells[i] or abs(charged + r["kept"]) > 1e-9:
            shared_chargeback.append(
                {
                    "resource": r["resource"],
                    "resourceGroup": r["resourceGroup"],
                    "service": r["service"],
                    "cost": _r(sum(a for _, a in amounts) + kept_cells[i]),
                    "method": r["method"],
                    "signal": r["basis"],
                    "methodParts": (
                        _method_parts(
                            charged + r["kept"],
                            [
                                ("charged by usage", charged),
                                ("kept by the platform", r["kept"]),
                            ],
                        )
                        if r["method"] == "measured"
                        else []
                    ),
                    "keptByPlatform": kept_cells[i],
                    "keptReason": r["kept_reason"] if r["kept"] > 1e-9 else "",
                    "allocations": [{"workloadid": w, "amount": a} for w, a in amounts],
                    "agentAllocations": [
                        {"workloadid": w, "agentid": ag, "amount": _r(a)}
                        for (w, ag), a in sorted(r["agents"].items())
                    ],
                }
            )
        if abs(r["awaiting"]) > 1e-9 or waiting_cells[i]:
            awaiting_rows.append(
                {
                    "resource": r["resource"],
                    "service": r["service"],
                    "amount": waiting_cells[i],
                    "items": [
                        {"item": k, "percent": round(pct, 1)}
                        for k, pct in r["awaiting_items"]
                    ],
                    "reason": r["awaiting_reason"],
                    "fix": r["fix"] or FIXES.get(r["rtype"], DEFAULT_FIX),
                }
            )

    # ---- call-outs found while building the figures
    partly = [
        (st["untagged"], st)
        for st in tag_states.values()
        if abs(st["untagged"]) >= 0.005 and abs(st["tagged"]) >= 0.005
    ]
    for _, st in sorted(partly, key=lambda kv: -abs(kv[0]))[:10]:
        days = sorted(st["untaggedDays"])
        when = (
            f" ({days[0]})"
            if len(days) == 1
            else (f" ({days[0]} to {days[-1]})" if days else "")
        )
        since = f", tagged from {min(st['taggedDays'])}" if st["taggedDays"] else ""
        extra_tag_findings.append(
            f"{st['name']}: {_r(st['untagged'])} of its cost{when} carries no workloadid tag and is counted "
            f"as unattributed; {_r(st['tagged'])} is tagged{since}. The export carries each day's tags, so this "
            "is most likely a resource tagged during the period."
        )
    if len(partly) > 10:
        extra_tag_findings.append(
            f"{len(partly) - 10} more resource(s) are partly tagged in the same way."
        )
    if partly:

        def untagged_when(st):
            days = sorted(st["untaggedDays"])
            if not days:
                return "None on some days"
            return (
                f"None on {days[0]}"
                if len(days) == 1
                else f"None from {days[0]} to {days[-1]}"
            )

        extra_table.append(
            finding(
                "Tagged part-way through the month",
                "workloadid",
                "None on some days",
                "A workloadid from the first day",
                "Nothing, if it's tagged now: the next month is complete",
                sections.get("workloadid", "4.2"),
                [
                    {
                        "resource": st["name"],
                        "resourceGroup": st["group"],
                        "cost": u,
                        "found": untagged_when(st),
                    }
                    for u, st in partly
                ],
            )
        )
    for w in use_cases:
        if w not in direct and abs(shares[w]) >= 0.005:
            registered = rules.tag_standard.get("registeredUseCases")
            status = (
                f" It isn't a registered use case in tagging standard {rules.tag_standard.get('version', '')} "
                f"(section 4.2: {', '.join(registered)})."
                if registered and w not in registered
                else ""
            )
            extra_tag_findings.append(
                f"Use case '{w}' is charged {share_d[w]:.2f} only through measured usage that rules.json maps "
                f"to it, but no resource in this report carries workloadid '{w}'. Check that '{w}' is a "
                "registered use case (tagging standard) before charging it." + status
            )
            extra_table.append(
                finding(
                    "Charged only through usage mapping",
                    "workloadid",
                    f"No resource with workloadid {w}",
                    "A registered use case, with tagged resources",
                    f"Check that {w} is registered and its resources tagged",
                    sections.get("workloadid", "4.2"),
                    [],
                    cost=share_d[w],
                )
            )

    policy = []
    kept_rows = sorted(
        (
            (r["resource"], r["keptByPlatform"])
            for r in shared_chargeback
            if r["keptByPlatform"]
        ),
        key=lambda x: (-abs(x[1]), x[0]),
    )
    if kept_d:
        largest = ", ".join(f"{n} {a:,.2f}" for n, a in kept_rows[:3])
        policy.append(
            f"Kept by the platform: {kept_d:.2f} of shared cost on {len(kept_rows)} resource(s) whose usage per "
            f"consumer isn't recorded (largest: {largest}). Each reason is on Shared chargeback."
        )
    if awaiting_d:
        policy.append(
            f"Awaiting mapping: {awaiting_d:.2f} on {len(awaiting_rows)} resource(s): usage exists but can't be "
            "attributed yet, so it's charged to no one. See the Awaiting mapping sheet."
        )
    if unattributed_d:
        policy.append(
            f"Unattributed cost of {unattributed_d:.2f} (resources without a valid workloadid) isn't charged to "
            "any use case; Tag compliance lists the resources."
        )
    attention = []
    if not reconciles:  # pragma: no cover - guards against future logic errors
        attention.append(
            {
                "severity": "critical",
                "amount": total_d,
                "text": "The figures don't match the Azure bill this month, so treat them as provisional.",
            }
        )
    for reason, amount in (
        ("some usage can't be matched to one", awaiting_d),
        ("some resources are missing their tags", unattributed_d),
    ):
        if total_d and amount >= 0.02 * abs(
            total_d
        ):  # plain words for business readers
            attention.append(
                {
                    "severity": "high",
                    "amount": amount,
                    "text": f"{amount:,.2f} ({100 * amount / total_d:.0f}% of the total) isn't assigned to a use "
                    f"case yet, because {reason}.",
                }
            )

    if len(currencies) > 1:
        warnings.append(
            f"More than one billing currency in the data: {sorted(currencies)}."
        )

    attributed = total - unattributed
    ranked = sorted(missing_by_resource.items(), key=lambda kv: -kv[1]["cost"])
    listed, rest = ranked[:100], ranked[100:]
    missing_shown = _apportion(
        [v["cost"] for _, v in listed]
        + ([sum(v["cost"] for _, v in rest)] if rest else []),
        _r(missing_cost),
    )
    resources = [
        {
            "resource": k,
            "name": v["name"],
            "resourceGroup": v["group"],
            "cost": missing_shown[i],
            "missingTags": sorted(v["missing"]),
        }
        for i, (k, v) in enumerate(listed)
    ]
    if rest:
        resources.append(
            {
                "resource": f"({len(rest)} other resources)",
                "name": f"({len(rest)} other resources)",
                "resourceGroup": "",
                "cost": missing_shown[-1],
                "missingTags": [],
            }
        )
    by_missing = defaultdict(
        list
    )  # the same missing tags -> the resources that miss them
    for k, v in missing_by_resource.items():
        by_missing[tuple(t for t in rules.mandatory_tags if t in v["missing"])].append(
            {
                "resource": v["name"] or k,
                "resourceGroup": v["group"] or "",
                "cost": v["cost"],
            }
        )
    for tags_missing, lacking in by_missing.items():
        every = len(tags_missing) == len(rules.mandatory_tags) and len(tags_missing) > 1
        label = (
            f"All {len(tags_missing)} mandatory tags"
            if every
            else ", ".join(tags_missing)
        )
        found_sections = sorted(
            {sections.get(t, "4") for t in tags_missing},
            key=lambda s: [int(x) for x in s.split(".")],
        )
        if (
            len(found_sections) > 3
        ):  # many tags: the standard's sections, not each subsection
            found_sections = sorted({s.split(".")[0] for s in found_sections}, key=int)
        extra_table.append(
            finding(
                "Missing mandatory tags"
                if len(tags_missing) > 1
                else "Missing mandatory tag",
                label,
                "None",
                "A value on every resource",
                "Tag the resource with every mandatory tag"
                if every
                else f"Add {label}",
                ", ".join(found_sections),
                lacking,
            )
        )

    agents_of = defaultdict(set)
    for w, ag in by_agent:
        agents_of[w].add(ag)
    by_agent_labelled = {
        (w, NO_AGENTS if ag == NO_AGENT and agents_of[w] == {NO_AGENT} else ag): v
        for (w, ag), v in by_agent.items()
    }

    def is_pool(k):
        return k[1] == SHARED_CONSUMPTION

    shared_rows = _split_rows(
        shared_by_service,
        ("service", "chargebackmodel"),
        {True: pool_d, False: baseline_d},
        is_pool,
    )
    for row in shared_rows:
        largest = sorted(
            service_resources[(row["service"], row["chargebackmodel"])].items(),
            key=lambda kv: -abs(kv[1]),
        )[:3]
        row["largest"] = [{"resource": name, "cost": _r(v)} for name, v in largest]

    return {
        "period": period,
        "generatedAt": datetime.now(UTC).isoformat(timespec="seconds"),
        "currency": currencies.most_common(1)[0][0] if currencies else "",
        "costColumn": rules.cost_column,
        "sharedCostMethod": "usage",
        "totals": {
            "total": total_d,
            "chargedToUseCases": _r(sum(s["total"] for s in statement)),
            "direct": _r(sum(s["direct"] for s in statement)),
            "fromFoundryProjects": _r(sum(from_project.values())),
            "sharedPool": pool_d,
            "platformBaseline": baseline_d,
            "unattributed": unattributed_d,
            "awaitingMapping": awaiting_d,
            "keptByPlatform": kept_d,
        },
        "statement": statement,
        "reconciles": reconciles,
        "sharedChargeback": {
            "useCases": use_cases,
            "method": "usage",
            "keptTotal": kept_d,
            "awaitingTotal": awaiting_d,
            "measuredCost": _r(measured_cost),
            "measuredPercent": _r(100.0 * measured_cost / shared_pool)
            if shared_pool
            else 0.0,
            "resources": shared_chargeback,
        },
        "foundry": {
            "sharedFoundryModelCost": _r(foundry_total),
            "attributedByProjectTag": _r(foundry_attributed),
            "notAttributed": _r(foundry_total - foundry_attributed),
            "attributedPercent": _r(100.0 * foundry_attributed / foundry_total)
            if foundry_total
            else 0.0,
        },
        "breakdowns": {
            "byService": _split_rows(
                by_service, ("workloadid", "service"), direct_d, lambda k: k[0]
            ),
            "byAgent": _split_rows(
                by_agent_labelled, ("workloadid", "agentid"), direct_d, lambda k: k[0]
            ),
            "byEnvironment": _split_rows(
                by_environment,
                ("workloadid", "environment"),
                {None: total_d},
                keep_zero=False,
            ),
            "byCostCenter": _split_rows(
                by_costcenter, ("costcenter",), {None: total_d}, keep_zero=False
            ),
            "sharedByService": shared_rows,
        },
        "compliance": {
            "attributedPercent": _r(100.0 * attributed / total) if total else 100.0,
            "costWithMissingTags": _r(missing_cost),
            "costWithMissingTagsPercent": _r(100.0 * missing_cost / total)
            if total
            else 0.0,
            "mandatoryTags": list(rules.mandatory_tags),
            "resources": resources,
        },
        "warnings": warnings,
        "tagFindings": _tag_messages(tag_findings, rules.tag_standard)
        + extra_tag_findings,
        "resources": resource_rows,
        "foundryResources": _foundry_rows(foundry_detail, resource_rows),
        "tagFindingTable": sorted(
            _tag_table(tag_findings, rules.tag_standard) + extra_table,
            key=lambda f: (-abs(f["cost"]), f["finding"], f["tag"], f["found"]),
        ),
        "policy": policy,
        "attention": attention,
        "daily": [
            {"day": d, "cost": a}
            for d, a in zip(
                sorted(by_day),
                _apportion(
                    [by_day[d] for d in sorted(by_day)], _r(sum(by_day.values()))
                ),
            )
        ],
        "awaitingMapping": {"total": awaiting_d, "resources": awaiting_rows},
        "tagStandardVersion": rules.tag_standard.get("version", ""),
    }


def _name_project(name: str) -> str:
    """The project in a Foundry project-level row's resource name (AIF-AZEU-AIP-ACC-DEV@PROJ-AZEU-AIP-ACC-CAE-DEV@AML ->
    proj-azeu-aip-acc-cae-dev), for rows without Foundry's project tag; "" for the resource's own rows."""
    parts = (name or "").split("@")
    return parts[1].strip().lower() if len(parts) > 1 else ""


def _base_name(name: str) -> str:
    """A resource's own name, lower case, without the "@project" suffix Foundry adds to project-level rows."""
    return (name or "").lower().split("@", 1)[0]


def _endpoint_parents(name: str) -> list:
    """Possible names of the resource a private endpoint serves: pe-<resource>, or pe-<resource>-<subresource>."""
    base = _base_name(name)
    if not base.startswith("pe-"):
        return []
    target = base[3:]
    candidates = [target]
    head, _, tail = target.rpartition("-")
    if head and tail in SUBRESOURCES:
        candidates.append(head)
    return candidates


_PROJECT_PREFIX = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-"
)


def _map_usage(
    key: str,
    entry,
    rules: Rules,
    known: set = frozenset(),
    owners: dict | None = None,
    projects: dict | None = None,
):
    """(target, project) for a usage key: "<database>/<container>" (Cosmos DB) or a single name. target is
    (workloadid, agentid) or None; workloadid may be a use case, "shared" or "platform". The first rule that applies wins
    (naming convention, README; AI Search indexes and blob containers: tagging standard, section 5.2):
      1. a container named after a Foundry project's internal ID (the agent service's storage) -> that project's own
         workloadid tag (a project without a use case's workloadid: none);
      2. an explicit usageMapping line (exceptions, agent splits);
      3. a database aip-<workloadid> -> that use case;
      4. a container <workloadid>-<purpose> -> that use case;
      5. a container shared-<purpose> -> shared by design.
    Rules 3 and 4 apply only to known use cases, so a container such as app-logs isn't taken for a use case "app"."""
    lowered = (key or "").lower()
    database, _, container = lowered.rpartition("/")
    ids = (entry or {}).get(
        "projects"
    ) or {}  # agent storage: project internal ID -> project name
    m = _PROJECT_PREFIX.match(container)
    project = ids.get(m.group(1).replace("-", "")) if m and ids else None
    if project:
        target, agent = project_owner(project, projects)
        if target:
            return (target, agent), project
    explicit = rules.map_usage_key(key)
    if explicit:
        return explicit, project
    owner = (owners or {}).get(lowered)
    if (
        lowered.startswith("/subscriptions/") and owner
    ):  # a source resource: its own workloadid tag decides
        return (owner, ""), project
    if database.startswith("aip-") and database[4:] in known:
        return (database[4:], ""), project
    prefix = container.split("-", 1)[0] if "-" in container else ""
    if prefix in known:
        return (prefix, ""), project
    if prefix == SHARED_TARGET:
        return (SHARED_TARGET, ""), project
    return None, project


def _part_label(key: str) -> str:
    """A usage item as people read it: a source resource by its name, not its full resource ID."""
    key = str(key or "")
    return (
        key.rstrip("/").rsplit("/", 1)[-1]
        if key.lower().startswith("/subscriptions/")
        else key
    )


def _result(**kw) -> dict:
    base = {
        "alloc": {},
        "agents": {},
        "kept": 0.0,
        "awaiting": 0.0,
        "method": "",
        "basis": "",
        "kept_reason": "",
        "awaiting_reason": "",
        "awaiting_items": [],
        "fix": "",
        "parts": [],
    }
    base.update(kw)
    return base


def _kept(
    cost: float, rtype: str, measurable: str | None = None, reason: str | None = None
) -> dict:
    """The platform keeps the whole cost, with the reason (by resource type, or a measurement that couldn't be read)."""
    if reason is None:
        reason = (
            f"its {measurable} usage couldn't be read this month (see Warnings), so the platform keeps it"
            if measurable
            else KEPT_REASONS.get(rtype, DEFAULT_KEPT_REASON)
        )
    return _result(
        kept=cost, method="kept by the platform", basis=reason, kept_reason=reason
    )


def _from_fractions(cost: float, fractions: dict, method: str, basis: str) -> dict:
    """Split like another resource (a private endpoint like the resource it serves, the load balancer like the apps)."""
    alloc = {
        w: cost * f
        for w, f in fractions.items()
        if w not in ("__kept__", "__awaiting__")
    }
    return _result(
        alloc=alloc,
        kept=cost * fractions.get("__kept__", 0.0),
        awaiting=cost * fractions.get("__awaiting__", 0.0),
        method=method,
        basis=basis,
        kept_reason=basis,
        awaiting_reason=basis + "; part of that usage awaits mapping",
        fix="Resolved with that resource's mapping.",
    )


def _allocate_foundry(cost: float, kinds: dict, projects_read: bool = True) -> dict:
    """The shared Foundry's pool: usage without a project is kept by the platform (Foundry tags only models sold by
    Azure with their project: not Marketplace or other partner models); a project without a use case's workloadid (none, or
    platform-shared), or whose tags couldn't be read, awaits mapping."""
    reasons = []
    if kinds.get("no-project"):
        reasons.append(
            "Foundry records no project for this usage (Marketplace or other partner models, or calls "
            "outside a project)"
        )
    kept = kinds.get("no-project", 0.0)
    unknown = {
        k.split(":", 1)[1]: v for k, v in kinds.items() if k.startswith("project:")
    }
    awaiting = sum(unknown.values())
    whole = sum(kinds.values()) or 1.0
    kept_reason = "; ".join(reasons) + ", so the platform keeps it" if reasons else ""
    method = (
        "kept by the platform"
        if not awaiting
        else ("awaiting mapping" if not kept else "kept, and awaiting mapping")
    )
    why = (
        "Foundry project(s) without a use case's workloadid (a project belongs to one use case, never "
        "platform-shared)"
        if projects_read
        else "the Foundry projects' tags couldn't be read this month"
    )
    parts = (
        [
            {
                "part": NO_PROJECT,
                "workloadid": "",
                "agent": "",
                "kept": kinds["no-project"],
            }
        ]
        if kinds.get("no-project")
        else []
    )
    parts += [
        {
            "part": kind.split(":", 1)[1],
            "workloadid": "",
            "agent": "",
            "awaiting": amount,
        }
        for kind, amount in kinds.items()
        if kind.startswith("project:") and amount
    ]
    return _result(
        parts=parts,
        kept=kept,
        awaiting=awaiting,
        method=method,
        basis=kept_reason or why,
        kept_reason=kept_reason,
        awaiting_reason=why,
        awaiting_items=[
            (f"project {k}", 100 * v / whole)
            for k, v in sorted(unknown.items(), key=lambda kv: -kv[1])
        ],
        fix=FIXES[FOUNDRY_TYPE],
    )


def _allocate_measured(
    cost: float,
    entry,
    rules: Rules,
    known: set,
    owners: dict,
    rtype: str,
    name: str,
    projects: dict | None = None,
) -> dict:
    """Splits one shared resource by its measured usage: each consumer pays its share. The platform's own usage and usage
    shared by design are kept by the platform; usage that matches no one awaits mapping."""
    units = entry.get("units") or {}
    total = sum(v for v in units.values() if v and v > 0)
    mapped, unmatched, orphaned = (
        defaultdict(float),
        defaultdict(float),
        defaultdict(float),
    )
    of_projects = defaultdict(
        float
    )  # agent storage of a project without a use case's workloadid
    by_design = platform = 0.0
    declared = bool(entry.get("projects"))
    parts = []  # each usage item: (label, use case, agent, kind, usage)
    for key, value in units.items():
        if not value or value <= 0:
            continue
        target, project = _map_usage(key, entry, rules, known, owners, projects)
        label = _part_label(key) + (f" (project {project})" if project else "")
        if target and target[0] == SHARED_TARGET:
            by_design += value
            parts.append((label, "", "", "kept", value))
        elif target and target[0] == PLATFORM_TARGET:
            platform += value
            parts.append((label, "", "", "kept", value))
        elif target:
            mapped[target] += value
            parts.append((label, target[0], target[1], "charged", value))
        elif (
            declared
            and not project
            and _PROJECT_PREFIX.match((key or "").lower().rpartition("/")[2])
        ):
            orphaned[key] += value
            parts.append((label, "", "", "awaiting", value))
        elif project:
            of_projects[f"{key} (project {project})"] += value
            parts.append((label, "", "", "awaiting", value))
        else:
            unmatched[key] += value
            parts.append((label, "", "", "awaiting", value))
    alloc, agents = defaultdict(float), defaultdict(float)
    for (workload, agent), value in mapped.items():
        amount = cost * value / total
        alloc[workload] += amount
        if agent:
            agents[(workload, agent)] += amount
    kept_reasons = []
    if platform:
        kept_reasons.append("the platform's own usage")
    if by_design:
        kept_reasons.append(
            "usage shared by design (shared-<purpose> containers), with no record per consumer"
        )
    waiting = {**unmatched, **of_projects, **orphaned}
    awaiting_reasons = []
    if unmatched:
        awaiting_reasons.append(
            "usage items not named per the standard or mapped in rules.json"
        )
    if of_projects:
        names = sorted({k.rsplit("(project ", 1)[1].rstrip(")") for k in of_projects})
        awaiting_reasons.append(
            f"agent storage of Foundry project(s) {', '.join(names)}, which carry no use case's "
            "workloadid (a project belongs to one use case, never platform-shared)"
        )
    if orphaned:
        ids = sorted(
            {
                _PROJECT_PREFIX.match(k.lower().rpartition("/")[2]).group(1)
                for k in orphaned
            }
        )
        awaiting_reasons.append(
            f"agent storage named after Foundry project ID(s) {', '.join(ids)}, which match no project "
            "in the declared Foundry account(s)"
        )
    items = sorted(waiting.items(), key=lambda kv: (-kv[1], str(kv[0])))
    return _result(
        parts=[
            {"part": label, "workloadid": w, "agent": a, kind: cost * v / total}
            for label, w, a, kind, v in parts
        ],
        alloc=dict(alloc),
        agents=dict(agents),
        kept=cost * (by_design + platform) / total,
        awaiting=cost * sum(waiting.values()) / total,
        method="measured",
        basis=entry.get("signal", "measured usage"),
        kept_reason="kept by the platform: " + "; ".join(kept_reasons)
        if kept_reasons
        else "",
        awaiting_reason="; ".join(awaiting_reasons),
        awaiting_items=[(k, 100 * v / total) for k, v in items[:5]]
        + (
            [(f"and {len(items) - 5} more", 100 * sum(v for _, v in items[5:]) / total)]
            if len(items) > 5
            else []
        ),
        fix=" ".join(
            (
                [FIXES.get(rtype, DEFAULT_FIX)]
                if unmatched or orphaned or not of_projects
                else []
            )
            + ([FIXES[FOUNDRY_TYPE]] if of_projects else [])
        ),
    )


def statement_csv(report: dict) -> str:
    """The statement as CSV, for finance."""
    sfx = f"_{report['currency']}" if report.get("currency") else ""
    lines = [f"period,workloadid,costcenter,direct{sfx},shared_share{sfx},total{sfx}"]
    for s in report["statement"]:
        lines.append(
            f"{report['period']},{s['workloadid']},{s['costcenter']},{s['direct']},{s['sharedShare']},{s['total']}"
        )
    t = report["totals"]
    lines.append(
        f"{report['period']},platform-baseline,,{t['platformBaseline']},,{t['platformBaseline']}"
    )
    lines.append(
        f"{report['period']},unattributed,,{t['unattributed']},,{t['unattributed']}"
    )
    if t.get("keptByPlatform"):
        lines.append(
            f"{report['period']},kept-by-platform,,{t['keptByPlatform']},,{t['keptByPlatform']}"
        )
    if t.get("awaitingMapping"):
        lines.append(
            f"{report['period']},awaiting-mapping,,{t['awaitingMapping']},,{t['awaitingMapping']}"
        )
    lines.append(f"{report['period']},TOTAL,,,,{t['total']}")
    return "\n".join(lines) + "\n"
