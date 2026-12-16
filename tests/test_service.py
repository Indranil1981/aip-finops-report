import base64
import io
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


class Service(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        sample.write(Path(self.tmp), "2026-11", days=5)
        self.rules = Rules.load(Settings.rules_path)

    def gen(self, spec, today):
        return service.generate(
            LocalStore(self.tmp), Settings(), self.rules, spec, today
        )

    def test_payload_carries_a_real_workbook(self):
        p = service.to_payload(self.gen("previous-month", date(2026, 12, 2)))
        self.assertEqual(
            (p["period"], p["periodLabel"], p["partial"]),
            ("2026-11", "November 2026", False),
        )
        self.assertEqual(p["fileName"], "aip-chargeback-2026-11.xlsx")
        wb = load_workbook(io.BytesIO(base64.b64decode(p["contentBase64"])))
        self.assertIn("Summary", wb.sheetnames)
        self.assertTrue(p["reconciles"])
        self.assertEqual(
            set(p["totals"]),
            {
                "total",
                "chargedToUseCases",
                "sharedPool",
                "platformBaseline",
                "unattributed",
            },
        )

    def test_current_month_is_flagged_month_to_date(self):
        r = self.gen("month-to-date", date(2026, 11, 20))
        self.assertTrue(r.partial)
        self.assertEqual(r.file_name, "aip-chargeback-2026-11-month-to-date.xlsx")

    def test_failed_usage_collection_the_platform_keeps_what_needs_usage(self):
        def broken(settings, period):
            raise RuntimeError("no access")

        r = service.generate(
            LocalStore(self.tmp),
            Settings(),
            self.rules,
            "previous-month",
            date(2026, 12, 2),
            usage_collector=broken,
        )
        self.assertTrue(r.report["reconciles"])
        self.assertTrue(
            any("Measured usage not collected" in w for w in r.report["warnings"])
        )
        rows = {x["resource"]: x for x in r.report["sharedChargeback"]["resources"]}
        for name in (
            "cosmos-azeu-aip-shd-aif-dev",
            "srch-azeu-aip-shd-aif-dev",
            "LAW-AZEU-AIP-SHD-DEV",
        ):
            self.assertEqual(
                rows[name]["method"], "kept by the platform", name
            )  # no use case pays without usage
            self.assertIn("couldn't be read this month", rows[name]["keptReason"], name)
        self.assertEqual(
            rows["ACA-AZEU-AIP-SHD-DEV"]["method"], "follows the apps"
        )  # needs no collected usage
        [critical] = [a for a in r.report["attention"] if a["severity"] == "critical"]
        self.assertEqual(
            critical["text"],
            "Some usage couldn't be measured this month, so the platform holds that cost for now.",
        )

    def test_missing_month_raises_no_data(self):
        with self.assertRaises(service.NoData):
            self.gen("2026-08", date(2026, 12, 2))


if __name__ == "__main__":
    unittest.main()
