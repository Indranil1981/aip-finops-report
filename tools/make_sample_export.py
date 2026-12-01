"""Writes a synthetic Cost Management FOCUS export, laid out like a real one, for local runs and tests.

It uses the DEV naming and tags of the AI Platform Resource Tagging Standard, and includes deliberate gaps
(an untagged storage account, a shared resource without chargebackmodel) so every path is exercised.

    python tools/make_sample_export.py --out ./sample-export --month 2026-11
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
from pathlib import Path

SUB = "00000000-0000-0000-0000-0000000000d1"

BASE = {"platform": "aip", "environment": "dev", "owner": "xxx@infineum.com", "criticality": "low",
        "dataclassification": "confidential", "lifecyclestatus": "build"}
SHARED = dict(BASE, workloadid="platform-shared", costcenter="CC-DnA", supportgroup="dna-run-team")
ACC = dict(BASE, workloadid="acc", costcenter="CC-DnA", supportgroup="dna-run-team")

# (resource name, resource group, type, service name, tags, daily cost)
RESOURCES = [
    ("ACA-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.app/managedenvironments", "Azure Container Apps",
     dict(SHARED, service="app-runtime", sharedresource="true", chargebackmodel="shared-consumption"), 6.00),
    ("LAW-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.operationalinsights/workspaces", "Log Analytics",
     dict(SHARED, service="observability", sharedresource="true", chargebackmodel="shared-consumption"), 1.50),
    ("apim-azeu-aip-shd-dev", "RG-AZEU-AIP-SHD-DEV", "microsoft.apimanagement/service", "API Management",
     dict(SHARED, service="ai-gateway", sharedresource="true", chargebackmodel="platform-baseline"), 1.60),
    ("crazeuaipshddev", "RG-AZEU-AIP-SHD-DEV", "microsoft.containerregistry/registries", "Container Registry",
     dict(SHARED, service="container-registry", sharedresource="true"), 0.20),   # no chargebackmodel: gap
    # Shared Foundry resource with one project per use case. Usage of models sold by Azure carries the automatic
    # "project" tag (preview); usage without it (for example Claude or Marketplace models) stays shared.
    # ACC's project usage, tagged per agent by Foundry (agent.name, from November 2026): 2.50 + 1.50 = 4.00 a day.
    ("AIF-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.cognitiveservices/accounts", "Foundry Models",
     {**SHARED, "service": "model-hosting", "sharedresource": "true", "chargebackmodel": "shared-consumption",
      "project": "PROJ-AZEU-AIP-ACC-DEV", "agent.name": "cae"}, 2.50),
    ("AIF-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.cognitiveservices/accounts", "Foundry Models",
     {**SHARED, "service": "model-hosting", "sharedresource": "true", "chargebackmodel": "shared-consumption",
      "project": "PROJ-AZEU-AIP-ACC-DEV", "agent.name": "trc"}, 1.50),
    ("AIF-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.cognitiveservices/accounts", "Foundry Models",
     dict(SHARED, service="model-hosting", sharedresource="true", chargebackmodel="shared-consumption"), 0.50),
    ("srch-azeu-aip-shd-aif-dev", "RG-AZEU-AIP-SHD-DEV", "microsoft.search/searchservices", "Azure AI Search",
     dict(SHARED, service="knowledge-retrieval", sharedresource="true", chargebackmodel="shared-consumption"), 2.50),
    # The shared services behind the dedicated-Foundry cost: storage and Cosmos DB, shared by the use cases' projects.
    ("azeuaipshdaifdev", "RG-AZEU-AIP-SHD-DEV", "microsoft.storage/storageaccounts", "Storage",
     dict(SHARED, service="document-store", sharedresource="true", chargebackmodel="shared-consumption"), 0.30),
    ("cosmos-azeu-aip-shd-aif-dev", "RG-AZEU-AIP-SHD-DEV", "microsoft.documentdb/databaseaccounts", "Azure Cosmos DB",
     dict(SHARED, service="data-platform", sharedresource="true", chargebackmodel="shared-consumption"), 0.70),
    ("KV-AZEU-AIP-SHD-AIF-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.keyvault/vaults", "Key Vault",
     dict(SHARED, service="secrets", sharedresource="true", chargebackmodel="platform-baseline"), 0.05),
    ("ca-azeu-aip-acc-cae-agent-dev", "RG-AZEU-AIP-ACC-DEV", "microsoft.app/containerapps", "Azure Container Apps",
     dict(ACC, service="app-runtime", sharedresource="false", agentid="cae"), 2.00),
    ("ca-azeu-aip-acc-trc-agent-dev", "RG-AZEU-AIP-ACC-DEV", "microsoft.app/containerapps", "Azure Container Apps",
     dict(ACC, service="app-runtime", sharedresource="false", agentid="trc"), 1.00),
    ("azeuaipshddev", "RG-AZEU-AIP-ACC-DEV", "microsoft.storage/storageaccounts", "Storage", {}, 0.10),
]

COLUMNS = ["ChargePeriodStart", "ChargePeriodEnd", "BillingCurrency", "BilledCost", "EffectiveCost", "ChargeCategory",
           "SubAccountId", "SubAccountName", "ResourceId", "ResourceName", "ResourceType", "ServiceName",
           "x_ResourceGroupName", "Tags"]


# Optional second, test-only use case, to show shared costs split between two use cases (--second-use-case).
UC2 = dict(BASE, workloadid="uc2", costcenter="CC-DnA", supportgroup="dna-run-team")
SECOND_USE_CASE = [
    ("AIF-AZEU-AIP-SHD-DEV", "RG-AZEU-AIP-SHD-DEV", "microsoft.cognitiveservices/accounts", "Foundry Models",
     {**SHARED, "service": "model-hosting", "sharedresource": "true", "chargebackmodel": "shared-consumption",
      "project": "PROJ-AZEU-AIP-UC2-DEV"}, 1.00),
    ("ca-azeu-aip-uc2-agent-dev", "RG-AZEU-AIP-UC2-DEV", "microsoft.app/containerapps", "Azure Container Apps",
     dict(UC2, service="app-runtime", sharedresource="false", agentid="uc2a"), 1.00),
]


def rows(month: str, days: int, second_use_case: bool = False):
    resources = RESOURCES + (SECOND_USE_CASE if second_use_case else [])
    for day in range(1, days + 1):
        for name, rg, rtype, svc, tags, daily in resources:
            rid = f"/subscriptions/{SUB}/resourceGroups/{rg}/providers/{rtype}/{name}"
            yield {
                "ChargePeriodStart": f"{month}-{day:02d}T00:00:00Z", "ChargePeriodEnd": f"{month}-{day:02d}T23:59:59Z",
                "BillingCurrency": "GBP", "BilledCost": f"{daily:.2f}", "EffectiveCost": f"{daily:.2f}",
                "ChargeCategory": "Usage", "SubAccountId": f"/subscriptions/{SUB}", "SubAccountName": "AIP DEV",
                "ResourceId": rid, "ResourceName": name, "ResourceType": rtype, "ServiceName": svc,
                "x_ResourceGroupName": rg, "Tags": json.dumps(tags),
            }


def write(out: Path, month: str, days: int, run_id: str = "run-0001", gz: bool = True, second_use_case: bool = False) -> Path:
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
    (folder / "manifest.json").write_text(json.dumps({"runId": run_id, "files": [path.name]}), encoding="utf-8")
    return path


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="sample-export")
    p.add_argument("--month", default="2026-11")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--second-use-case", action="store_true", help="add a test-only second use case (uc2)")
    a = p.parse_args()
    print("wrote", write(Path(a.out), a.month, a.days, second_use_case=a.second_use_case))
