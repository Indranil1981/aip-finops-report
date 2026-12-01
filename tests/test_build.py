import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import _paths  # noqa: F401
import make_sample_export as sample
from chargeback.build import run
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore


class Build(unittest.TestCase):
    def test_latest_run_per_month_and_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            exports, results = Path(tmp, "exports"), Path(tmp, "results")
            old = sample.write(exports, "2026-11", days=10, run_id="run-old", gz=False)
            past = time.time() - 3600
            os.utime(old, (past, past))
            sample.write(exports, "2026-11", days=20, run_id="run-new")      # newer run: must win
            sample.write(exports, "2026-10", days=31, run_id="run-oct")

            rules = Rules.load(Settings.rules_path)       # the shipped rules.json, with the Foundry project mapping
            built = run(LocalStore(exports), LocalStore(results), Settings(months_to_build=2), rules, all_months=False)
            self.assertEqual(built, ["2026-10", "2026-11"])

            rep = json.loads((results / "2026-11" / "report.json").read_text())
            self.assertIn("run-new", rep["source"]["run"])
            self.assertEqual(rep["source"]["rows"], 20 * len(sample.RESOURCES))
            self.assertTrue(rep["reconciles"])
            # ACC is the only use case, so it takes the whole shared-consumption pool
            acc = rep["statement"][0]
            self.assertEqual((acc["workloadid"], acc["sharePercent"]), ("acc", 100.0))
            # shared pool: Container Apps env, Log Analytics, untagged Foundry usage, AI Search, storage, Cosmos DB
            self.assertEqual(rep["totals"]["sharedPool"], round(20 * (6.00 + 1.50 + 0.50 + 2.50 + 0.30 + 0.70), 2))
            # 4.00 of the 4.50 a day of shared Foundry model cost carries ACC's project tag
            self.assertEqual(rep["foundry"]["attributedPercent"], round(100 * 4.0 / 4.5, 2))
            # Foundry usage with the project tag is charged directly to ACC
            self.assertEqual(rep["totals"]["fromFoundryProjects"], round(20 * 4.00, 2))
            self.assertEqual(acc["direct"], round(20 * (2.00 + 1.00 + 4.00), 2))
            # gaps in the sample are reported
            self.assertTrue(any("no valid chargebackmodel" in w for w in rep["warnings"]))
            self.assertGreater(rep["totals"]["unattributed"], 0)

            idx = json.loads((results / "periods.json").read_text())
            self.assertEqual(idx["periods"], ["2026-11", "2026-10"])
            self.assertTrue((results / "2026-11" / "statement.csv").exists())

    def test_subscription_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            exports, results = Path(tmp, "e"), Path(tmp, "r")
            sample.write(exports, "2026-11", days=2)
            run(LocalStore(exports), LocalStore(results), Settings(subscription_ids=("11111111-1111-1111-1111-111111111111",)), Rules())
            rep = json.loads((results / "2026-11" / "report.json").read_text())
            self.assertEqual(rep["source"]["rows"], 0)


if __name__ == "__main__":
    unittest.main()
