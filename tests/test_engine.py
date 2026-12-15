import unittest

import _paths  # noqa: F401
from chargeback.config import Rules
from chargeback.engine import build_report, statement_csv
from chargeback.focus import CostRow

FULL = {
    "platform": "aip",
    "environment": "dev",
    "owner": "xxx@infineum.com",
    "criticality": "low",
    "dataclassification": "confidential",
    "supportgroup": "dna-run-team",
    "lifecyclestatus": "build",
    "sharedresource": "false",
}


def row(cost, **tags):
    t = dict(FULL, **tags)
    return CostRow(
        "2026-11",
        cost,
        "GBP",
        "sub",
        f"/r/{tags.get('service', 'x')}/{cost}",
        "res",
        "type",
        "svc",
        "rg",
        "Usage",
        {k: v for k, v in t.items() if v is not None},
    )


def shared(cost, model, service="app-runtime"):
    return row(
        cost,
        workloadid="platform-shared",
        costcenter="dna",
        service=service,
        sharedresource="true",
        chargebackmodel=model,
    )


class Proportional(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row(
                60,
                workloadid="acc",
                costcenter="dna",
                service="app-runtime",
                agentid="cae",
            ),
            row(20, workloadid="acc", costcenter="dna", service="knowledge-retrieval"),
            row(20, workloadid="hrq", costcenter="CC-HR", service="app-runtime"),
            shared(50, "shared-consumption"),
            shared(10, "platform-baseline", "ai-gateway"),
            CostRow(
                "2026-11",
                5,
                "GBP",
                "sub",
                "/r/untagged",
                "scratch",
                "type",
                "svc",
                "rg",
                "Usage",
                {},
            ),
        ]
        self.rep = build_report(self.rows, Rules(), "2026-11")

    def test_shares_follow_direct_cost(self):
        s = {x["workloadid"]: x for x in self.rep["statement"]}
        self.assertEqual(s["acc"]["direct"], 80.0)
        self.assertEqual(s["acc"]["sharedShare"], 40.0)  # 80 / 100 of the 50 pool
        self.assertEqual(s["hrq"]["sharedShare"], 10.0)
        self.assertEqual(s["acc"]["total"], 120.0)
        self.assertEqual(s["hrq"]["costcenter"], "CC-HR")

    def test_totals_and_reconciliation(self):
        t = self.rep["totals"]
        self.assertEqual(
            (t["total"], t["sharedPool"], t["platformBaseline"], t["unattributed"]),
            (165.0, 50.0, 10.0, 5.0),
        )
        self.assertEqual(
            t["chargedToUseCases"] + t["platformBaseline"] + t["unattributed"],
            t["total"],
        )
        self.assertTrue(self.rep["reconciles"])

    def test_agent_breakdown_keeps_shared_resources_at_use_case_level(self):
        agents = {
            (a["workloadid"], a["agentid"]): a["cost"]
            for a in self.rep["breakdowns"]["byAgent"]
        }
        self.assertEqual(agents[("acc", "cae")], 60.0)
        self.assertEqual(agents[("acc", "(not agent-specific)")], 20.0)

    def test_compliance(self):
        c = self.rep["compliance"]
        self.assertAlmostEqual(c["attributedPercent"], round(100 * 160 / 165, 2))
        self.assertEqual(c["costWithMissingTags"], 5.0)
        self.assertEqual(c["resources"][0]["resource"], "/r/untagged")

    def test_csv(self):
        csv = statement_csv(self.rep)
        self.assertIn(
            "period,workloadid,costcenter,direct_GBP,shared_share_GBP,total_GBP", csv
        )
        self.assertIn("2026-11,TOTAL,,,,165.0", csv)


class Rules_(unittest.TestCase):
    def test_missing_chargebackmodel_is_baseline_with_warning(self):
        rep = build_report(
            [row(10, workloadid="acc", costcenter="dna", service="a"), shared(4, None)],
            Rules(),
            "2026-11",
        )
        self.assertEqual(rep["totals"]["platformBaseline"], 4.0)
        self.assertTrue(any("no valid chargebackmodel" in w for w in rep["warnings"]))

    def test_fixed_percentages_flag_unknown_use_case(self):
        rules = Rules(method="fixed", fixed_percentages={"acc": 100.0})
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                row(10, workloadid="hrq", costcenter="CC-HR", service="a"),
                shared(20, "shared-consumption"),
            ],
            rules,
            "2026-11",
        )
        s = {x["workloadid"]: x["sharedShare"] for x in rep["statement"]}
        self.assertEqual(s, {"acc": 20.0, "hrq": 0.0})
        self.assertTrue(
            any("'hrq' has no fixed percentage" in w for w in rep["warnings"])
        )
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
        return row(
            cost,
            workloadid="platform-shared",
            costcenter="CC-AIP",
            service="model-hosting",
            sharedresource="true",
            chargebackmodel="shared-consumption",
            **extra,
        )

    def test_project_usage_is_direct_and_the_rest_is_shared(self):
        rows = [
            row(
                10,
                workloadid="acc",
                costcenter="dna",
                service="app-runtime",
                agentid="cae",
            ),
            row(10, workloadid="hrq", costcenter="CC-HR", service="app-runtime"),
            self.foundry(30, "proj-acc"),
            self.foundry(10, "proj-hrq"),
            self.foundry(6),
            row(
                4,
                workloadid="platform-shared",
                costcenter="CC-AIP",
                service="knowledge-retrieval",
                sharedresource="true",
                chargebackmodel="shared-consumption",
            ),
        ]
        rep = build_report(rows, self.rules, "2026-11")
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual(
            (s["acc"]["direct"], s["acc"]["fromFoundryProject"]), (40.0, 30.0)
        )
        self.assertEqual(
            (s["hrq"]["direct"], s["hrq"]["fromFoundryProject"]), (20.0, 10.0)
        )
        self.assertEqual(
            rep["totals"]["sharedPool"], 10.0
        )  # untagged Foundry usage + AI Search
        self.assertEqual(
            s["acc"]["sharedShare"], round(10 * 40 / 60, 2)
        )  # split in proportion to direct cost
        self.assertTrue(rep["reconciles"])
        cc = {x["costcenter"]: x["cost"] for x in rep["breakdowns"]["byCostCenter"]}
        self.assertEqual(
            (cc["dna"], cc["CC-HR"]), (40.0, 20.0)
        )  # project cost follows the use case's cost centre
        self.assertEqual(cc.get("CC-AIP"), 10.0)  # only the genuinely shared part stays
        env = {
            (x["workloadid"], x["environment"]): x["cost"]
            for x in rep["breakdowns"]["byEnvironment"]
        }
        self.assertEqual(env[("acc", "dev")], 40.0)
        self.assertEqual(env[("platform-shared", "dev")], 10.0)

    def test_unknown_project_is_flagged_and_stays_shared(self):
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                self.foundry(5, "proj-new"),
            ],
            self.rules,
            "2026-11",
        )
        self.assertEqual(rep["totals"]["sharedPool"], 5.0)
        self.assertTrue(
            any("'proj-new'" in w and "isn't mapped" in w for w in rep["warnings"])
        )


class FoundryAgentsAndAttribution(unittest.TestCase):
    """Foundry tags agent requests with agent.name (from November 2026); the report measures what the project tag covers."""

    def foundry(self, cost, **extra):
        r = row(
            cost,
            workloadid="platform-shared",
            costcenter="CC-AIP",
            service="model-hosting",
            sharedresource="true",
            chargebackmodel="shared-consumption",
            **extra,
        )
        return r.__class__(
            **{**r.__dict__, "resource_type": "Microsoft.CognitiveServices/accounts"}
        )

    def test_agent_name_splits_project_usage_per_agent(self):
        rules = Rules(
            foundry_projects={"proj-acc": "acc"}, foundry_agents={"cae-agent": "cae"}
        )
        rows = [
            self.foundry(
                6, project="proj-acc", **{"agent.name": "cae-agent"}
            ),  # mapped to agentid cae
            self.foundry(
                4, project="proj-acc", **{"agent.name": "trc"}
            ),  # unmapped: shown as is
            self.foundry(2, project="proj-acc"),
        ]  # no agent tag
        agents = {
            (a["workloadid"], a["agentid"]): a["cost"]
            for a in build_report(rows, rules, "2026-11")["breakdowns"]["byAgent"]
        }
        self.assertEqual(
            agents,
            {
                ("acc", "cae"): 6.0,
                ("acc", "trc"): 4.0,
                ("acc", "(not agent-specific)"): 2.0,
            },
        )

    def test_attribution_measure(self):
        rules = Rules(foundry_projects={"proj-acc": "acc"})
        rows = [
            row(10, workloadid="acc", costcenter="dna", service="app-runtime"),
            self.foundry(30, project="proj-acc"),  # attributed
            self.foundry(6),  # no project tag (for example a partner model)
            self.foundry(4, project="proj-new"),  # unmapped project
            shared(5, "shared-consumption", "knowledge-retrieval"),
        ]  # not Foundry: not counted
        f = build_report(rows, rules, "2026-11")["foundry"]
        self.assertEqual(
            (
                f["sharedFoundryModelCost"],
                f["attributedByProjectTag"],
                f["notAttributed"],
            ),
            (40.0, 30.0, 10.0),
        )
        self.assertEqual(f["attributedPercent"], 75.0)

    def test_no_shared_foundry_gives_zero_measure(self):
        f = build_report(
            [row(10, workloadid="acc", costcenter="dna", service="a")],
            Rules(),
            "2026-11",
        )["foundry"]
        self.assertEqual(
            (f["sharedFoundryModelCost"], f["attributedPercent"]), (0.0, 0.0)
        )


class SharedChargebackPerResource(unittest.TestCase):
    """Each shared resource is charged to use cases with the same weights as the whole shared pool."""

    def shared_resource(self, name, cost, service):
        tags = dict(
            FULL,
            workloadid="platform-shared",
            costcenter="CC-AIP",
            service=service,
            sharedresource="true",
            chargebackmodel="shared-consumption",
        )
        return CostRow(
            "2026-11",
            cost,
            "GBP",
            "sub",
            f"/r/{name}",
            name,
            "type",
            "svc",
            "RG-AZEU-AIP-SHD-DEV",
            "Usage",
            tags,
        )

    def rows(self):
        return [
            row(60, workloadid="acc", costcenter="dna", service="app-runtime"),
            row(40, workloadid="uc2", costcenter="dna", service="app-runtime"),
            self.shared_resource("srch-shared", 10, "knowledge-retrieval"),
            self.shared_resource("stshared", 5, "document-store"),
        ]

    def test_proportional_split_per_resource(self):
        sc = build_report(self.rows(), Rules(), "2026-11")["sharedChargeback"]
        self.assertEqual(sc["useCases"], ["acc", "uc2"])
        by_name = {
            r["resource"]: {a["workloadid"]: a["amount"] for a in r["allocations"]}
            for r in sc["resources"]
        }
        self.assertEqual(by_name["srch-shared"], {"acc": 6.0, "uc2": 4.0})
        self.assertEqual(by_name["stshared"], {"acc": 3.0, "uc2": 2.0})
        for r in sc["resources"]:
            self.assertAlmostEqual(
                sum(a["amount"] for a in r["allocations"]) + r["unallocated"],
                r["cost"],
                places=2,
            )

    def test_fixed_split_per_resource(self):
        rules = Rules(method="fixed", fixed_percentages={"acc": 70.0, "uc2": 30.0})
        sc = build_report(self.rows(), rules, "2026-11")["sharedChargeback"]
        srch = next(r for r in sc["resources"] if r["resource"] == "srch-shared")
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in srch["allocations"]},
            {"acc": 7.0, "uc2": 3.0},
        )
        self.assertEqual(srch["unallocated"], 0.0)

    def test_per_resource_totals_match_each_use_cases_share(self):
        rep = build_report(self.rows(), Rules(), "2026-11")
        totals = {}
        for r in rep["sharedChargeback"]["resources"]:
            for a in r["allocations"]:
                totals[a["workloadid"]] = totals.get(a["workloadid"], 0) + a["amount"]
        for s in rep["statement"]:
            self.assertAlmostEqual(totals[s["workloadid"]], s["sharedShare"], places=2)


class MeasuredUsage(unittest.TestCase):
    """Shared resources split by measured usage per use case, with the agreed rule as fallback."""

    def setUp(self):
        self.rules = Rules(
            usage_mapping=[
                ("trc-", "acc", "trc"),
                ("cae-", "acc", "cae"),
                ("uc2-", "uc2", ""),
            ]
        )

    def shared(self, name, cost, service):
        tags = dict(
            FULL,
            workloadid="platform-shared",
            costcenter="CC-AIP",
            service=service,
            sharedresource="true",
            chargebackmodel="shared-consumption",
        )
        return CostRow(
            "2026-11",
            cost,
            "GBP",
            "sub",
            f"/r/{name}",
            name,
            "type",
            "svc",
            "RG-AZEU-AIP-SHD-DEV",
            "Usage",
            tags,
        )

    def rows(self):
        return [
            row(90, workloadid="acc", costcenter="dna", service="app-runtime"),
            row(10, workloadid="uc2", costcenter="dna", service="app-runtime"),
            self.shared("cosmos-azeu-aip-shd-aif-dev", 100, "data-platform"),
            self.shared("srch-azeu-aip-shd-aif-dev", 50, "knowledge-retrieval"),
        ]

    def test_cosmos_split_by_request_units_with_agents(self):
        usage = {
            "COSMOS-AZEU-AIP-SHD-AIF-DEV": {
                "signal": "Cosmos DB request units per container",
                "units": {
                    "trc-telemetry": 300,
                    "cae-telemetry": 200,
                    "uc2-telemetry": 500,
                },
            }
        }
        rep = build_report(self.rows(), self.rules, "2026-11", usage)
        cosmos = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("cosmos")
        )
        self.assertEqual(cosmos["method"], "measured")
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in cosmos["allocations"]},
            {"acc": 50.0, "uc2": 50.0},
        )
        self.assertEqual(
            {a["agentid"]: a["amount"] for a in cosmos["agentAllocations"]},
            {"trc": 30.0, "cae": 20.0},
        )
        search = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("srch")
        )
        self.assertEqual(search["method"], "rule")  # no usage: proportional 90/10
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in search["allocations"]},
            {"acc": 45.0, "uc2": 5.0},
        )
        s = {x["workloadid"]: x["sharedShare"] for x in rep["statement"]}
        self.assertEqual(s, {"acc": 95.0, "uc2": 55.0})  # sums of per-resource charges
        self.assertEqual(
            (
                rep["sharedChargeback"]["measuredCost"],
                rep["sharedChargeback"]["measuredPercent"],
            ),
            (100.0, 66.67),
        )
        self.assertTrue(rep["reconciles"])

    def test_unmatched_usage_falls_back_to_the_rule(self):
        usage = {
            "cosmos-azeu-aip-shd-aif-dev": {
                "signal": "s",
                "units": {"trc-telemetry": 50, "misc": 50},
            }
        }
        rep = build_report(self.rows(), self.rules, "2026-11", usage)
        cosmos = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("cosmos")
        )
        # 50 measured to ACC; the unmatched 50 split 90/10 by the rule
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in cosmos["allocations"]},
            {"acc": 95.0, "uc2": 5.0},
        )
        self.assertEqual(rep["sharedChargeback"]["measuredCost"], 50.0)
        self.assertTrue(any("matches no use case" in w for w in rep["warnings"]))

    def test_usage_for_a_use_case_without_direct_cost_still_charges_it(self):
        usage = {
            "cosmos-azeu-aip-shd-aif-dev": {
                "signal": "s",
                "units": {"uc3-telemetry": 1},
            }
        }
        rules = Rules(usage_mapping=[("uc3-", "uc3", "")])
        rep = build_report(self.rows(), rules, "2026-11", usage)
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual((s["uc3"]["direct"], s["uc3"]["sharedShare"]), (0.0, 100.0))
        self.assertTrue(rep["reconciles"])


class PocRules(unittest.TestCase):
    """The shipped rules.json maps the POC's two use cases: ACC (with agents TRC and CAE) and the test use case."""

    def setUp(self):
        from chargeback.config import Settings

        self.rules = Rules.load(Settings.rules_path)

    def test_test_use_case_project_and_prefix_are_mapped(self):
        def foundry(cost, project):
            return row(
                cost,
                workloadid="platform-shared",
                costcenter="CC-AIP",
                service="model-hosting",
                sharedresource="true",
                chargebackmodel="shared-consumption",
                project=project,
            )

        cosmos = CostRow(
            "2026-11",
            100,
            "GBP",
            "sub",
            "/r/cosmos",
            "cosmos-azeu-aip-shd-aif-dev",
            "type",
            "svc",
            "rg",
            "Usage",
            dict(
                FULL,
                workloadid="platform-shared",
                costcenter="CC-AIP",
                service="data-platform",
                sharedresource="true",
                chargebackmodel="shared-consumption",
            ),
        )
        rows = [
            row(
                50,
                workloadid="acc",
                costcenter="CC-ACC",
                service="app-runtime",
                agentid="trc",
            ),
            foundry(30, "PROJ-AZEU-AIP-ACC-DEV"),
            foundry(20, "PROJ-AZEU-AIP-TST-DEV"),
            cosmos,
        ]
        usage = {
            "cosmos-azeu-aip-shd-aif-dev": {
                "signal": "request units",
                "units": {
                    "trc-telemetry": 50,
                    "cae-telemetry": 30,
                    "tst-telemetry": 20,
                },
            }
        }
        rep = build_report(rows, self.rules, "2026-11", usage)
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual(
            (s["acc"]["fromFoundryProject"], s["tst"]["fromFoundryProject"]),
            (30.0, 20.0),
        )  # uppercase names match
        c = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("cosmos")
        )
        self.assertEqual(c["method"], "measured")
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in c["allocations"]},
            {"acc": 80.0, "tst": 20.0},
        )
        self.assertEqual(
            {a["agentid"]: a["amount"] for a in c["agentAllocations"]},
            {"trc": 50.0, "cae": 30.0},
        )
        self.assertTrue(rep["reconciles"])

    def test_real_container_names_in_the_shared_account(self):
        """Names as they exist in DEV: database aip-acc (acc-cae, acc-trc) and Foundry's enterprise_memory, whose
        containers are named after Foundry project IDs. Unmapped project containers fall back to the rule, with a warning."""
        acc = row(
            60,
            workloadid="acc",
            costcenter="CC-ACC",
            service="app-runtime",
            agentid="cae",
        )
        tst = row(40, workloadid="tst", costcenter="CC-AIP", service="app-runtime")
        cosmos = CostRow(
            "2026-11",
            100,
            "GBP",
            "sub",
            "/r/cosmos",
            "cosmos-azeu-aip-shd-aif-dev",
            "type",
            "svc",
            "rg",
            "Usage",
            dict(
                FULL,
                workloadid="platform-shared",
                costcenter="CC-AIP",
                service="data-platform",
                sharedresource="true",
                chargebackmodel="shared-consumption",
            ),
        )
        units = {
            "acc-cae": 40,
            "acc-trc": 20,
            "3d379cdc-649a-4530-8b8e-97aa00000000-thread-message-store": 30,
            "d57c7bca-601b-44e5-bf23-be1100000000-run-state-v1": 10,
        }
        rep = build_report(
            [acc, tst, cosmos],
            self.rules,
            "2026-11",
            {
                "cosmos-azeu-aip-shd-aif-dev": {
                    "signal": "request units",
                    "units": units,
                }
            },
        )
        c = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("cosmos")
        )
        agents = {a["agentid"]: a["amount"] for a in c["agentAllocations"]}
        self.assertEqual(
            (agents["cae"], agents["trc"]), (40.0, 20.0)
        )  # measured, per agent
        alloc = {a["workloadid"]: a["amount"] for a in c["allocations"]}
        self.assertAlmostEqual(alloc["acc"] + alloc["tst"], 100.0)  # everything charged
        self.assertAlmostEqual(
            alloc["acc"], 60 + 40 * 0.6
        )  # 40% unmapped, split 60/40 by rule
        self.assertTrue(
            any(
                "40.0% of measured usage matches no use case" in w
                for w in rep["warnings"]
            )
        )
        note = next(w for w in rep["warnings"] if "matches no use case" in w)
        self.assertIn(
            "Unmatched: 3d379cdc-649a-4530-8b8e-97aa00000000-thread-message-store (30.0%), "
            "d57c7bca-601b-44e5-bf23-be1100000000-run-state-v1 (10.0%).",
            note,
        )  # largest first, in full
        self.assertTrue(rep["reconciles"])

    def test_unmatched_names_are_capped_and_listed_when_nothing_matches(self):
        from chargeback.engine import _unmatched_names

        many = {f"container-{i}": 10 - i for i in range(8)}  # 8 names, total 52
        text = _unmatched_names(many, 52)
        self.assertTrue(
            text.startswith(" Unmatched: container-0 (19.2%), container-1 (17.3%)")
        )
        self.assertTrue(text.endswith(", and 3 more."))
        self.assertEqual(text.count("("), 5)  # five shown
        acc = row(60, workloadid="acc", costcenter="CC-ACC", service="app-runtime")
        cosmos = CostRow(
            "2026-11",
            100,
            "GBP",
            "sub",
            "/r/cosmos",
            "cosmos-azeu-aip-shd-aif-dev",
            "type",
            "svc",
            "rg",
            "Usage",
            dict(
                FULL,
                workloadid="platform-shared",
                costcenter="CC-AIP",
                service="data-platform",
                sharedresource="true",
                chargebackmodel="shared-consumption",
            ),
        )
        rep = build_report(
            [acc, cosmos],
            self.rules,
            "2026-11",
            {
                "cosmos-azeu-aip-shd-aif-dev": {
                    "signal": "request units",
                    "units": {"enterprise-x": 3, "y": 1},
                }
            },
        )
        note = next(w for w in rep["warnings"] if "none matches a use case" in w)
        self.assertIn("Unmatched: enterprise-x (75.0%), y (25.0%).", note)

    def test_mapping_a_foundry_project_id_removes_the_fallback(self):
        import copy

        rules = copy.deepcopy(self.rules)
        rules.usage_mapping = [
            ("3d379cdc-649a-4530-8b8e-97aa00000000", "acc", ""),
            ("d57c7bca-601b-44e5-bf23-be1100000000", "tst", ""),
        ] + list(rules.usage_mapping)
        self.assertEqual(
            rules.map_usage_key(
                "3d379cdc-649a-4530-8b8e-97aa00000000-agent-entity-store"
            ),
            ("acc", ""),
        )
        self.assertEqual(
            rules.map_usage_key("D57C7BCA-601B-44E5-BF23-BE1100000000-run-state-v1"),
            ("tst", ""),
        )
        self.assertEqual(rules.map_usage_key("acc-trc"), ("acc", "trc"))
        self.assertEqual(
            rules.map_usage_key("ca-azeu-aip-acc-cae-agent-dev"), ("acc", "cae")
        )


if __name__ == "__main__":
    unittest.main()
