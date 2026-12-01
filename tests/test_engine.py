import unittest

import _paths  # noqa: F401
from chargeback.config import Rules
from chargeback.engine import build_report, statement_csv
from chargeback.focus import CostRow

FULL = {"platform": "aip", "environment": "dev", "owner": "xxx@infineum.com", "criticality": "low",
        "dataclassification": "confidential", "supportgroup": "dna-run-team", "lifecyclestatus": "build",
        "sharedresource": "false"}


def row(cost, **tags):
    t = dict(FULL, **tags)
    return CostRow("2026-11", cost, "GBP", "sub", f"/r/{tags.get('service', 'x')}/{cost}", "res", "type", "svc", "rg", "Usage",
                   {k: v for k, v in t.items() if v is not None})


def shared(cost, model, service="app-runtime"):
    return row(cost, workloadid="platform-shared", costcenter="CC-DnA", service=service, sharedresource="true",
               chargebackmodel=model)


class Proportional(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row(60, workloadid="acc", costcenter="CC-DnA", service="app-runtime", agentid="cae"),
            row(20, workloadid="acc", costcenter="CC-DnA", service="knowledge-retrieval"),
            row(20, workloadid="hrq", costcenter="CC-HR", service="app-runtime"),
            shared(50, "shared-consumption"),
            shared(10, "platform-baseline", "ai-gateway"),
            CostRow("2026-11", 5, "GBP", "sub", "/r/untagged", "scratch", "type", "svc", "rg", "Usage", {}),
        ]
        self.rep = build_report(self.rows, Rules(), "2026-11")

    def test_shares_follow_direct_cost(self):
        s = {x["workloadid"]: x for x in self.rep["statement"]}
        self.assertEqual(s["acc"]["direct"], 80.0)
        self.assertEqual(s["acc"]["sharedShare"], 40.0)   # 80 / 100 of the 50 pool
        self.assertEqual(s["hrq"]["sharedShare"], 10.0)
        self.assertEqual(s["acc"]["total"], 120.0)
        self.assertEqual(s["hrq"]["costcenter"], "CC-HR")

    def test_totals_and_reconciliation(self):
        t = self.rep["totals"]
        self.assertEqual((t["total"], t["sharedPool"], t["platformBaseline"], t["unattributed"]), (165.0, 50.0, 10.0, 5.0))
        self.assertEqual(t["chargedToUseCases"] + t["platformBaseline"] + t["unattributed"], t["total"])
        self.assertTrue(self.rep["reconciles"])

    def test_agent_breakdown_keeps_shared_resources_at_use_case_level(self):
        agents = {(a["workloadid"], a["agentid"]): a["cost"] for a in self.rep["breakdowns"]["byAgent"]}
        self.assertEqual(agents[("acc", "cae")], 60.0)
        self.assertEqual(agents[("acc", "(shared by agents)")], 20.0)

    def test_compliance(self):
        c = self.rep["compliance"]
        self.assertAlmostEqual(c["attributedPercent"], round(100 * 160 / 165, 2))
        self.assertEqual(c["costWithMissingTags"], 5.0)
        self.assertEqual(c["resources"][0]["resource"], "/r/untagged")

    def test_csv(self):
        csv = statement_csv(self.rep)
        self.assertIn("period,workloadid,costcenter,direct_GBP,shared_share_GBP,total_GBP", csv)
        self.assertIn("2026-11,TOTAL,,,,165.0", csv)


class Rules_(unittest.TestCase):
    def test_missing_chargebackmodel_is_baseline_with_warning(self):
        rep = build_report([row(10, workloadid="acc", costcenter="CC-DnA", service="a"),
                            shared(4, None)], Rules(), "2026-11")
        self.assertEqual(rep["totals"]["platformBaseline"], 4.0)
        self.assertTrue(any("no valid chargebackmodel" in w for w in rep["warnings"]))

    def test_fixed_percentages_flag_unknown_use_case(self):
        rules = Rules(method="fixed", fixed_percentages={"acc": 100.0})
        rep = build_report([row(10, workloadid="acc", costcenter="CC-DnA", service="a"),
                            row(10, workloadid="hrq", costcenter="CC-HR", service="a"),
                            shared(20, "shared-consumption")], rules, "2026-11")
        s = {x["workloadid"]: x["sharedShare"] for x in rep["statement"]}
        self.assertEqual(s, {"acc": 20.0, "hrq": 0.0})
        self.assertTrue(any("'hrq' has no fixed percentage" in w for w in rep["warnings"]))
        self.assertTrue(rep["reconciles"])

    def test_pool_without_use_cases_stays_unallocated(self):
        rep = build_report([shared(7, "shared-consumption")], Rules(), "2026-11")
        self.assertEqual(rep["totals"]["unallocatedShared"], 7.0)
        self.assertTrue(rep["reconciles"])

    def test_rules_validation(self):
        with self.assertRaises(ValueError):
            Rules(method="fixed", fixed_percentages={"acc": 90.0}).validate()
        with self.assertRaises(ValueError):
            Rules(method="usage").validate()


class FoundryProjects(unittest.TestCase):
    """Shared Foundry resource, one project per use case: project-tagged usage is charged directly."""

    def setUp(self):
        self.rules = Rules(foundry_projects={"proj-acc": "acc", "proj-hrq": "hrq"})

    def foundry(self, cost, project=None):
        extra = {"project": project} if project else {}
        return row(cost, workloadid="platform-shared", costcenter="CC-AIP", service="model-hosting",
                   sharedresource="true", chargebackmodel="shared-consumption", **extra)

    def test_project_usage_is_direct_and_the_rest_is_shared(self):
        rows = [row(10, workloadid="acc", costcenter="CC-DnA", service="app-runtime", agentid="cae"),
                row(10, workloadid="hrq", costcenter="CC-HR", service="app-runtime"),
                self.foundry(30, "proj-acc"), self.foundry(10, "proj-hrq"), self.foundry(6),
                row(4, workloadid="platform-shared", costcenter="CC-AIP", service="knowledge-retrieval",
                    sharedresource="true", chargebackmodel="shared-consumption")]
        rep = build_report(rows, self.rules, "2026-11")
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual((s["acc"]["direct"], s["acc"]["fromFoundryProject"]), (40.0, 30.0))
        self.assertEqual((s["hrq"]["direct"], s["hrq"]["fromFoundryProject"]), (20.0, 10.0))
        self.assertEqual(rep["totals"]["sharedPool"], 10.0)            # untagged Foundry usage + AI Search
        self.assertEqual(s["acc"]["sharedShare"], round(10 * 40 / 60, 2))  # split in proportion to direct cost
        self.assertTrue(rep["reconciles"])
        cc = {x["costcenter"]: x["cost"] for x in rep["breakdowns"]["byCostCenter"]}
        self.assertEqual((cc["CC-DnA"], cc["CC-HR"]), (40.0, 20.0))    # project cost follows the use case's cost centre
        self.assertEqual(cc.get("CC-AIP"), 10.0)                        # only the genuinely shared part stays
        env = {(x["workloadid"], x["environment"]): x["cost"] for x in rep["breakdowns"]["byEnvironment"]}
        self.assertEqual(env[("acc", "dev")], 40.0)
        self.assertEqual(env[("platform-shared", "dev")], 10.0)

    def test_unknown_project_is_flagged_and_stays_shared(self):
        rep = build_report([row(10, workloadid="acc", costcenter="CC-DnA", service="a"), self.foundry(5, "proj-new")],
                           self.rules, "2026-11")
        self.assertEqual(rep["totals"]["sharedPool"], 5.0)
        self.assertTrue(any("'proj-new'" in w and "isn't mapped" in w for w in rep["warnings"]))


class FoundryAgentsAndAttribution(unittest.TestCase):
    """Foundry tags agent requests with agent.name (from November 2026); the report measures what the project tag covers."""

    def foundry(self, cost, **extra):
        r = row(cost, workloadid="platform-shared", costcenter="CC-AIP", service="model-hosting",
                sharedresource="true", chargebackmodel="shared-consumption", **extra)
        return r.__class__(**{**r.__dict__, "resource_type": "Microsoft.CognitiveServices/accounts"})

    def test_agent_name_splits_project_usage_per_agent(self):
        rules = Rules(foundry_projects={"proj-acc": "acc"}, foundry_agents={"cae-agent": "cae"})
        rows = [self.foundry(6, project="proj-acc", **{"agent.name": "cae-agent"}),   # mapped to agentid cae
                self.foundry(4, project="proj-acc", **{"agent.name": "trc"}),         # unmapped: shown as is
                self.foundry(2, project="proj-acc")]                                   # no agent tag
        agents = {(a["workloadid"], a["agentid"]): a["cost"] for a in build_report(rows, rules, "2026-11")["breakdowns"]["byAgent"]}
        self.assertEqual(agents, {("acc", "cae"): 6.0, ("acc", "trc"): 4.0, ("acc", "(shared by agents)"): 2.0})

    def test_attribution_measure(self):
        rules = Rules(foundry_projects={"proj-acc": "acc"})
        rows = [row(10, workloadid="acc", costcenter="CC-DnA", service="app-runtime"),
                self.foundry(30, project="proj-acc"),          # attributed
                self.foundry(6),                                 # no project tag (for example Claude)
                self.foundry(4, project="proj-new"),            # unmapped project
                shared(5, "shared-consumption", "knowledge-retrieval")]   # not Foundry: not counted
        f = build_report(rows, rules, "2026-11")["foundry"]
        self.assertEqual((f["sharedFoundryModelCost"], f["attributedByProjectTag"], f["notAttributed"]), (40.0, 30.0, 10.0))
        self.assertEqual(f["attributedPercent"], 75.0)

    def test_no_shared_foundry_gives_zero_measure(self):
        f = build_report([row(10, workloadid="acc", costcenter="CC-DnA", service="a")], Rules(), "2026-11")["foundry"]
        self.assertEqual((f["sharedFoundryModelCost"], f["attributedPercent"]), (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
