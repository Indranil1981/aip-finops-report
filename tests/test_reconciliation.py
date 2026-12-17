"""The Summary's reconciliation table: the export file's total, step by step, down to this report and its parts, each
step a formula, every line adding up to the cent. Exports are generated; the expected totals are computed here from the
generated rows, and LibreOffice recalculates the formulas."""

import io
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
import recalc
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service, workbook

PERIOD = "2026-12"
RULES = Rules.load(Settings.rules_path)


def table(ws) -> dict:
    """{label: amount} of the reconciliation table (columns I and J)."""
    top = next(
        r
        for r in range(1, ws.max_row + 1)
        if ws.cell(r, 9).value == "Reconciliation: the export file to this report"
    )
    out = {}
    for r in range(top + 1, ws.max_row + 1):
        label = ws.cell(r, 9).value
        if not label:
            break
        out[label] = ws.cell(r, 10).value
    return out


def generate(days, env="", second=False, measured=False):
    tmp = tempfile.mkdtemp()
    factories.write(Path(tmp), PERIOD, days, second_use_case=second)
    usage = (
        factories.demo_usage(second) if measured else factories.projects_usage(second)
    )
    return service.generate(
        LocalStore(tmp),
        Settings(exports_prefix="aip", report_environment=env),
        RULES,
        PERIOD,
        today=date(2026, 12, 31),
        usage=usage,
    )


class TheReconciliationTable(unittest.TestCase):
    def test_every_line_for_every_sample_combination(self):
        for case in factories.scenarios():
            for env in ("", "dev"):
                with self.subTest(case=case["id"], env=env or "all"):
                    res = generate(
                        case["days"],
                        env,
                        case["second_use_case"],
                        case["measured_usage"],
                    )
                    t, got = (
                        res.report["totals"],
                        table(
                            openpyxl.load_workbook(
                                io.BytesIO(res.content), data_only=True
                            )["Summary"]
                        ),
                    )
                    self.assertAlmostEqual(
                        got["Export file total (every row, EffectiveCost)"],
                        factories.expected_total(case["days"], case["second_use_case"]),
                        places=2,
                    )
                    report_line = (
                        f"This report: {env.upper()}"
                        if env
                        else "This report: every environment"
                    )
                    self.assertEqual(got[report_line], t["total"])
                    parts = [
                        got[k]
                        for k in (
                            "Charged to use cases",
                            "Kept by the platform: platform cost (platform-baseline)",
                            "Kept by the platform: shared cost not measured",
                            "Awaiting mapping (charged to no one yet)",
                            "Unattributed (no workloadid tag)",
                        )
                    ]
                    self.assertAlmostEqual(sum(parts), got[report_line], places=2)
                    self.assertEqual(
                        got["Check: the parts add up to this report"], "Yes"
                    )
                    self.assertEqual(
                        got["Check: this report equals the statement's total"], "Yes"
                    )

    def test_libreoffice_recalculates_the_same_amounts_and_checks(self):
        for env in ("", "dev"):
            with self.subTest(env=env or "all"), tempfile.TemporaryDirectory() as tmp:
                res = generate(random.Random(3).randint(3, 20), env, True, True)
                path = Path(tmp, "r.xlsx")
                path.write_bytes(res.content)
                shown = table(openpyxl.load_workbook(path, data_only=True)["Summary"])
                if not recalc.AVAILABLE:
                    self.skipTest("LibreOffice not installed")
                copy, errors = recalc.recalculate(path, Path(tmp, "recalculated"))
                self.assertEqual(errors, [])
                self.assertEqual(
                    table(openpyxl.load_workbook(copy, data_only=True)["Summary"]),
                    shown,
                )

    def test_a_rounding_cent_is_carried_by_the_parts_left_out(self):
        """The report's figures stay as shown everywhere; a cent of rounding between the file's total and the month
        goes to the largest part left out, so the lines still add up."""
        res = generate(5)
        rep = dict(res.report)
        month = rep["totals"]["total"]
        other = round(random.Random(9).uniform(5, 50), 2)
        rep["exportCheck"] = {
            **rep["exportCheck"],
            "fileTotal": round(month + other + 0.01, 2),
            "otherMonths": {"rows": 2, "cost": other},
        }
        got = table(
            openpyxl.load_workbook(
                io.BytesIO(workbook.build(rep, "December 2026", False)), data_only=True
            )["Summary"]
        )
        self.assertEqual(got["less: rows of other months"], round(other + 0.01, 2))
        self.assertEqual(got["The month in the export"], month)  # unchanged
        self.assertAlmostEqual(
            got["Export file total (every row, EffectiveCost)"]
            - got["less: rows of other months"],
            month,
            places=2,
        )

    def test_without_an_export_check_it_starts_from_the_month(self):
        rep = dict(generate(2).report)
        rep.pop("exportCheck")
        got = table(
            openpyxl.load_workbook(
                io.BytesIO(workbook.build(rep, "December 2026", False)), data_only=True
            )["Summary"]
        )
        self.assertNotIn("Export file total (every row, EffectiveCost)", got)
        self.assertEqual(got["The month in the export"], rep["totals"]["total"])


if __name__ == "__main__":
    unittest.main()
