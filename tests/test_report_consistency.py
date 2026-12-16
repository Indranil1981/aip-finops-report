"""The report review of December 2026, one class per finding. Every sheet adds up to the Summary's figures; the Method
percentages come from exact amounts; the labels say what they mean; and the report explains what looked odd."""

import io
import random
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

import _paths  # noqa: F401
import factories
import recalc
from chargeback.config import Rules
from chargeback.engine import build_report
from chargeback.environments import split
from chargeback.focus import CostRow, to_row
from report import workbook

RULES = Rules.load(Path(__file__).resolve().parents[1] / "api" / "rules.json")
TAGS = {
    "platform": "aip",
    "owner": "x@infineum.com",
    "criticality": "low",
    "dataclassification": "confidential",
    "supportgroup": "dna",
    "lifecyclestatus": "build",
    "service": "app-runtime",
    "costcenter": "dna",
}


def row(cost, name, environment="dev", day="", **tags):
    with_day = (day,) if "day" in getattr(CostRow, "__dataclass_fields__", {}) else ()
    return CostRow(
        "2026-12",
        cost,
        "USD",
        "sub",
        f"/r/{name}",
        name,
        "type",
        "svc",
        "rg",
        "Usage",
        dict(TAGS, environment=environment, **tags),
        *with_day,
    )


def shared(cost, name, day="", **extra):
    return row(
        cost,
        name,
        day=day,
        workloadid="platform-shared",
        chargebackmodel="shared-consumption",
        sharedresource="true",
        **extra,
    )


def random_report(seed):
    """Odd amounts, several use cases and shared resources, a baseline and an unattributed resource."""
    rng = random.Random(seed)
    rows = [
        row(
            round(rng.uniform(0, 50), 4),
            f"r{i}",
            workloadid=f"uc{i}",
            agentid=rng.choice(["", "a1", "a2"]),
        )
        for i in range(rng.randint(2, 6))
    ]
    rows += [
        shared(
            round(rng.uniform(0, 80), 4),
            f"s{i}",
            service=rng.choice(["network", "data-platform"]),
        )
        for i in range(rng.randint(1, 5))
    ]
    rows += [
        row(
            round(rng.uniform(0, 5), 4),
            "base",
            workloadid="platform-shared",
            chargebackmodel="platform-baseline",
            sharedresource="true",
        ),
        row(round(rng.uniform(0, 5), 4), "untagged", costcenter=""),
    ]
    return build_report(rows, RULES, "2026-12", {})


def generated_rows():
    """The generated platform's export records (tests/factories.py), read as the report reads the real export."""
    return [
        r
        for r in (
            to_row(rec, "EffectiveCost") for rec in factories.rows("2026-12", 15, True)
        )
        if r
    ]


def realistic_report():
    """The generated platform: ACC and its agents, measured Cosmos DB and Log Analytics usage."""
    return build_report(
        generated_rows(),
        Rules.load(factories.demo_rules_file()),
        "2026-12",
        factories.demo_usage(True),
    )


class EverySheetAddsUpToTheSummary(unittest.TestCase):
    """Finding 1: totals differed by a cent between sheets (156.43 against 156.44, 147.48 against 147.47, 45.58
    against 45.55). Each sheet's rows now add up exactly to the Summary's figure."""

    def check(self, rep):
        t, statement = rep["totals"], {s["workloadid"]: s for s in rep["statement"]}
        sc = rep["sharedChargeback"]["resources"]

        def cents(x):
            return round(x * 100)

        # Shared chargeback holds what's charged and what the platform keeps; Awaiting mapping has its own sheet.
        self.assertEqual(
            cents(sum(r["cost"] for r in sc)),
            cents(t["sharedPool"] - t["awaitingMapping"]),
        )
        self.assertEqual(
            cents(sum(r["keptByPlatform"] for r in sc)), cents(t["keptByPlatform"])
        )
        self.assertEqual(
            cents(sum(a["amount"] for a in rep["awaitingMapping"]["resources"])),
            cents(t["awaitingMapping"]),
        )
        for w in rep["sharedChargeback"]["useCases"]:
            column = sum(
                a["amount"]
                for r in sc
                for a in r["allocations"]
                if a["workloadid"] == w
            )
            self.assertEqual(cents(column), cents(statement[w]["sharedShare"]), w)
        for r in sc:  # each row adds up too
            self.assertEqual(
                cents(r["cost"]),
                cents(sum(a["amount"] for a in r["allocations"]) + r["keptByPlatform"]),
                r["resource"],
            )
        b = rep["breakdowns"]
        self.assertEqual(
            cents(sum(x["cost"] for x in b["byCostCenter"])), cents(t["total"])
        )
        self.assertEqual(
            cents(sum(x["cost"] for x in b["byEnvironment"])), cents(t["total"])
        )
        for key in ("byAgent", "byService"):
            per_use_case = defaultdict(float)
            for x in b[key]:
                per_use_case[x["workloadid"]] += x["cost"]
            for w, s in statement.items():
                self.assertEqual(
                    cents(per_use_case.get(w, 0.0)), cents(s["direct"]), f"{key} {w}"
                )
        pool = sum(
            x["cost"]
            for x in b["sharedByService"]
            if x["chargebackmodel"] == "shared-consumption"
        )
        self.assertEqual(cents(pool), cents(t["sharedPool"]))
        self.assertEqual(
            cents(sum(x["cost"] for x in b["sharedByService"]) - pool),
            cents(t["platformBaseline"]),
        )
        c = rep["compliance"]
        self.assertEqual(
            cents(sum(x["cost"] for x in c["resources"])),
            cents(c["costWithMissingTags"]),
        )

    def test_five_hundred_random_reports(self):
        for seed in range(500):
            with self.subTest(seed=seed):
                self.check(random_report(seed))

    def test_the_generated_platform(self):
        self.check(realistic_report())


class MethodPercentagesComeFromExactAmounts(unittest.TestCase):
    """Finding 2: Log Analytics showed "measured 89.7%, rule 12.8%" (102.5%), computed from cent-rounded amounts on a
    0.39 cost. The parts now come from the exact amounts and add up to 100.0%."""

    def test_a_small_log_analytics_cost(self):
        func = "/subscriptions/s/resourcegroups/rg/providers/microsoft.web/sites/func-platform"  # the platform's own
        rows = [
            row(10, "ca-azeu-aip-acc-cae-agt-dev", workloadid="acc"),
            shared(0.39, "law-x", service="observability"),
            CostRow(
                "2026-12",
                1,
                "USD",
                "sub",
                func,
                "func-platform",
                "type",
                "svc",
                "rg",
                "Usage",
                dict(
                    TAGS,
                    environment="dev",
                    workloadid="platform-shared",
                    chargebackmodel="platform-baseline",
                    sharedresource="true",
                ),
            ),
        ]
        usage = {
            "law-x": {
                "signal": "Log Analytics billable data per source resource",
                "units": {
                    "/subscriptions/s/ca-azeu-aip-acc-cae-agt-dev": 879,
                    func: 121,
                },
            }
        }
        law = build_report(rows, RULES, "2026-12", usage)["sharedChargeback"][
            "resources"
        ][0]
        # 0.34 and 0.05 in cents would give 87.2% and 12.8%; the exact amounts give 87.9% and 12.1%
        self.assertEqual(
            workbook.method_text(law),
            "charged by usage 87.9%, kept by the platform 12.1%",
        )

    def test_parts_always_add_up_to_one_hundred(self):
        for r in realistic_report()["sharedChargeback"]["resources"]:
            if r["method"] == "measured":
                self.assertAlmostEqual(
                    sum(p["percent"] for p in r["methodParts"]), 100.0, places=6
                )


class AgentLabelsSayWhatTheyMean(unittest.TestCase):
    """Finding 4: "(shared by agents)" appeared for FinOps, which has no agents."""

    def test_use_cases_with_and_without_agents(self):
        rows = [
            row(5, "ca-acc-cae", workloadid="acc", agentid="cae"),
            row(3, "ca-acc-mcp", workloadid="acc"),
            row(2, "func-finops", workloadid="finops"),
        ]
        agents = {
            (x["workloadid"], x["agentid"])
            for x in build_report(rows, RULES, "2026-12")["breakdowns"]["byAgent"]
        }
        self.assertEqual(
            agents,
            {
                ("acc", "cae"),
                ("acc", "(not agent-specific)"),
                ("finops", "(no agents)"),
            },
        )


class PartlyTaggedResourcesAreExplained(unittest.TestCase):
    """Finding 6: a shared search service was both shared and unattributed in one month, with no explanation."""

    def test_the_untagged_days_are_named(self):
        rng = random.Random(1205)
        untagged, tagged = (
            round(rng.uniform(1, 50), 2),
            round(rng.uniform(50, 150), 2),
        )  # generated amounts
        rows = [
            row(untagged, "srch-x", day="2026-12-01", workloadid="", costcenter=""),
            shared(tagged, "srch-x", day="2026-12-05", service="knowledge-retrieval"),
            row(1, "ca-acc", workloadid="acc"),
        ]
        findings = build_report(rows, RULES, "2026-12")[
            "tagFindings"
        ]  # a tag finding now
        note = next((w for w in findings if w.startswith("srch-x:")), "")
        self.assertIn(
            f"{round(untagged, 2)} of its cost (2026-12-01) carries no workloadid tag",
            note,
        )
        self.assertIn(f"{round(tagged, 2)} is tagged, tagged from 2026-12-05", note)

    def test_the_export_gives_each_row_its_day(self):
        cost_row = to_row(
            {
                "ChargePeriodStart": "2026-12-05T00:00:00Z",
                "EffectiveCost": "1.5",
                "ResourceId": "/r/x",
                "Tags": "{}",
            },
            "EffectiveCost",
        )
        self.assertEqual((cost_row.period, cost_row.day), ("2026-12", "2026-12-05"))


class UseCasesChargedOnlyThroughUsageAreCalledOut(unittest.TestCase):
    """Finding 7: tst was charged 1.71 though no resource carries workloadid tst. As agreed, tst's mappings are removed
    from rules.json (it isn't a registered use case), so its usage now awaits mapping and is charged to no one."""

    def test_tst(self):
        rows = [
            row(10, "ca-acc", workloadid="acc"),
            shared(30, "cosmos-x", service="data-platform"),
        ]
        usage = {
            "cosmos-x": {
                "signal": "Cosmos DB billed throughput per database and container",
                "units": {"aip-tst/tst-telemetry": 100, "aip-acc/acc-trc": 100},
            }
        }
        rep = build_report(rows, RULES, "2026-12", usage)
        self.assertNotIn("tst", {s["workloadid"] for s in rep["statement"]})
        self.assertEqual(rep["totals"]["awaitingMapping"], 15.0)
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            (waiting["resource"], waiting["items"][0]["item"]),
            ("cosmos-x", "aip-tst/tst-telemetry"),
        )


class BreakdownSheets(unittest.TestCase):
    """Findings 3 and 9: By environment and By cost centre missed the unattributed cost; By environment repeated "dev"
    on every row of a DEV report; Shared platform named no resources."""

    def sheets(self, rep):
        import openpyxl

        return openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", True))
        )

    def test_one_environment_report_has_no_by_environment_sheet(self):
        rep = realistic_report()
        self.assertIn("By environment", self.sheets(rep).sheetnames)
        rep["environment"] = {
            "environment": "dev",
            "included": rep["totals"]["total"],
            "otherEnvironments": {},
            "noEnvironment": 0.0,
            "noEnvironmentLargest": [],
            "exportTotal": rep["totals"]["total"],
        }
        self.assertNotIn("By environment", self.sheets(rep).sheetnames)

    def test_cost_centre_includes_resources_without_a_workloadid(self):
        rows = [
            row(10, "ca-acc", workloadid="acc"),
            row(4, "untagged", costcenter="CC-X"),
            row(1, "bare", costcenter=""),
        ]
        cc = {
            x["costcenter"]: x["cost"]
            for x in build_report(rows, RULES, "2026-12")["breakdowns"]["byCostCenter"]
        }
        self.assertEqual(cc, {"dna": 10.0, "CC-X": 4.0, "(no costcenter tag)": 1.0})

    def test_shared_platform_names_its_largest_resources(self):
        ws = self.sheets(realistic_report())["Shared platform"]
        self.assertEqual(ws.cell(3, 4).value, "Largest resources")
        self.assertTrue(any(ws.cell(r, 4).value for r in range(4, 30)))


@unittest.skipUnless(recalc.AVAILABLE, "LibreOffice not installed")
class TheWorkbookAsExcelShowsIt(unittest.TestCase):
    """The workbook recalculated by LibreOffice, as Excel would: the totals a reader sees match the Summary."""

    def test_recalculated_totals(self):
        kept, env = split(generated_rows(), "dev")
        rep = build_report(
            kept,
            Rules.load(factories.demo_rules_file()),
            "2026-12",
            factories.demo_usage(True),
        )
        rep["environment"] = env
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "r.xlsx")
            path.write_bytes(workbook.build(rep, "December 2026", True))
            path, errors = recalc.recalculate(path, Path(tmp, "recalculated"))
            self.assertEqual(errors, [])
            import openpyxl

            book = openpyxl.load_workbook(path, data_only=True)
        summary, sc, tags, cc = (
            book["Summary"],
            book["Shared chargeback"],
            book["Tag compliance"],
            book["By cost centre"],
        )

        def find(ws, text, col=1):
            return next(r for r in range(1, 400) if ws.cell(r, col).value == text)

        self.assertEqual(
            summary.cell(find(summary, "Statement reconciles to the export"), 7).value,
            "Yes",
        )
        pool = summary["B12"].value
        sc_total, sc_head = find(sc, "Total"), 4
        heads = {
            sc.cell(sc_head, c).value: c
            for c in range(1, 30)
            if sc.cell(sc_head, c).value
        }
        self.assertAlmostEqual(
            sc.cell(sc_total, heads["Shared cost"]).value, pool, places=6
        )
        top = find(summary, "Use case")
        for r in range(
            top + 1, find(summary, "Kept by the platform (platform-baseline)")
        ):
            use_case, share = summary.cell(r, 1).value, summary.cell(r, 5).value
            if f"Charged to {use_case}" in heads:
                self.assertAlmostEqual(
                    sc.cell(sc_total, heads[f"Charged to {use_case}"]).value,
                    share,
                    places=6,
                )
        findings = book[
            "Tag findings"
        ]  # each resource missing tags is listed once, with its cost
        missing = [
            (findings.cell(r, 1).value, findings.cell(r, 8).value)
            for r in range(5, findings.max_row + 1)
            if str(findings.cell(r, 3).value or "").startswith("Missing mandatory tag")
        ]
        self.assertEqual(len(missing), len({name for name, _ in missing}))
        groups = {
            findings.cell(r, 4).value
            for r in range(5, findings.max_row + 1)
            if str(findings.cell(r, 3).value or "").startswith("Missing mandatory tag")
        }
        self.assertLessEqual(
            abs(sum(c for _, c in missing) - tags["B4"].value),
            0.005 * max(1, len(groups)),
        )
        self.assertAlmostEqual(
            cc.cell(find(cc, "Total"), 2).value, summary["B10"].value, places=6
        )


if __name__ == "__main__":
    unittest.main()
