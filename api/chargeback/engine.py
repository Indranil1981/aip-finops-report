"""Builds the chargeback report for one month from normalised cost rows.

Classification follows the AI Platform Resource Tagging Standard v1.0:
- workloadid = <use case>                                  -> direct cost of that use case
- workloadid = platform-shared, chargebackmodel = shared-consumption -> shared pool, split between use cases
- workloadid = platform-shared, chargebackmodel = platform-baseline  -> kept by the platform
- workloadid = platform-shared with a Foundry project tag mapped in rules.json -> direct cost of that use case,
  per agent when Foundry also tags the agent (agent.name, from November 2026)
  (one Foundry project per use case on a shared Foundry resource; the project tag is a Foundry preview feature)
- no valid workloadid                                      -> unattributed (shown on the tag compliance view)

The statement always reconciles: use cases + platform baseline + unattributed + unallocated shared = total.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone

from .config import PLATFORM_BASELINE, PLATFORM_SHARED, SHARED_CONSUMPTION, Rules
from .focus import CostRow

ROUND = 2
NO_AGENT = "(shared by agents)"
FOUNDRY_TYPE = "microsoft.cognitiveservices/accounts"


def _r(x: float) -> float:
    return round(x + 0.0, ROUND)


def _sorted_rows(d: dict, key_names: tuple) -> list:
    rows = [dict(zip(key_names, k if isinstance(k, tuple) else (k,)), cost=_r(v)) for k, v in d.items()]
    return sorted(rows, key=lambda r: -r["cost"])


def build_report(rows: list[CostRow], rules: Rules, period: str) -> dict:
    total = 0.0
    direct = defaultdict(float)                 # workloadid -> cost
    cost_centres = defaultdict(Counter)         # workloadid -> Counter(costcenter -> cost)
    shared_pool = 0.0
    baseline = 0.0
    unattributed = 0.0
    by_service = defaultdict(float)             # (workloadid, service)
    by_agent = defaultdict(float)               # (workloadid, agentid)
    by_environment = defaultdict(float)         # (workloadid, environment)
    by_costcenter = defaultdict(float)          # costcenter
    shared_by_service = defaultdict(float)      # (service, chargebackmodel)
    missing_cost = 0.0
    missing_by_resource = defaultdict(lambda: {"cost": 0.0, "missing": set(), "name": "", "group": ""})
    currencies = Counter()
    warnings = []
    unknown_model_cost = 0.0
    from_project = defaultdict(float)           # workloadid -> shared Foundry cost charged via the project tag
    unknown_projects = Counter()
    shared_cc_moved = defaultdict(float)
    foundry_total = 0.0                         # model cost on shared Foundry resources
    foundry_attributed = 0.0                    # of which charged to a use case through the project tag

    for row in rows:
        c = row.cost
        total += c
        currencies[row.currency] += 1
        tags = row.tags
        workload = tags.get("workloadid", "").lower()
        service = tags.get("service", "").lower() or "(no service tag)"
        environment = tags.get("environment", "").lower() or "(no environment tag)"
        costcenter = tags.get("costcenter", "") or "(no costcenter tag)"

        missing = [t for t in rules.mandatory_tags if not tags.get(t)]
        if missing:
            missing_cost += c
            key = row.resource_id or f"{row.resource_group}/{row.resource_name}" or "(no resource id)"
            m = missing_by_resource[key]
            m["cost"] += c
            m["missing"].update(missing)
            m["name"] = row.resource_name
            m["group"] = row.resource_group

        if not workload:
            unattributed += c
            continue

        by_costcenter[costcenter] += c
        by_environment[(workload, environment)] += c

        if workload == PLATFORM_SHARED:
            project = tags.get(rules.foundry_project_tag, "").lower()
            is_foundry = row.resource_type.lower() == FOUNDRY_TYPE
            if project:
                target = rules.foundry_projects.get(project)
                if target:
                    agent = tags.get(rules.foundry_agent_tag, "").lower()
                    direct[target] += c
                    from_project[target] += c
                    foundry_total += c
                    foundry_attributed += c
                    by_service[(target, service)] += c
                    by_agent[(target, rules.foundry_agents.get(agent, agent) if agent else NO_AGENT)] += c
                    shared_cc_moved[costcenter] += c
                    by_environment[(PLATFORM_SHARED, environment)] -= c
                    by_environment[(target, environment)] += c
                    continue
                unknown_projects[project] += c
            if is_foundry:
                foundry_total += c
            model = tags.get("chargebackmodel", "").lower()
            if model == SHARED_CONSUMPTION:
                shared_pool += c
            else:
                if model != PLATFORM_BASELINE:
                    unknown_model_cost += c
                baseline += c
                model = model or "(none)"
            shared_by_service[(service, model)] += c
            continue

        direct[workload] += c
        cost_centres[workload][costcenter] += c
        by_service[(workload, service)] += c
        by_agent[(workload, tags.get("agentid", "").lower() or NO_AGENT)] += c

    for project, cost in sorted(unknown_projects.items()):
        warnings.append(f"Foundry project '{project}' ({_r(cost)}) isn't mapped to a use case in rules.json "
                        "(foundryProjects); its cost was treated as shared.")
    if unknown_model_cost:
        warnings.append(
            f"{_r(unknown_model_cost)} of platform-shared cost has no valid chargebackmodel; treated as platform-baseline "
            "(tagging standard, section 4.12)."
        )

    for workload, cost in from_project.items():
        cc_counter = cost_centres.get(workload)
        cc = cc_counter.most_common(1)[0][0] if cc_counter else "(no costcenter tag)"
        by_costcenter[cc] += cost
    # Rows charged via the project tag carry the shared platform's costcenter; remove them from that bucket.
    for row_cc, cost in shared_cc_moved.items():
        by_costcenter[row_cc] -= cost

    # ---- share out the shared pool
    shares, unallocated = _allocate(shared_pool, direct, rules, warnings)

    statement = []
    for workload in sorted(direct, key=lambda w: -direct[w]):
        cc_counter = cost_centres[workload]
        cc = cc_counter.most_common(1)[0][0] if cc_counter else ""
        if len(cc_counter) > 1:
            warnings.append(f"Use case '{workload}' carries more than one costcenter value: {sorted(cc_counter)}.")
        share = shares.get(workload, 0.0)
        statement.append({
            "workloadid": workload,
            "costcenter": cc,
            "direct": _r(direct[workload]),
            "fromFoundryProject": _r(from_project.get(workload, 0.0)),
            "sharedShare": _r(share),
            "sharePercent": _r(100.0 * share / shared_pool) if shared_pool else 0.0,
            "total": _r(direct[workload] + share),
        })

    charged = sum(direct.values()) + sum(shares.values())
    accounted = charged + baseline + unattributed + unallocated
    reconciles = abs(accounted - total) < 0.005 * max(1, len(statement) + 3)
    if not reconciles:  # pragma: no cover - guards against future logic errors
        warnings.append(f"Statement does not reconcile: accounted {accounted} against total {total}.")

    if len(currencies) > 1:
        warnings.append(f"More than one billing currency in the data: {sorted(currencies)}.")

    attributed = total - unattributed
    resources = sorted(
        ({"resource": k, "name": v["name"], "resourceGroup": v["group"], "cost": _r(v["cost"]),
          "missingTags": sorted(v["missing"])} for k, v in missing_by_resource.items()),
        key=lambda r: -r["cost"],
    )[:100]

    return {
        "period": period,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "currency": currencies.most_common(1)[0][0] if currencies else "",
        "costColumn": rules.cost_column,
        "sharedCostMethod": rules.method,
        "totals": {
            "total": _r(total),
            "chargedToUseCases": _r(charged),
            "direct": _r(sum(direct.values())),
            "fromFoundryProjects": _r(sum(from_project.values())),
            "sharedPool": _r(shared_pool),
            "platformBaseline": _r(baseline),
            "unattributed": _r(unattributed),
            "unallocatedShared": _r(unallocated),
        },
        "statement": statement,
        "reconciles": reconciles,
        "foundry": {
            "sharedFoundryModelCost": _r(foundry_total),
            "attributedByProjectTag": _r(foundry_attributed),
            "notAttributed": _r(foundry_total - foundry_attributed),
            "attributedPercent": _r(100.0 * foundry_attributed / foundry_total) if foundry_total else 0.0,
        },
        "breakdowns": {
            "byService": _sorted_rows(by_service, ("workloadid", "service")),
            "byAgent": _sorted_rows(by_agent, ("workloadid", "agentid")),
            "byEnvironment": _sorted_rows({k: v for k, v in by_environment.items() if abs(v) >= 0.005}, ("workloadid", "environment")),
            "byCostCenter": _sorted_rows({k: v for k, v in by_costcenter.items() if abs(v) >= 0.005}, ("costcenter",)),
            "sharedByService": _sorted_rows(shared_by_service, ("service", "chargebackmodel")),
        },
        "compliance": {
            "attributedPercent": _r(100.0 * attributed / total) if total else 100.0,
            "costWithMissingTags": _r(missing_cost),
            "costWithMissingTagsPercent": _r(100.0 * missing_cost / total) if total else 0.0,
            "mandatoryTags": list(rules.mandatory_tags),
            "resources": resources,
        },
        "warnings": warnings,
    }


def _allocate(pool: float, direct: dict, rules: Rules, warnings: list) -> tuple[dict, float]:
    """Returns (shares per use case, unallocated remainder)."""
    if pool == 0:
        return {}, 0.0
    if not direct:
        warnings.append("Shared-consumption cost exists but no use case has direct cost; it stays unallocated.")
        return {}, pool

    if rules.method == "fixed":
        shares = {}
        for workload in direct:
            if workload not in rules.fixed_percentages:
                warnings.append(f"Use case '{workload}' has no fixed percentage in rules.json; it receives no shared cost.")
        for workload, pct in rules.fixed_percentages.items():
            if workload in direct:
                shares[workload] = pool * pct / 100.0
            else:
                warnings.append(f"rules.json gives '{workload}' {pct}% but it has no cost this month; its part stays unallocated.")
        return shares, pool - sum(shares.values())

    base = sum(v for v in direct.values() if v > 0)
    if base <= 0:
        warnings.append("Use cases have no positive direct cost to share in proportion to; shared cost stays unallocated.")
        return {}, pool
    shares = {w: pool * max(v, 0.0) / base for w, v in direct.items()}
    return shares, 0.0


def statement_csv(report: dict) -> str:
    """The statement as CSV, for finance."""
    sfx = f"_{report['currency']}" if report.get("currency") else ""
    lines = [f"period,workloadid,costcenter,direct{sfx},shared_share{sfx},total{sfx}"]
    for s in report["statement"]:
        lines.append(f"{report['period']},{s['workloadid']},{s['costcenter']},{s['direct']},{s['sharedShare']},{s['total']}")
    t = report["totals"]
    lines.append(f"{report['period']},platform-baseline,,{t['platformBaseline']},,{t['platformBaseline']}")
    lines.append(f"{report['period']},unattributed,,{t['unattributed']},,{t['unattributed']}")
    if t["unallocatedShared"]:
        lines.append(f"{report['period']},unallocated-shared,,{t['unallocatedShared']},,{t['unallocatedShared']}")
    lines.append(f"{report['period']},TOTAL,,,,{t['total']}")
    return "\n".join(lines) + "\n"
