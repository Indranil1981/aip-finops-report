import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

import _paths  # noqa: F401
import factories as sample
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service

RECALC = Path("/mnt/skills/public/xlsx/scripts/recalc.py")


def make_result(days=30, today=date(2026, 12, 2)):
    tmp = tempfile.mkdtemp()
    sample.write(Path(tmp), "2026-11", days=days)
    return service.generate(
        LocalStore(tmp),
        Settings(),
        Rules.load(Settings.rules_path),
        "previous-month",
        today,
    )


EXPECTED = sample.expected_figures(
    30
)  # computed from the generated resources' tags, independently of the engine


class Workbook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = make_result()
        cls.wb_values = load_workbook(io.BytesIO(cls.result.content), data_only=True)
        cls.wb_formulas = load_workbook(io.BytesIO(cls.result.content))

    def test_sheets(self):
        self.assertEqual(
            self.wb_values.sheetnames,
            [
                "Summary",
                "By service",
                "By agent",
                "By environment",
                "By cost centre",
                "Shared platform",
                "Shared chargeback",
                "Tag compliance",
                "Notes",
            ],
        )

    def test_statement_values_match_the_engine(self):
        s = self.wb_values["Summary"]
        rows = {
            s.cell(r, 1).value: [s.cell(r, c).value for c in range(2, 8)]
            for r in range(16, 22)
            if s.cell(r, 1).value
        }
        cc, direct, foundry, share, pct, total = rows["acc"]
        e = EXPECTED  # one use case (acc): it takes the whole shared pool
        self.assertEqual(cc, "dna")
        for got, want in (
            (direct, e["direct"]["acc"]),
            (foundry, e["fromProject"]["acc"]),
            (share, e["sharedPool"]),
            (total, e["direct"]["acc"] + e["sharedPool"]),
            (rows["Total"][5], e["total"]),
            (
                rows["Kept by the platform (platform-baseline)"][1],
                e["platformBaseline"],
            ),
        ):
            self.assertAlmostEqual(got, want, places=2)
        self.assertAlmostEqual(pct, 1.0)

    def test_totals_are_formulas_with_stored_values(self):
        f = self.wb_formulas["Summary"]
        total_row = next(r for r in range(16, 25) if f.cell(r, 1).value == "Total")
        self.assertTrue(str(f.cell(total_row, 7).value).startswith("=SUM("))
        self.assertAlmostEqual(
            self.wb_values["Summary"].cell(total_row, 7).value,
            EXPECTED["total"],
            places=2,
        )

    def test_key_figures_and_reconciliation(self):
        s = self.wb_values["Summary"]
        kf = {s.cell(r, 1).value: s.cell(r, 2).value for r in range(10, 14)}
        e = EXPECTED
        want = {
            "Total cost": e["total"],
            "Charged to use cases": round(e["direct"]["acc"] + e["sharedPool"], 2),
            "Shared pool (shared-consumption)": e["sharedPool"],
            "Unattributed cost": e["unattributed"],
        }
        self.assertEqual(set(kf), set(want))
        for k in want:
            self.assertAlmostEqual(kf[k], want[k], places=2, msg=k)
        rec = [
            s.cell(r, 7).value
            for r in range(20, 30)
            if "reconciles" in str(s.cell(r, 1).value)
        ]
        self.assertEqual(rec, ["Yes"])

    def test_foundry_attribution_block(self):
        sp = self.wb_values["Shared platform"]
        block = {
            sp.cell(r, 1).value: sp.cell(r, 3).value
            for r in range(1, 40)
            if sp.cell(r, 1).value
        }
        e = EXPECTED
        self.assertAlmostEqual(
            block["Charged to use cases through the project tag"],
            e["fromProjects"],
            places=2,
        )
        self.assertAlmostEqual(
            block["Total model cost on the shared Foundry"],
            e["foundryModels"],
            places=2,
        )
        self.assertAlmostEqual(
            block["Share attributed through the project tag"],
            e["fromProjects"] / e["foundryModels"],
            places=4,
        )

    def test_shared_chargeback_sheet(self):
        sc = self.wb_values["Shared chargeback"]
        header = [sc.cell(4, c).value for c in range(1, 9)]
        self.assertEqual(
            header,
            [
                "Resource",
                "Service",
                "Method",
                "Signal",
                "Shared cost",
                "Charged to acc",
                "Not allocated",
                "Agent split (measured)",
            ],
        )
        total_row = next(r for r in range(5, 30) if sc.cell(r, 1).value == "Total")
        self.assertAlmostEqual(
            sc.cell(total_row, 5).value, EXPECTED["sharedPool"], places=2
        )  # the whole shared pool
        self.assertAlmostEqual(
            sc.cell(total_row, 6).value, EXPECTED["sharedPool"], places=2
        )  # one use case: all of it
        names = [sc.cell(r, 1).value for r in range(5, total_row)]
        self.assertIn("srch-azeu-aip-shd-aif-dev", names)
        self.assertIn("cosmos-azeu-aip-shd-aif-dev", names)
        self.assertEqual(
            {sc.cell(r, 3).value for r in range(5, total_row)}, {"rule"}
        )  # no usage in this sample

    def test_tag_compliance_lists_untagged_resource(self):
        c = self.wb_values["Tag compliance"]
        names = [c.cell(r, 1).value for r in range(8, 20)]
        self.assertIn("azeuaipshddev", names)

    @unittest.skipUnless(
        RECALC.exists() and shutil.which("soffice"),
        "LibreOffice recalculation not available",
    )
    def test_libreoffice_recalculation_has_no_errors_and_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "r.xlsx")
            path.write_bytes(self.result.content)
            out = subprocess.run(
                [sys.executable, str(RECALC), str(path), "60"],
                capture_output=True,
                text=True,
                timeout=180,
            )
            res = json.loads(out.stdout)
            self.assertEqual((res["status"], res["total_errors"]), ("success", 0))
            recalculated = load_workbook(path, data_only=True)["Summary"]
            total_row = next(
                r for r in range(16, 25) if recalculated.cell(r, 1).value == "Total"
            )
            self.assertAlmostEqual(
                recalculated.cell(total_row, 7).value, EXPECTED["total"], places=2
            )
            sp = load_workbook(path, data_only=True)["Shared platform"]
            share = next(
                sp.cell(r, 3).value
                for r in range(1, 40)
                if sp.cell(r, 1).value == "Share attributed through the project tag"
            )
            self.assertAlmostEqual(
                share, EXPECTED["fromProjects"] / EXPECTED["foundryModels"], places=4
            )


class StoredResults(unittest.TestCase):
    """The stored-value step must work however openpyxl wrote the empty value (with or without lxml)."""

    def test_every_form_of_empty_value(self):
        from report.workbook import _store_results

        for empty in ("<v></v>", "<v/>", "<v />", ""):
            xml = f'<c r="B10" s="3"><f>SUM(B2:B9)</f>{empty}</c><c r="G20"><f>IF(A1=0,"Yes","No")</f>{empty}</c>'
            out = _store_results(xml, {"B10": 613.5, "G20": "Yes"})
            self.assertIn(
                '<c r="B10" s="3"><f>SUM(B2:B9)</f><v>613.5</v></c>', out, empty
            )
            self.assertIn(
                '<c r="G20" t="str"><f>IF(A1=0,"Yes","No")</f><v>Yes</v></c>',
                out,
                empty,
            )

    def test_existing_type_attribute_is_replaced_not_duplicated(self):
        from report.workbook import _store_results

        out = _store_results('<c r="A1" t="n"><f>1+1</f><v /></c>', {"A1": "ok"})
        self.assertEqual(out.count("t="), 1)
        self.assertIn('t="str"', out)

    def test_cells_without_a_known_value_are_left_alone(self):
        from report.workbook import _store_results

        xml = '<c r="C3"><f>1+1</f><v /></c>'
        self.assertEqual(_store_results(xml, {}), xml)


if __name__ == "__main__":
    unittest.main()
