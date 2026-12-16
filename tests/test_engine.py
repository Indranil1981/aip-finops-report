import unittest
import uuid

import _paths  # noqa: F401
from chargeback.config import PROJECTS_KEY, Rules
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


# Foundry project internal IDs, generated (stable): no identifier from a real environment is kept in the tests
PROJECT_A, PROJECT_B = (
    str(uuid.uuid5(uuid.NAMESPACE_URL, f"aip-finops-report-tests/project/{n}"))
    for n in "ab"
)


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

    def test_unmeasured_shared_cost_is_kept_by_the_platform(self):
        """No usage is recorded for the shared resource, so no use case pays for it: the platform keeps it."""
        s = {x["workloadid"]: x for x in self.rep["statement"]}
        self.assertEqual(
            (s["acc"]["direct"], s["acc"]["sharedShare"], s["acc"]["total"]),
            (80.0, 0.0, 80.0),
        )
        self.assertEqual(s["hrq"]["sharedShare"], 0.0)
        self.assertEqual(s["hrq"]["costcenter"], "CC-HR")
        self.assertEqual(self.rep["totals"]["keptByPlatform"], 50.0)

    def test_totals_and_reconciliation(self):
        t = self.rep["totals"]
        self.assertEqual(
            (
                t["total"],
                t["sharedPool"],
                t["platformBaseline"],
                t["unattributed"],
                t["keptByPlatform"],
                t["awaitingMapping"],
            ),
            (165.0, 50.0, 10.0, 5.0, 50.0, 0.0),
        )
        self.assertEqual(
            t["chargedToUseCases"]
            + t["platformBaseline"]
            + t["unattributed"]
            + t["keptByPlatform"]
            + t["awaitingMapping"],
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
        self.assertTrue(
            any("no valid chargebackmodel" in w for w in rep["tagFindings"])
        )  # a tag finding

    def test_the_old_rule_settings_are_ignored(self):
        """sharedCostMethod and fixedPercentages are gone: shared cost is charged by measured usage only. A rules.json
        that still has them loads, and they change nothing."""
        import json
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "rules.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(
                    {"sharedCostMethod": "fixed", "fixedPercentages": {"acc": 100}}, fh
                )
            rules = Rules.load(path)
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                shared(20, "shared-consumption"),
            ],
            rules,
            "2026-11",
        )
        self.assertEqual(
            {x["workloadid"]: x["sharedShare"] for x in rep["statement"]}, {"acc": 0.0}
        )
        self.assertEqual(rep["totals"]["keptByPlatform"], 20.0)

    def test_a_pool_without_use_cases_is_kept_by_the_platform(self):
        rep = build_report([shared(7, "shared-consumption")], Rules(), "2026-11")
        self.assertEqual(rep["totals"]["keptByPlatform"], 7.0)
        self.assertTrue(rep["reconciles"])

    def test_rules_validation(self):
        with self.assertRaises(ValueError):
            Rules(cost_column="ListCost").validate()


def projects(tags: dict, usage: dict | None = None) -> dict:
    """Measured usage carrying the Foundry projects' own tags, as the collector returns them."""
    return {
        **(usage or {}),
        PROJECTS_KEY: {"signal": "Foundry projects and their tags", "projects": tags},
    }


class FoundryProjects(unittest.TestCase):
    """Shared Foundry resource, one project per use case, each project tagged with its use case: project-tagged usage
    is charged directly, to the workloadid on the project itself."""

    def setUp(self):
        self.rules = Rules()
        self.tags = {
            "proj-acc": {"workloadid": "acc"},
            "proj-hrq": {"workloadid": "hrq"},
        }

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
        rep = build_report(rows, self.rules, "2026-11", projects(self.tags))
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
            s["acc"]["sharedShare"], 0.0
        )  # no usage recorded: no use case pays for it
        self.assertEqual(
            rep["totals"]["keptByPlatform"], 10.0
        )  # the platform keeps it, with the reason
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

    def test_a_project_without_a_workloadid_tag_awaits_mapping_and_is_called_out(self):
        tags = {
            **self.tags,
            "proj-new": {"owner": "x@infineum.com"},
        }  # tagged, but not with workloadid
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                self.foundry(5, "proj-new"),
            ],
            self.rules,
            "2026-11",
            projects(tags),
        )
        self.assertEqual(
            (rep["totals"]["sharedPool"], rep["totals"]["awaitingMapping"]), (5.0, 5.0)
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            waiting["items"], [{"item": "project proj-new", "percent": 100.0}]
        )
        self.assertIn("workloadid", waiting["fix"])
        self.assertNotIn("rules.json", waiting["fix"])  # nothing to maintain by hand
        [called_out] = [
            f
            for f in rep["tagFindingTable"]
            if f["finding"] == "Foundry project without a use case's workloadid"
        ]
        self.assertEqual([r["resource"] for r in called_out["resources"]], ["proj-new"])
        self.assertTrue(rep["reconciles"])

    def test_tags_that_could_not_be_read_await_mapping_without_blaming_the_project(
        self,
    ):
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                self.foundry(5, "proj-acc"),
            ],
            self.rules,
            "2026-11",
        )  # no projects' tags this month
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertIn("couldn't be read", waiting["reason"])
        self.assertFalse(
            [
                f
                for f in rep["tagFindingTable"]
                if f["finding"].startswith("Foundry project without")
            ]
        )

    def test_a_new_project_needs_nothing_but_its_own_tags(self):
        """A project created later, tagged like every resource: charged to its use case with no change anywhere."""
        tags = {
            **self.tags,
            "proj-azeu-aip-new-qa": {"workloadid": "new", "agentid": "bot"},
        }
        rows = [
            row(10, workloadid="new", costcenter="CC-NEW", service="app-runtime"),
            self.foundry(8, "PROJ-AZEU-AIP-NEW-QA"),
        ]
        rep = build_report(rows, self.rules, "2026-11", projects(tags))
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual(
            (s["new"]["direct"], s["new"]["fromFoundryProject"]), (18.0, 8.0)
        )
        agents = {
            (a["workloadid"], a["agentid"]): a["cost"]
            for a in rep["breakdowns"]["byAgent"]
        }
        self.assertEqual(agents[("new", "bot")], 8.0)  # the project's own agentid

    def test_a_project_is_never_platform_shared(self):
        """A project belongs to one use case: one tagged platform-shared is called out, and its cost awaits mapping
        instead of being kept by the platform."""
        tags = {**self.tags, "proj-shd": {"workloadid": "platform-shared"}}
        rep = build_report(
            [
                row(10, workloadid="acc", costcenter="dna", service="a"),
                self.foundry(6, "proj-shd"),
            ],
            self.rules,
            "2026-11",
            projects(tags),
        )
        self.assertEqual(
            (rep["totals"]["awaitingMapping"], rep["totals"]["keptByPlatform"]),
            (6.0, 0.0),
        )
        [called_out] = [
            f
            for f in rep["tagFindingTable"]
            if f["finding"].startswith("Foundry project without")
        ]
        self.assertEqual(
            [(r["resource"], r["found"]) for r in called_out["resources"]],
            [("proj-shd", "platform-shared")],
        )

    def test_the_charge_decides_whatever_the_foundry_resources_own_tags(self):
        """Foundry tags each model charge with its project: that decides, even if the Foundry resource itself has no
        workloadid (Microsoft: the project tag is on the charge)."""
        untagged_foundry = row(
            9, costcenter="", service="model-hosting", project="proj-acc"
        )
        untagged_foundry.tags.pop("workloadid", None)
        rep = build_report(
            [untagged_foundry], self.rules, "2026-11", projects(self.tags)
        )
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual(s["acc"]["fromFoundryProject"], 9.0)
        self.assertEqual(rep["totals"]["unattributed"], 0.0)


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
        rules = Rules(foundry_agents={"cae-agent": "cae"})
        rows = [
            self.foundry(
                6, project="proj-acc", **{"agent.name": "cae-agent"}
            ),  # mapped to agentid cae
            self.foundry(
                4, project="proj-acc", **{"agent.name": "trc"}
            ),  # unmapped: shown as is
            self.foundry(2, project="proj-acc"),
        ]  # no agent tag
        rep = build_report(
            rows, rules, "2026-11", projects({"proj-acc": {"workloadid": "acc"}})
        )
        agents = {
            (a["workloadid"], a["agentid"]): a["cost"]
            for a in rep["breakdowns"]["byAgent"]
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
        rules = Rules()
        rows = [
            row(10, workloadid="acc", costcenter="dna", service="app-runtime"),
            self.foundry(30, project="proj-acc"),  # attributed
            self.foundry(6),  # no project tag (for example a partner model)
            self.foundry(4, project="proj-new"),  # unmapped project
            shared(5, "shared-consumption", "knowledge-retrieval"),
        ]  # not Foundry: not counted
        f = build_report(
            rows, rules, "2026-11", projects({"proj-acc": {"workloadid": "acc"}})
        )["foundry"]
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
    """Each shared resource has its own row: what's charged by usage, and what the platform keeps with the reason."""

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

    def test_unmeasured_resources_are_kept_with_their_reason(self):
        from chargeback.engine import DEFAULT_KEPT_REASON

        sc = build_report(self.rows(), Rules(), "2026-11")["sharedChargeback"]
        self.assertEqual(sc["useCases"], [])
        for r in sc["resources"]:
            self.assertEqual(
                (r["method"], r["keptByPlatform"], r["cost"]),
                ("kept by the platform", r["cost"], r["cost"]),
            )
            self.assertEqual(r["keptReason"], DEFAULT_KEPT_REASON)
            self.assertAlmostEqual(
                sum(a["amount"] for a in r["allocations"]) + r["keptByPlatform"],
                r["cost"],
                places=2,
            )

    def test_a_search_service_without_usage_says_why(self):
        tags = dict(
            FULL,
            workloadid="platform-shared",
            costcenter="CC-AIP",
            service="knowledge-retrieval",
            sharedresource="true",
            chargebackmodel="shared-consumption",
        )
        search = CostRow(
            "2026-11",
            10,
            "GBP",
            "sub",
            "/r/srch",
            "srch-shared",
            "Microsoft.Search/searchServices",
            "svc",
            "RG-AZEU-AIP-SHD-DEV",
            "Usage",
            tags,
        )
        sc = build_report(
            [
                row(60, workloadid="acc", costcenter="dna", service="app-runtime"),
                search,
            ],
            Rules(),
            "2026-11",
        )["sharedChargeback"]
        [r] = sc["resources"]
        self.assertEqual(
            r["keptReason"],
            "its AI Search usage couldn't be read this month (see Warnings), so the platform "
            "keeps it",
        )

    def test_per_resource_totals_match_each_use_cases_share(self):
        usage = {
            "srch-shared": {
                "signal": "queries per index",
                "units": {"acc-docs": 3, "uc2-docs": 1},
            }
        }
        rep = build_report(self.rows(), Rules(), "2026-11", usage)
        totals = {}
        for r in rep["sharedChargeback"]["resources"]:
            for a in r["allocations"]:
                totals[a["workloadid"]] = totals.get(a["workloadid"], 0) + a["amount"]
        self.assertEqual(totals, {"acc": 7.5, "uc2": 2.5})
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
        self.assertEqual(
            (
                search["method"],
                search["allocations"],
                search["keptByPlatform"],
            ),  # no usage: nobody pays
            ("kept by the platform", [], 50.0),
        )
        s = {x["workloadid"]: x["sharedShare"] for x in rep["statement"]}
        self.assertEqual(s, {"acc": 50.0, "uc2": 50.0})  # sums of per-resource charges
        self.assertEqual(
            (
                rep["sharedChargeback"]["measuredCost"],
                rep["sharedChargeback"]["measuredPercent"],
            ),
            (100.0, 66.67),
        )
        self.assertTrue(rep["reconciles"])

    def test_unmatched_usage_awaits_mapping(self):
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
        # 50 measured to ACC; the unmatched 50 awaits mapping and is charged to no one (it has its own sheet)
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in cosmos["allocations"]}, {"acc": 50.0}
        )
        self.assertEqual(
            (cosmos["cost"], rep["sharedChargeback"]["measuredCost"]), (50.0, 50.0)
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            (waiting["resource"], waiting["amount"], waiting["items"]),
            ("cosmos-azeu-aip-shd-aif-dev", 50.0, [{"item": "misc", "percent": 50.0}]),
        )
        self.assertIn(
            "not named per the standard or mapped in rules.json", waiting["reason"]
        )
        self.assertTrue(rep["reconciles"])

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

    def test_an_unregistered_project_and_prefix_await_mapping(self):
        """tst's mappings were removed from rules.json (it isn't a registered use case): its Foundry project and its
        Cosmos DB container now await mapping, charged to no one."""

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
        usage = projects(
            {
                "proj-azeu-aip-acc-dev": {"workloadid": "acc"},
                "proj-azeu-aip-tst-dev": {},
            },
            usage,
        )
        rep = build_report(rows, self.rules, "2026-11", usage)
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertEqual(s["acc"]["fromFoundryProject"], 30.0)  # uppercase names match
        self.assertNotIn("tst", s)
        c = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"].startswith("cosmos")
        )
        self.assertEqual(c["method"], "measured")
        self.assertEqual(
            {a["workloadid"]: a["amount"] for a in c["allocations"]}, {"acc": 80.0}
        )
        self.assertEqual(
            {a["agentid"]: a["amount"] for a in c["agentAllocations"]},
            {"trc": 50.0, "cae": 30.0},
        )
        waiting = {w["resource"]: w for w in rep["awaitingMapping"]["resources"]}
        self.assertEqual(
            waiting["cosmos-azeu-aip-shd-aif-dev"]["items"],
            [{"item": "tst-telemetry", "percent": 20.0}],
        )
        self.assertEqual(
            rep["totals"]["awaitingMapping"], 40.0
        )  # 20 of Foundry + 20 of Cosmos DB
        self.assertTrue(rep["reconciles"])

    def test_real_container_names_in_the_shared_account(self):
        """Names as they exist in DEV: database aip-acc (acc-cae, acc-trc) and Foundry's enterprise_memory, whose
        containers are named after Foundry project IDs. Unmapped project containers await mapping, charged to no one."""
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
            f"{PROJECT_A}-thread-message-store": 30,
            f"{PROJECT_B}-run-state-v1": 10,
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
        self.assertEqual(alloc, {"acc": 60.0})  # tst has resources but no usage here
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(waiting["amount"], 40.0)  # 40% unmapped: charged to no one
        self.assertEqual(
            waiting["items"],
            [  # largest first, in full
                {"item": f"{PROJECT_A}-thread-message-store", "percent": 30.0},
                {"item": f"{PROJECT_B}-run-state-v1", "percent": 10.0},
            ],
        )
        self.assertTrue(rep["reconciles"])

    def test_awaiting_items_are_capped_and_listed_largest_first(self):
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
        many = {
            f"container-{i}": 10 - i for i in range(8)
        }  # 8 names, total 52, none matches
        rep = build_report(
            [acc, cosmos],
            self.rules,
            "2026-11",
            {"cosmos-azeu-aip-shd-aif-dev": {"signal": "request units", "units": many}},
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            [i["item"] for i in waiting["items"]],
            [
                "container-0",
                "container-1",
                "container-2",
                "container-3",
                "container-4",
                "and 3 more",
            ],
        )
        self.assertEqual(
            (waiting["items"][0]["percent"], waiting["items"][-1]["percent"]),
            (19.2, 23.1),
        )  # 10/52, 12/52
        self.assertEqual(waiting["amount"], 100.0)

    def test_mapping_a_foundry_project_id_removes_the_fallback(self):
        import copy

        rules = copy.deepcopy(self.rules)
        rules.usage_mapping = [(PROJECT_A, "acc", ""), (PROJECT_B, "tst", "")] + list(
            rules.usage_mapping
        )
        self.assertEqual(
            rules.map_usage_key(f"{PROJECT_A}-agent-entity-store"), ("acc", "")
        )
        self.assertEqual(
            rules.map_usage_key(f"{PROJECT_B.upper()}-run-state-v1"), ("tst", "")
        )
        self.assertEqual(rules.map_usage_key("acc-trc"), ("acc", "trc"))
        self.assertEqual(
            rules.map_usage_key("ca-azeu-aip-acc-cae-agent-dev"), ("acc", "cae")
        )


if __name__ == "__main__":
    unittest.main()
