"""Settings, read from environment variables (Function App settings) and the versioned rules file."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

# The eleven mandatory tags of the AI Platform Resource Tagging Standard v1.0 (section 2).
MANDATORY_TAGS = (
    "platform",
    "workloadid",
    "environment",
    "owner",
    "costcenter",
    "criticality",
    "dataclassification",
    "supportgroup",
    "lifecyclestatus",
    "service",
    "sharedresource",
)
PLATFORM_SHARED = "platform-shared"
SHARED_CONSUMPTION = "shared-consumption"
PLATFORM_BASELINE = "platform-baseline"
# Reserved targets for foundryProjects and usageMapping, besides a use case's workloadid:
SHARED_TARGET = "shared"  # split among use cases by the agreed rule, by design (no "unmatched" warning)
PLATFORM_TARGET = "platform"  # kept by the platform, not charged to use cases


@dataclass
class Rules:
    """How shared platform costs are split. Versioned in rules.json, so changes are reviewed in Git."""

    method: str = "proportional"  # "proportional" (to direct cost) or "fixed"
    fixed_percentages: dict = field(
        default_factory=dict
    )  # workloadid -> percent, used when method == "fixed"
    cost_column: str = (
        "EffectiveCost"  # EffectiveCost (amortised) or BilledCost (actual)
    )
    foundry_project_tag: str = (
        "project"  # tag Foundry adds to usage of models sold by Azure (preview)
    )
    foundry_projects: dict = field(
        default_factory=dict
    )  # Foundry project name -> workloadid
    foundry_agent_tag: str = "agent.name"  # tag Foundry adds when an agent calls a model (from November 2026)
    foundry_agents: dict = field(
        default_factory=dict
    )  # Foundry agent name -> agentid (unmapped names are used as is)
    # Measured usage: ordered (text, workloadid, agentid) rules; a usage key (container, index, resource ID) containing
    # the text belongs to that use case (and agent). First match wins, so list specific texts first.
    usage_mapping: list = field(default_factory=list)
    # Shared resources whose cost is split by the agreed rule on purpose (no usage measurement applies to them yet),
    # by resource name; shown as "shared by design", without a warning.
    shared_by_design: frozenset = frozenset()
    mandatory_tags: tuple = MANDATORY_TAGS
    tag_standard: dict = field(
        default_factory=dict
    )  # allowed tag values from the tagging standard (rules.json)
    open_decisions: tuple = ()  # decisions still open: ({"decision", "owner"}, ...)

    @classmethod
    def load(cls, path: str | Path) -> Rules:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rules = cls(
            method=data.get("sharedCostMethod", "proportional"),
            fixed_percentages={
                k.lower(): float(v) for k, v in data.get("fixedPercentages", {}).items()
            },
            cost_column=data.get("costColumn", "EffectiveCost"),
            foundry_project_tag=data.get("foundryProjectTag", "project").lower(),
            foundry_projects={
                k.lower(): v.lower() for k, v in data.get("foundryProjects", {}).items()
            },
            foundry_agent_tag=data.get("foundryAgentTag", "agent.name").lower(),
            foundry_agents={
                k.lower(): v.lower() for k, v in data.get("foundryAgents", {}).items()
            },
            usage_mapping=[
                (
                    m["contains"].lower(),
                    m["workloadid"].lower(),
                    (m.get("agentid") or "").lower(),
                )
                for m in data.get("usageMapping", [])
            ],
            mandatory_tags=tuple(data.get("mandatoryTags", MANDATORY_TAGS)),
            shared_by_design=frozenset(
                n.lower() for n in data.get("sharedByDesign", [])
            ),
            tag_standard={
                k: v
                for k, v in data.get("tagStandard", {}).items()
                if not k.startswith("_")
            },
            open_decisions=tuple(
                d
                for d in data.get("openDecisions", [])
                if isinstance(d, dict) and d.get("decision")
            ),
        )
        rules.validate()
        return rules

    def map_usage_key(self, key: str):
        """Returns (workloadid, agentid) for a usage key, or None if no rule matches."""
        k = (key or "").lower()
        for text, workload, agent in self.usage_mapping:
            if text and text in k:
                return workload, agent
        return None

    def validate(self) -> None:
        if self.method not in ("proportional", "fixed"):
            raise ValueError(
                f"sharedCostMethod must be 'proportional' or 'fixed', not {self.method!r}"
            )
        if self.cost_column not in ("EffectiveCost", "BilledCost"):
            raise ValueError(
                f"costColumn must be 'EffectiveCost' or 'BilledCost', not {self.cost_column!r}"
            )
        if self.method == "fixed":
            total = sum(self.fixed_percentages.values())
            if abs(total - 100.0) > 0.001:
                raise ValueError(f"fixedPercentages must add up to 100, not {total}")


def _environment(value: str) -> str:
    """'' (no filter), or dev, qa or prod; any other value is a configuration error."""
    if not (value or "").strip():
        return ""
    from chargeback.environments import normalise

    return normalise(value)


@dataclass
class Settings:
    exports_account_url: str = ""  # https://<account>.blob.core.windows.net
    exports_container: str = "exports"
    exports_prefix: str = ""  # directory path of the export inside the container
    results_container: str = "chargeback"
    subscription_ids: tuple = ()  # AI Platform subscriptions to include; empty = all in the export
    months_to_build: int = 2  # current and previous month on each daily run
    rules_path: str = str(Path(__file__).resolve().parent.parent / "rules.json")
    require_principal: bool = (
        True  # reject API calls that don't come through Static Web Apps sign-in
    )
    usage_cosmos_account_ids: tuple = ()  # Cosmos DB account resource IDs to measure per container
    usage_search_services: tuple = ()  # AI Search service names to measure per index (logs in the workspace)
    usage_law_workspace_id: str = (
        ""  # Log Analytics workspace (customer) ID holding the logs
    )
    usage_law_resource_name: str = (
        ""  # the workspace's resource name, to measure its own ingestion per source
    )
    report_environment: str = (
        ""  # dev, qa or prod: only that environment's resources; empty = all
    )
    usage_foundry_account_ids: tuple = ()  # Foundry accounts whose projects' agent storage is mapped by project name

    @classmethod
    def from_env(cls) -> Settings:
        subs = os.environ.get("AIP_SUBSCRIPTION_IDS", "")
        return cls(
            exports_account_url=os.environ.get("EXPORTS_ACCOUNT_URL", ""),
            exports_container=os.environ.get("EXPORTS_CONTAINER", "exports"),
            exports_prefix=os.environ.get("EXPORTS_PREFIX", ""),
            results_container=os.environ.get("RESULTS_CONTAINER", "chargeback"),
            subscription_ids=tuple(
                s.strip().lower() for s in subs.split(",") if s.strip()
            ),
            months_to_build=int(os.environ.get("MONTHS_TO_BUILD", "2")),
            rules_path=os.environ.get("RULES_PATH", cls.rules_path),
            require_principal=os.environ.get("REQUIRE_PRINCIPAL", "true").lower()
            != "false",
            usage_cosmos_account_ids=tuple(
                x.strip()
                for x in os.environ.get("USAGE_COSMOS_ACCOUNT_IDS", "").split(",")
                if x.strip()
            ),
            usage_search_services=tuple(
                x.strip()
                for x in os.environ.get("USAGE_SEARCH_SERVICES", "").split(",")
                if x.strip()
            ),
            usage_law_workspace_id=os.environ.get("USAGE_LAW_WORKSPACE_ID", ""),
            report_environment=_environment(os.environ.get("REPORT_ENVIRONMENT", "")),
            usage_foundry_account_ids=tuple(
                x.strip()
                for x in os.environ.get("USAGE_FOUNDRY_ACCOUNT_IDS", "").split(",")
                if x.strip()
            ),
            usage_law_resource_name=os.environ.get("USAGE_LAW_RESOURCE_NAME", ""),
        )
