"""Only the AI Platform's subscription is reported: AIP_SUBSCRIPTION_IDS names it, and the cost of any other subscription
in the export is left out, shown and accounted for (the reconciliation's "rows of other subscriptions", the Export check's
subscriptions table). Without the setting, an export holding several subscriptions is reported whole, with a warning.
The subscriptions, their names and their costs are generated."""

import io
import random
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path

import openpyxl
from test_export_evidence import write_part
from test_reconciliation import table

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service

PERIOD = "2026-12"
RULES = Rules.load(Settings.rules_path)


class OnlyTheAttachedSubscription(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1222)
        self.days = self.rng.randint(2, 12)
        self.tmp = Path(tempfile.mkdtemp())
        first = factories.write(self.tmp, PERIOD, self.days)
        folder = next(p.parent for p in self.tmp.rglob("manifest.json"))
        self.ours = factories.subscription_id()
        self.other = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL, "aip-finops-report-tests/another-subscription"
            )
        )
        self.other_name = f"Another subscription {self.rng.randint(10, 99)}"
        base = next(iter(factories.rows(PERIOD, 1)))
        self.other_rows = []
        for d in range(1, self.days + 1):
            cost = round(self.rng.uniform(5, 60), 2)
            self.other_rows.append(
                {
                    **base,
                    "ChargePeriodStart": f"{PERIOD}-{d:02d}T00:00:00Z",
                    "SubAccountId": f"/subscriptions/{self.other}",
                    "SubAccountName": self.other_name,
                    "EffectiveCost": f"{cost:.2f}",
                    "BilledCost": f"{cost:.2f}",
                    "ResourceId": f"/subscriptions/{self.other}/resourceGroups/rg-x/providers/x/y/z{d}",
                    "ResourceName": f"z{d}",
                }
            )
        self.other_cost = round(
            sum(float(r["EffectiveCost"]) for r in self.other_rows), 2
        )
        factories.write_manifest(
            folder,
            self.tmp,
            [first, write_part(folder, "part_0_0002.csv.gz", self.other_rows)],
        )

    def generate(self, subscriptions=()):
        return service.generate(
            LocalStore(str(self.tmp)),
            Settings(exports_prefix="aip", subscription_ids=subscriptions),
            RULES,
            PERIOD,
            today=date(2026, 12, 31),
            usage=factories.projects_usage(False),
        )

    def subscriptions_table(self, res):
        ws = openpyxl.load_workbook(io.BytesIO(res.content), data_only=True)[
            "Export check"
        ]
        top = next(
            r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Subscription"
        )
        rows, r = [], top + 1
        while ws.cell(r, 1).value not in (None, "Total"):
            rows.append([ws.cell(r, c).value for c in range(1, 6)])
            r += 1
        return rows

    def test_the_setting_keeps_the_attached_subscription_only(self):
        res = self.generate((self.ours,))
        self.assertAlmostEqual(
            res.report["totals"]["total"], factories.expected_total(self.days), places=2
        )
        recon = table(
            openpyxl.load_workbook(io.BytesIO(res.content), data_only=True)["Summary"]
        )
        self.assertEqual(
            recon["less: rows of other subscriptions"], self.other_cost
        )  # left out, and shown
        rows = {r[1]: r for r in self.subscriptions_table(res)}
        self.assertEqual((rows[self.ours][4], rows[self.other][4]), ("Yes", "No"))
        self.assertEqual(
            (rows[self.other][0], rows[self.other][3]),
            (self.other_name, self.other_cost),
        )
        self.assertFalse([w for w in res.report["warnings"] if "subscriptions" in w])

    def test_without_the_setting_several_subscriptions_are_reported_with_a_warning(
        self,
    ):
        res = self.generate()
        self.assertAlmostEqual(
            res.report["totals"]["total"],
            factories.expected_total(self.days) + self.other_cost,
            places=2,
        )
        self.assertTrue(all(r[4] == "Yes" for r in self.subscriptions_table(res)))
        self.assertTrue(
            any("AIP_SUBSCRIPTION_IDS isn't set" in w for w in res.report["warnings"])
        )
        self.assertTrue(
            any(
                a["severity"] == "critical"
                and "more than one subscription" in a["text"]
                for a in res.report["attention"]
            )
        )

    def test_each_resource_names_its_subscription(self):
        res = self.generate()
        names = {r["subscription"] for r in res.report["resources"]}
        self.assertIn(self.other_name, names)
        self.assertIn("AIP DEV", names)  # the generator's name for its subscription


if __name__ == "__main__":
    unittest.main()
