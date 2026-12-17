"""Test data, generated in code: nothing is hard-coded or read from data files.

The sample platform is built from rules: its use cases and agents from the real rules (api/rules.json), resource names
from the naming standard, tags from the tagging standard. Amounts (daily costs, usage, container volumes) come from a
seeded random generator: realistic, and identical on every run, so a failure can always be reproduced. On top of it:
FOCUS exports laid out like real ones, the demo rules, and the scenario combinations the tests run through.

The sample includes deliberate gaps (an untagged storage account, a shared registry without chargebackmodel) so
every path of the report is exercised.

For a local demo run, from the repository root:
    uv run python tests/factories.py --out sample-export --month 2026-11 [--second-use-case]
It writes the export, plus demo-rules.json and demo-usage.json, under --out.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import itertools
import json
import random
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 2026  # change it to get a different, equally valid, sample
ENV = "dev"
SECOND_USE_CASE = "uc2"  # the test-only second use case, sharing the platform

COLUMNS = [
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "BillingCurrency",
    "BilledCost",
    "EffectiveCost",
    "ChargeCategory",
    "SubAccountId",
    "SubAccountName",
    "ResourceId",
    "ResourceName",
    "ResourceType",
    "ServiceName",
    "x_ResourceGroupName",
    "x_ResourceType",
    "Tags",
]

# As in Microsoft's FOCUS export: ResourceType is a display name, and x_ResourceType the Azure Resource Manager type code.
DISPLAY_NAMES = {
    "microsoft.app/managedenvironments": "Container Apps Environment",
    "microsoft.app/containerapps": "Container App",
    "microsoft.operationalinsights/workspaces": "Log Analytics workspace",
    "microsoft.apimanagement/service": "API Management service",
    "microsoft.containerregistry/registries": "Container registry",
    "microsoft.search/searchservices": "Search service",
    "microsoft.storage/storageaccounts": "Storage account",
    "microsoft.documentdb/databaseaccounts": "Azure Cosmos DB account",
    "microsoft.keyvault/vaults": "Key vault",
    "microsoft.cognitiveservices/accounts": "Foundry",
    "microsoft.network/loadbalancers": "Load balancer",
    "microsoft.network/privateendpoints": "Private endpoint",
}


def display_name(rtype: str) -> str:
    """The FOCUS ResourceType display name for an Azure Resource Manager type code (never the code itself)."""
    return DISPLAY_NAMES.get(
        rtype.lower(), rtype.rsplit("/", 1)[-1].capitalize() + " resource"
    )


# The platform's shared services, as the naming and tagging standards define them:
# (name pattern, resource type, service name, service tag, chargebackmodel). None: the deliberate gap.
SHARED_SERVICES = [
    (
        "ACA-AZEU-AIP-SHD-{ENV}",
        "microsoft.app/managedenvironments",
        "Azure Container Apps",
        "app-runtime",
        "shared-consumption",
    ),
    (
        "LAW-AZEU-AIP-SHD-{ENV}",
        "microsoft.operationalinsights/workspaces",
        "Log Analytics",
        "observability",
        "shared-consumption",
    ),
    (
        "apim-azeu-aip-shd-{env}",
        "microsoft.apimanagement/service",
        "API Management",
        "ai-gateway",
        "platform-baseline",
    ),
    (
        "crazeuaipshd{env}",
        "microsoft.containerregistry/registries",
        "Container Registry",
        "container-registry",
        None,
    ),
    (
        "srch-azeu-aip-shd-aif-{env}",
        "microsoft.search/searchservices",
        "Azure AI Search",
        "knowledge-retrieval",
        "shared-consumption",
    ),
    (
        "azeuaipshdaif{env}",
        "microsoft.storage/storageaccounts",
        "Storage",
        "document-store",
        "shared-consumption",
    ),
    (
        "cosmos-azeu-aip-shd-aif-{env}",
        "microsoft.documentdb/databaseaccounts",
        "Azure Cosmos DB",
        "data-platform",
        "shared-consumption",
    ),
    (
        "KV-AZEU-AIP-SHD-AIF-{ENV}",
        "microsoft.keyvault/vaults",
        "Key Vault",
        "secrets",
        "platform-baseline",
    ),
]
FOUNDRY = (
    "AIF-AZEU-AIP-SHD-{ENV}",
    "microsoft.cognitiveservices/accounts",
    "Foundry Models",
    "model-hosting",
)
# Foundry's agent service names a project's Cosmos DB containers <project internal ID>-<one of these>.
AGENT_SERVICE_CONTAINERS = (
    "run-state-v1",
    "thread-message-store",
    "system-thread-message-store",
    "agent-entity-store",
    "agent-definitions-v1",
)


def _rng(*key) -> random.Random:
    """A generator seeded by SEED and a key, so each value stays the same whatever else changes."""
    return random.Random(":".join(map(str, (SEED, *key))))


def _names(pattern: str, env: str = ENV) -> str:
    return pattern.format(env=env.lower(), ENV=env.upper())


def rules_file_data() -> dict:
    return json.loads((ROOT / "api" / "rules.json").read_text(encoding="utf-8"))


def use_cases() -> dict:
    """The platform's use cases with agents, from the real rules' usage mapping: {workloadid: [agentid, ...]}."""
    found = {}
    for m in rules_file_data().get("usageMapping", []):
        if m.get("agentid"):
            found.setdefault(m["workloadid"].lower(), set()).add(m["agentid"].lower())
    return {w: sorted(a) for w, a in sorted(found.items())}


def subscription_id() -> str:
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"aip-finops-report-tests/{SEED}/subscription")
    )


def project_id(name: str) -> str:
    """A Foundry project's internal ID, generated from its name (stable)."""
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL, f"aip-finops-report-tests/{SEED}/project/{name.lower()}"
        )
    )


def _tags(**extra) -> dict:
    base = {
        "platform": "aip",
        "environment": ENV,
        "owner": "owner@infineum.com",
        "criticality": "low",
        "dataclassification": "confidential",
        "lifecyclestatus": "build",
        "costcenter": "dna",
        "supportgroup": "dna-run-team",
    }
    return {**base, **extra}


def _cost(name: str, *key) -> float:
    return round(_rng("cost", name, *key).uniform(0.05, 6.0), 2)


def _use_case_resources(uc: str, agents: list, env: str = ENV) -> list:
    """A use case's own container apps (one per agent) and its Foundry project's usage on the shared Foundry."""
    rg = f"RG-AZEU-AIP-{uc.upper()}-{env.upper()}"
    out = []
    for agent in agents:
        name = f"ca-azeu-aip-{uc}-{agent}-agt-{env}"
        out.append(
            (
                name,
                rg,
                "microsoft.app/containerapps",
                "Azure Container Apps",
                _tags(
                    workloadid=uc,
                    service="app-runtime",
                    sharedresource="false",
                    agentid=agent,
                ),
                _cost(name),
            )
        )
    foundry = _names(FOUNDRY[0], env)
    project = f"PROJ-AZEU-AIP-{uc.upper()}-{env.upper()}"
    shared = _tags(
        workloadid="platform-shared",
        service=FOUNDRY[3],
        sharedresource="true",
        chargebackmodel="shared-consumption",
        project=project,
    )
    for agent in agents or [""]:
        tags = {**shared, "agent.name": agent} if agent else shared
        out.append(
            (
                foundry,
                f"RG-AZEU-AIP-SHD-{env.upper()}",
                FOUNDRY[1],
                FOUNDRY[2],
                tags,
                _cost(foundry, project, agent),
            )
        )
    return out


def resources(second_use_case: bool = False, env: str = ENV) -> list:
    """The sample resources: (name, resource group, type, service name, tags, daily cost), generated from the rules."""
    shd_rg = f"RG-AZEU-AIP-SHD-{env.upper()}"
    out = []
    for pattern, rtype, svc, service_tag, model in SHARED_SERVICES:
        name = _names(pattern, env)
        tags = _tags(
            workloadid="platform-shared", service=service_tag, sharedresource="true"
        )
        if model:
            tags["chargebackmodel"] = model
        out.append((name, shd_rg, rtype, svc, tags, _cost(name)))
    foundry = _names(
        FOUNDRY[0], env
    )  # model usage without a project tag (for example Marketplace models)
    out.append(
        (
            foundry,
            shd_rg,
            FOUNDRY[1],
            FOUNDRY[2],
            _tags(
                workloadid="platform-shared",
                service=FOUNDRY[3],
                sharedresource="true",
                chargebackmodel="shared-consumption",
            ),
            _cost(foundry, "untagged"),
        )
    )
    primary = use_cases()
    for uc, agents in primary.items():
        out += _use_case_resources(uc, agents, env)
    first = next(iter(primary))
    untagged = f"azeuaipshd{env}"  # deliberate gap: a storage account without tags
    out.append(
        (
            untagged,
            f"RG-AZEU-AIP-{first.upper()}-{env.upper()}",
            "microsoft.storage/storageaccounts",
            "Storage",
            {},
            _cost(untagged),
        )
    )
    if second_use_case:
        out += _use_case_resources(SECOND_USE_CASE, [f"{SECOND_USE_CASE}a"], env)
    return out


def rows(month: str, days: int, second_use_case: bool = False):
    sub = subscription_id()
    for day in range(1, days + 1):
        for name, rg, rtype, svc, tags, daily in resources(second_use_case):
            rid = f"/subscriptions/{sub}/resourceGroups/{rg}/providers/{rtype}/{name}"
            yield {
                "ChargePeriodStart": f"{month}-{day:02d}T00:00:00Z",
                "ChargePeriodEnd": f"{month}-{day:02d}T23:59:59Z",
                "BillingCurrency": "GBP",
                "BilledCost": f"{daily:.2f}",
                "EffectiveCost": f"{daily:.2f}",
                "ChargeCategory": "Usage",
                "SubAccountId": f"/subscriptions/{sub}",
                "SubAccountName": "AIP DEV",
                "ResourceId": rid,
                "ResourceName": name,
                "ResourceType": display_name(rtype),
                "ServiceName": svc,
                "x_ResourceGroupName": rg,
                "x_ResourceType": rtype,
                "Tags": json.dumps(tags),
            }


def write(
    out: Path,
    month: str,
    days: int,
    run_id: str = "run-0001",
    gz: bool = True,
    second_use_case: bool = False,
) -> Path:
    y, m = month.split("-")
    folder = out / "aip" / "aip-focus-daily" / f"{y}{m}01-{y}{m}30" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS)
    w.writeheader()
    for r in rows(month, days, second_use_case):
        w.writerow(r)
    data = buf.getvalue().encode("utf-8")
    path = folder / ("part_0_0001.csv.gz" if gz else "part_0_0001.csv")
    path.write_bytes(gzip.compress(data) if gz else data)
    write_manifest(folder, out, [path])
    return path


def write_manifest(
    folder: Path, root: Path, files: list, rows_override: dict | None = None
) -> None:
    """The run's manifest.json in Cost Management's format: the files of the run and the data rows in each (counted
    from the files themselves), and their total. rows_override: {file name: rows} to describe a file differently."""
    blobs = []
    for f in files:
        data = (
            gzip.decompress(f.read_bytes())
            if f.name.endswith(".gz")
            else f.read_bytes()
        )
        rows = (rows_override or {}).get(
            f.name, max(len(data.decode("utf-8-sig").splitlines()) - 1, 0)
        )
        blobs.append(
            {
                "blobName": f.relative_to(root).as_posix(),
                "byteCount": f.stat().st_size,
                "dataRowCount": rows,
            }
        )
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "manifestVersion": "2024-04-01",
                "byteCount": sum(b["byteCount"] for b in blobs),
                "blobCount": len(blobs),
                "dataRowCount": sum(b["dataRowCount"] for b in blobs),
                "exportConfig": {
                    "exportName": "aip-focus-daily",
                    "type": "FocusCost",
                    "timeFrame": "MonthToDate",
                },
                "runInfo": {"runId": folder.name},
                "blobs": blobs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------------------------------------------
# Demo rules and usage


def demo_rules() -> dict:
    """The real rules (api/rules.json), plus the mappings of the test-only second use case."""
    rules = rules_file_data()
    rules["_comment"] = (
        "Demo only: api/rules.json plus the mappings of the test-only second use case."
    )
    rules["usageMapping"] = [
        *rules.get("usageMapping", []),
        {"contains": f"{SECOND_USE_CASE}-", "workloadid": SECOND_USE_CASE},
    ]
    return rules


def write_demo_rules(folder: Path) -> Path:
    path = Path(folder) / "demo-rules.json"
    path.write_text(json.dumps(demo_rules(), indent=2), encoding="utf-8")
    return path


_RULES_DIR = None


def demo_rules_file() -> Path:
    """The demo rules as a file (some code paths take a path), written once per test run."""
    global _RULES_DIR
    if _RULES_DIR is None:
        _RULES_DIR = tempfile.TemporaryDirectory(prefix="finops-demo-rules-")
    path = Path(_RULES_DIR.name) / "demo-rules.json"
    return path if path.exists() else write_demo_rules(Path(_RULES_DIR.name))


PROJECTS_KEY = "(foundry projects)"  # the collector's key for the projects' tags (chargeback.config; a test checks it)


def projects(second_use_case: bool = True, env: str = ENV) -> dict:
    """The shared Foundry's projects and their own tags, as Azure returns them: one project per use case, tagged with its
    workloadid, and the platform's shared project tagged platform-shared. Generated from the use cases."""
    found = {f"proj-azeu-aip-{uc}-{env}": {"workloadid": uc} for uc in use_cases()}
    if second_use_case:
        found[f"proj-azeu-aip-{SECOND_USE_CASE}-{env}"] = {
            "workloadid": SECOND_USE_CASE
        }
    found[f"proj-azeu-aip-shd-{env}"] = {"workloadid": "platform-shared"}
    return found


def projects_usage(second_use_case: bool = True) -> dict:
    """Only the projects' tags, as the collector returns them when there's no other measured usage."""
    return {
        PROJECTS_KEY: {
            "signal": "Foundry projects and their tags (Azure Resource Manager)",
            "projects": projects(second_use_case),
        }
    }


def demo_usage(second_use_case: bool = True) -> dict:
    """Measured usage for the sample's shared resources, as the usage collector returns it, generated from the same
    use cases and agents: Cosmos DB per container, AI Search per index, Log Analytics per source resource."""
    teams = dict(use_cases())
    if second_use_case:
        teams[SECOND_USE_CASE] = [f"{SECOND_USE_CASE}a"]
    sub = subscription_id()
    cosmos, search, logs = {}, {}, {}
    for uc, agents in teams.items():
        for agent in agents:
            key = f"{agent}-telemetry" if uc != SECOND_USE_CASE else f"{uc}-telemetry"
            cosmos[key] = _rng("cosmos-units", uc, agent).randint(100_000, 1_000_000)
            app = f"ca-azeu-aip-{uc}-{agent}-agt-{ENV}"
            logs[
                f"/subscriptions/{sub}/resourceGroups/RG-AZEU-AIP-{uc.upper()}-{ENV.upper()}/providers/"
                f"Microsoft.App/containerApps/{app}"
            ] = float(_rng("log-bytes", app).randint(10**8, 5 * 10**9))
        search[f"{uc}-knowledge"] = _rng("search-queries", uc).randint(100, 1_000)
    aca = _names(SHARED_SERVICES[0][0])
    logs[
        f"/subscriptions/{sub}/resourceGroups/RG-AZEU-AIP-SHD-{ENV.upper()}/providers/Microsoft.App/"
        f"managedEnvironments/{aca}"
    ] = float(_rng("log-bytes", aca).randint(10**8, 5 * 10**9))
    return {
        _names("cosmos-azeu-aip-shd-aif-{env}"): {
            "signal": "Cosmos DB request units per container",
            "units": cosmos,
        },
        _names("srch-azeu-aip-shd-aif-{env}"): {
            "signal": "AI Search queries per index",
            "units": search,
        },
        _names("LAW-AZEU-AIP-SHD-{ENV}"): {
            "signal": "Log Analytics billable data per source resource",
            "units": logs,
        },
        **projects_usage(second_use_case),
    }


# ---------------------------------------------------------------------------------------------------------------
# The shared Cosmos DB account, generated from the naming rules (tagging standard, section 4.13)


def cosmos_account() -> dict:
    """The shared Cosmos DB account's containers: each use case's database aip-<workloadid> (one container per agent,
    dedicated manual throughput; or one autoscale container without agents), the agent service's containers of the
    shared Foundry project, and those of a deleted project (orphaned storage). Volumes and the account's throughput
    cost over 14 days come from the seeded generator."""
    shared = project_id(f"PROJ-AZEU-AIP-SHD-{ENV.upper()}")
    orphan = project_id("a-deleted-project")
    containers = []
    owners = dict(use_cases())
    for uc, agents in sorted(owners.items()):
        for agent in agents:
            containers.append(
                {
                    "database": f"aip-{uc}",
                    "container": f"{uc}-{agent}",
                    "owner": uc,
                    "agent": agent,
                    "mode": "manual",
                    "rus": 400,
                }
            )
        if not agents:
            containers.append(
                {
                    "database": f"aip-{uc}",
                    "container": f"{uc}-telemetry",
                    "owner": uc,
                    "agent": "",
                    "mode": "autoscale",
                    "rus": 1000,
                }
            )
    for suffix in AGENT_SERVICE_CONTAINERS:
        containers.append(
            {
                "database": "enterprise_memory",
                "container": f"{shared}-{suffix}",
                "owner": "shared",
                "agent": "",
                "mode": "autoscale",
                "rus": 1000,
            }
        )
    for suffix in AGENT_SERVICE_CONTAINERS[1:4]:
        containers.append(
            {
                "database": "enterprise_memory",
                "container": f"{orphan}-{suffix}",
                "owner": "orphaned",
                "agent": "",
                "mode": "autoscale",
                "rus": 1000,
            }
        )
    for c in containers:
        c["units"] = _rng("container-units", c["container"]).randint(1, 50)
    return {
        "shared": shared,
        "orphaned": orphan,
        "containers": containers,
        "hours": 14 * 24,
        "throughputCost": round(_rng("throughput-cost").uniform(40.0, 60.0), 2),
    }


# ---------------------------------------------------------------------------------------------------------------
# Scenario combinations: every combination of these settings is generated and run by tests/test_scenarios.py.

SCENARIO_AXES = {
    "second_use_case": (False, True),  # one use case, or two sharing the platform
    "measured_usage": (
        False,
        True,
    ),  # measured usage collected, or none (the platform keeps what needs it)
    "gzip": (True, False),  # the export's file format
    "days": (1, 30),  # a one-day export, or a full month
}


def scenarios() -> list[dict]:
    """Every combination of SCENARIO_AXES, each a dict with an id."""
    names = list(SCENARIO_AXES)
    out = []
    for values in itertools.product(*(SCENARIO_AXES[n] for n in names)):
        s = dict(zip(names, values))
        s["id"] = "-".join(f"{n}={v}" for n, v in s.items())
        out.append(s)
    return out


def expected_total(days: int, second_use_case: bool = False) -> float:
    """The export's total cost, computed from the generated resources (not from the written file)."""
    return round(
        days * sum(round(daily, 2) for *_, daily in resources(second_use_case)), 2
    )


def expected_figures(days: int, second_use_case: bool = False) -> dict:
    """The report's key figures, computed independently from the generated resources' tags (not by the engine), so
    the tests can check the engine and the workbook against them. Amounts over `days` days, rounded to the cent."""
    sums = {
        "total": 0.0,
        "sharedPool": 0.0,
        "platformBaseline": 0.0,
        "unattributed": 0.0,
        "foundryModels": 0.0,
        "fromProjects": 0.0,
    }
    direct, from_projects = {}, {}
    apps, follows_apps, kept = (
        {},
        0.0,
        0.0,
    )  # shared cost without usage data: follows the apps, or the platform keeps it
    for name, rg, rtype, svc, tags, daily in resources(second_use_case):
        cost = round(daily, 2)
        workload = tags.get("workloadid")
        if rtype == "microsoft.app/containerapps" and workload:
            owner = "platform" if workload == "platform-shared" else workload
            apps[owner] = apps.get(owner, 0.0) + cost
        if (
            workload == "platform-shared"
            and not tags.get("project")
            and tags.get("chargebackmodel") == "shared-consumption"
        ):
            if rtype == "microsoft.app/managedenvironments" or (
                rtype == "microsoft.network/loadbalancers"
                and rg.lower().startswith("me_")
            ):
                follows_apps += (
                    cost  # the environment serves only the apps: it follows their usage
                )
            else:
                kept += cost  # no usage recorded in this sample: the platform keeps it
        sums["total"] += cost
        workload = tags.get("workloadid")
        if rtype == FOUNDRY[1]:
            sums["foundryModels"] += cost
        if not workload:
            sums["unattributed"] += cost
        elif workload == "platform-shared" and tags.get("project"):
            uc = tags["project"].lower().split("-")[3]  # PROJ-AZEU-AIP-<UC>-<ENV>
            direct[uc] = direct.get(uc, 0.0) + cost
            from_projects[uc] = from_projects.get(uc, 0.0) + cost
            sums["fromProjects"] += cost
        elif workload == "platform-shared":
            sums[
                "sharedPool"
                if tags.get("chargebackmodel") == "shared-consumption"
                else "platformBaseline"
            ] += cost
        else:
            direct[workload] = direct.get(workload, 0.0) + cost
    out = {k: round(days * v, 2) for k, v in sums.items()}
    out["direct"] = {k: round(days * v, 2) for k, v in direct.items()}
    out["fromProject"] = {k: round(days * v, 2) for k, v in from_projects.items()}
    whole = sum(apps.values())
    share = (
        {k: follows_apps * v / whole for k, v in apps.items() if k != "platform"}
        if whole
        else {}
    )
    out["sharedShare"] = {k: round(days * v, 2) for k, v in share.items()}
    out["keptByPlatform"] = round(days * (kept + follows_apps - sum(share.values())), 2)
    out["awaitingMapping"] = 0.0
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description="Write a generated FOCUS export and the demo rules and usage."
    )
    p.add_argument("--out", default="sample-export")
    p.add_argument("--month", default="2026-11")
    p.add_argument("--days", type=int, default=30)
    p.add_argument(
        "--second-use-case",
        action="store_true",
        help="add the test-only second use case",
    )
    a = p.parse_args()
    out = Path(a.out)
    print("wrote", write(out, a.month, a.days, second_use_case=a.second_use_case))
    print("wrote", write_demo_rules(out))
    (out / "demo-usage.json").write_text(
        json.dumps(demo_usage(a.second_use_case), indent=2), encoding="utf-8"
    )
    print("wrote", out / "demo-usage.json")
