"""Rounded figures add up exactly: amounts are rounded to the cent one by one, and the leftover cent goes to the largest
share, so the statement sums to the export total (the workbook checks it with a formula on the rounded figures)."""

import io
import json
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import _paths  # noqa: F401
from chargeback.config import Rules
from chargeback.engine import build_report
from chargeback.environments import split
from chargeback.focus import CostRow
from report import workbook

RULES = Rules.load(Path(__file__).resolve().parents[1] / "api" / "rules.json")
RECALC = Path("/mnt/skills/public/xlsx/scripts/recalc.py")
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


def row(cost, name, environment="dev", **tags):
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
    )


def shared(cost, name):
    return row(
        cost,
        name,
        workloadid="platform-shared",
        chargebackmodel="shared-consumption",
        sharedresource="true",
    )


def shown_total(rep):
    """What the workbook's statement adds up to: each line as displayed (rounded)."""
    t = rep["totals"]
    others = (
        t["platformBaseline"],
        t["unattributed"],
        t["unallocatedShared"],
        t.get("keptByPlatform", 0.0),
    )
    return round(
        sum(s["direct"] + s["sharedShare"] for s in rep["statement"]) + sum(others), 2
    )


class ThirdsCannotRoundExactly(unittest.TestCase):
    """100 split three ways is 33.333…: rounded one by one, 33.33 x 3 = 99.99."""

    def report(self):
        return build_report(
            [
                row(10, "a", workloadid="aa"),
                row(10, "b", workloadid="bb"),
                row(10, "c", workloadid="cc"),
                shared(100, "shared-thing"),
            ],
            RULES,
            "2026-12",
            {},
        )

    def test_the_shares_add_up_to_the_shared_cost(self):
        rep = self.report()
        self.assertEqual(
            round(sum(s["sharedShare"] for s in rep["statement"]), 2), 100.00
        )
        self.assertEqual(
            sorted(s["sharedShare"] for s in rep["statement"]), [33.33, 33.33, 33.34]
        )

    def test_the_statement_adds_up_to_the_total(self):
        rep = self.report()
        self.assertEqual(shown_total(rep), rep["totals"]["total"])
        for s in rep["statement"]:
            self.assertEqual(
                s["total"], round(s["direct"] + s["sharedShare"], 2)
            )  # each line adds up too
        self.assertTrue(rep["reconciles"])


class AnyCostsAddUpExactly(unittest.TestCase):
    def test_two_thousand_random_cost_sets(self):
        rng = random.Random(2026)
        for case in range(2000):
            rows = [
                row(round(rng.uniform(0, 50), 4), f"r{case}-{i}", workloadid=f"uc{i}")
                for i in range(rng.randint(2, 6))
            ]
            rows += [
                shared(round(rng.uniform(0, 80), 4), f"s{case}-{i}")
                for i in range(rng.randint(1, 4))
            ]
            rows += [
                row(
                    round(rng.uniform(0, 5), 4),
                    f"b{case}",
                    workloadid="platform-shared",
                    chargebackmodel="platform-baseline",
                    sharedresource="true",
                ),
                row(round(rng.uniform(0, 5), 4), f"u{case}"),
            ]  # unattributed (no workloadid)
            rep = build_report(rows, RULES, "2026-12", {})
            with self.subTest(case=case):
                self.assertEqual(shown_total(rep), rep["totals"]["total"])
                pool = sum(s["sharedShare"] for s in rep["statement"])
                self.assertEqual(
                    round(pool, 2),
                    round(
                        rep["totals"]["sharedPool"]
                        - rep["totals"]["unallocatedShared"]
                        - rep["totals"].get("keptByPlatform", 0.0),
                        2,
                    ),
                )


class EnvironmentLinesAddUp(unittest.TestCase):
    def test_included_plus_left_out_is_the_export_total(self):
        rng = random.Random(7)
        for case in range(1000):
            rows = [
                row(
                    round(rng.uniform(0, 30), 4),
                    f"x{case}-{i}",
                    environment=rng.choice(["dev", "qa", "prod", ""]),
                )
                for i in range(rng.randint(3, 12))
            ]
            _, s = split(rows, "dev")
            with self.subTest(case=case):
                self.assertEqual(
                    s["exportTotal"], round(math.fsum(r.cost for r in rows), 2)
                )
                self.assertEqual(
                    round(
                        s["included"]
                        + sum(s["otherEnvironments"].values())
                        + s["noEnvironment"],
                        2,
                    ),
                    s["exportTotal"],
                )
                self.assertEqual(
                    s["included"],
                    round(
                        math.fsum(
                            r.cost for r in rows if r.tags["environment"] == "dev"
                        ),
                        2,
                    ),
                )


class WorkbookShowsIt(unittest.TestCase):
    def build(self):
        rep = build_report(
            [
                row(10, "a", workloadid="aa"),
                row(10, "b", workloadid="bb"),
                row(10, "c", workloadid="cc"),
                shared(100, "shared-thing"),
            ],
            RULES,
            "2026-12",
            {},
        )
        rep["environment"] = {
            "environment": "dev",
            "included": rep["totals"]["total"],
            "otherEnvironments": {"qa": 12.34},
            "noEnvironment": 1.0,
            "noEnvironmentLargest": [],
            "exportTotal": rep["totals"]["total"] + 13.34,
        }
        return rep, workbook.build(rep, "December 2026", True)

    def test_the_chart_sits_below_the_environment_lines(self):
        _, content = self.build()
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            drawing = z.read(
                next(
                    n
                    for n in z.namelist()
                    if re.match(r"xl/drawings/drawing\d+\.xml", n)
                )
            ).decode()
        chart_row = int(
            re.search(
                r"<(?:xdr:)?from>.*?<(?:xdr:)?row>(\d+)</(?:xdr:)?row>", drawing, re.S
            ).group(1)
        )  # 0-based
        import openpyxl

        ws = openpyxl.load_workbook(io.BytesIO(content))["Summary"]
        last_line = (
            next(
                r
                for r in range(1, 80)
                if ws.cell(r, 1).value == "Export total, all environments"
            )
            - 1
        )  # 0-based
        self.assertGreater(chart_row, last_line)

    @unittest.skipUnless(
        RECALC.exists() and shutil.which("soffice"),
        "LibreOffice recalculation not available",
    )
    def test_excel_formula_says_it_reconciles(self):
        _, content = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "r.xlsx")
            path.write_bytes(content)
            out = subprocess.run(
                [sys.executable, str(RECALC), str(path), "60"],
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(json.loads(out.stdout)["total_errors"], 0)
            import openpyxl

            ws = openpyxl.load_workbook(path, data_only=True)["Summary"]
            label_row = next(
                r
                for r in range(1, 60)
                if ws.cell(r, 1).value == "Statement reconciles to the export"
            )
            self.assertEqual(
                ws.cell(label_row, 7).value, "Yes"
            )  # recalculated, as in Excel
