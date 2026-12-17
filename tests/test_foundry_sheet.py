"""The Foundry sheet: every Foundry resource and project, who pays for its cost and how. A project's cost carries
Foundry's project tag, or the project in its resource name (resource@project). Values are generated (fixed seed); the
expected figures are computed here."""

import io
import math
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.config import PLATFORM_SHARED, PROJECTS_KEY, Rules, Settings
from chargeback.engine import build_report
from chargeback.focus import CostRow
from chargeback.store import LocalStore
from report import service, workbook

PERIOD = "2026-12"
FOUNDRY = "microsoft.cognitiveservices/accounts"
RULES = Rules.load(Settings.rules_path)


def rows_of(ws):
    header = next(
        r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Foundry resource"
    )
    out = []
    for r in range(header + 1, ws.max_row + 1):
        values = [ws.cell(r, c).value for c in range(1, 7)]
        if values[0] in (None, "Total"):
            break
        out.append(values)
    return out


class TheFoundrySheet(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1218)

    def charge(self, resource, cost, tags, name=None):
        return CostRow(
            PERIOD,
            cost,
            "GBP",
            "sub",
            f"/r/{resource}",
            name or resource,
            FOUNDRY,
            "Foundry Models",
            "rg-azeu-aip-x-dev",
            "Usage",
            dict(tags),
            day=f"{PERIOD}-01",
        )

    def test_the_sample_shared_foundry_and_its_projects(self):
        days = self.rng.randint(3, 15)
        with tempfile.TemporaryDirectory() as tmp:
            factories.write(Path(tmp), PERIOD, days)
            res = service.generate(
                LocalStore(tmp),
                Settings(exports_prefix="aip"),
                RULES,
                PERIOD,
                today=date(2026, 12, days + 1),
                usage=factories.projects_usage(False),
            )
        in_export = days * math.fsum(
            daily
            for _, _, rtype, _, _, daily in factories.resources(False)
            if rtype == FOUNDRY
        )
        shown = rows_of(openpyxl.load_workbook(io.BytesIO(res.content))["Foundry"])
        foundry_name = factories.FOUNDRY[0].format(ENV=factories.ENV.upper())
        self.assertTrue(shown and all(r[0] == foundry_name for r in shown))
        how = {r[4] for r in shown}
        self.assertIn("Through the project's workloadid tag", how)
        self.assertTrue(
            any(r[2] == "(platform)" for r in shown)
        )  # usage without a project
        self.assertAlmostEqual(
            sum(r[5] for r in shown), in_export, places=2
        )  # all of the export's Foundry cost

    def test_a_use_cases_own_foundry_with_projects_named_in_the_resource_name(self):
        uc, agent = f"uc{self.rng.randint(10, 99)}", f"agt{self.rng.randint(10, 99)}"
        resource = f"AIF-AZEU-AIP-{uc.upper()}-DEV"
        project = f"PROJ-AZEU-AIP-{uc.upper()}-{agent.upper()}-DEV"
        own, via_project = (
            round(self.rng.uniform(1, 40), 2),
            round(self.rng.uniform(1, 40), 2),
        )
        rows = [
            self.charge(resource, own, {"workloadid": uc}),  # the resource's own cost
            self.charge(
                resource,
                via_project,
                {"workloadid": uc},
                name=f"{resource}@{project}@AML",
            ),
        ]  # no tag
        usage = {
            PROJECTS_KEY: {
                "projects": {project.lower(): {"workloadid": uc, "agentid": agent}}
            }
        }
        rep = build_report(rows, RULES, PERIOD, usage)
        got = {
            (x["resource"], x["project"], x["chargedTo"], x["agent"], x["how"]): x[
                "cost"
            ]
            for x in rep["foundryResources"]
        }
        self.assertEqual(
            got[(resource, "", uc, "", "Directly: the resource's own workloadid tag")],
            own,
        )
        self.assertEqual(
            got[
                (
                    resource,
                    project.lower(),
                    uc,
                    agent,
                    "Through the project's workloadid tag",
                )
            ],
            via_project,
        )
        self.assertEqual(
            {s["workloadid"]: s["direct"] for s in rep["statement"]}[uc],
            round(own + via_project, 2),
        )

    def test_a_use_cases_own_foundry_still_pays_for_an_untagged_project(self):
        """On a use case's own Foundry, the resource's tag charges the cost even when the project isn't tagged: the
        sheet says so, nothing awaits mapping, and the project isn't reported as charged to no one."""
        uc = f"uc{self.rng.randint(10, 99)}"
        resource, project = f"AIF-AZEU-AIP-{uc.upper()}-DEV", f"proj-{uc}-x"
        cost = round(self.rng.uniform(1, 30), 2)
        rows = [
            self.charge(
                resource, cost, {"workloadid": uc}, name=f"{resource}@{project}@AML"
            )
        ]
        rep = build_report(
            rows, RULES, PERIOD, {PROJECTS_KEY: {"projects": {project: {}}}}
        )
        [row] = rep["foundryResources"]
        self.assertEqual(
            (row["project"], row["chargedTo"], row["how"]),
            (project, uc, "Directly: the resource's own workloadid tag"),
        )
        self.assertEqual(
            (
                {s["workloadid"]: s["direct"] for s in rep["statement"]}[uc],
                rep["totals"]["awaitingMapping"],
            ),
            (cost, 0.0),
        )
        self.assertFalse(
            [
                f
                for f in rep["tagFindingTable"]
                if f["finding"].startswith("Foundry project without")
            ]
        )

    def test_a_project_without_a_use_cases_workloadid_awaits_mapping(self):
        resource, project = "AIF-AZEU-AIP-SHD-DEV", f"proj-x{self.rng.randint(10, 99)}"
        cost = round(self.rng.uniform(1, 30), 2)
        rows = [
            self.charge(
                resource,
                cost,
                {
                    "workloadid": PLATFORM_SHARED,
                    "chargebackmodel": "shared-consumption",
                },
                name=f"{resource}@{project}@AML",
            )
        ]
        rep = build_report(
            rows, RULES, PERIOD, {PROJECTS_KEY: {"projects": {project: {}}}}
        )
        [row] = rep["foundryResources"]
        self.assertEqual(
            (row["project"], row["chargedTo"], row["cost"]),
            (project, "(awaiting mapping)", cost),
        )
        self.assertEqual(rep["totals"]["awaitingMapping"], cost)

    def test_the_sheet_agrees_with_the_statement_for_every_sample_combination(self):
        for case in factories.scenarios():
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as tmp:
                factories.write(
                    Path(tmp),
                    PERIOD,
                    case["days"],
                    gz=case["gzip"],
                    second_use_case=case["second_use_case"],
                )
                usage = (
                    factories.demo_usage(case["second_use_case"])
                    if case["measured_usage"]
                    else factories.projects_usage(case["second_use_case"])
                )
                rep = service.generate(
                    LocalStore(tmp),
                    Settings(exports_prefix="aip"),
                    RULES,
                    PERIOD,
                    today=date(2026, 12, 28),
                    usage=usage,
                ).report
                through = {}
                for x in rep["foundryResources"]:
                    if x["how"] == "Through the project's workloadid tag":
                        through[x["chargedTo"]] = (
                            through.get(x["chargedTo"], 0.0) + x["cost"]
                        )
                for s in rep["statement"]:
                    self.assertAlmostEqual(
                        through.get(s["workloadid"], 0.0),
                        s["fromFoundryProject"],
                        delta=0.01,
                        msg=s["workloadid"],
                    )

    def test_no_foundry_cost_says_so(self):
        rep = build_report(
            [
                CostRow(
                    PERIOD,
                    1.0,
                    "GBP",
                    "sub",
                    "/r/x",
                    "x",
                    "microsoft.web/sites",
                    "svc",
                    "rg",
                    "Usage",
                    {"workloadid": "acc"},
                )
            ],
            RULES,
            PERIOD,
            {},
        )
        book = openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", False))
        )
        self.assertEqual(book["Foundry"]["A4"].value, "No Foundry cost this period.")


if __name__ == "__main__":
    unittest.main()
