import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import _paths  # noqa: F401
import factories as sample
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
            sample.write(
                exports, "2026-11", days=20, run_id="run-new"
            )  # newer run: must win
            sample.write(exports, "2026-10", days=31, run_id="run-oct")

            rules = Rules.load(Settings.rules_path)  # the shipped rules.json
            built = run(
                LocalStore(exports),
                LocalStore(results),
                Settings(months_to_build=2),
                rules,
                all_months=False,
                usage=sample.projects_usage(False),
            )  # the projects' own tags, as the collector reads them
            self.assertEqual(built, ["2026-10", "2026-11"])

            rep = json.loads((results / "2026-11" / "report.json").read_text())
            self.assertIn("run-new", rep["source"]["run"])
            self.assertEqual(rep["source"]["rows"], 20 * len(sample.resources()))
            self.assertTrue(rep["reconciles"])
            # ACC pays only what its apps use of the shared platform (the Container Apps environment follows the apps);
            # the rest has no usage data in this sample, so the platform keeps it
            acc = rep["statement"][0]
            e = sample.expected_figures(
                20
            )  # computed from the generated resources' tags
            self.assertEqual(
                (acc["workloadid"], acc["sharedShare"]),
                ("acc", e["sharedShare"]["acc"]),
            )
            self.assertAlmostEqual(
                acc["sharePercent"],
                round(100 * e["sharedShare"]["acc"] / e["sharedPool"], 2),
                places=2,
            )
            self.assertAlmostEqual(
                rep["totals"]["keptByPlatform"], e["keptByPlatform"], places=2
            )
            # shared pool: the shared-consumption resources, and Foundry usage without a project tag
            self.assertAlmostEqual(
                rep["totals"]["sharedPool"], e["sharedPool"], places=2
            )
            # the share of the shared Foundry's model cost that carries ACC's project tag
            self.assertAlmostEqual(
                rep["foundry"]["attributedPercent"],
                round(100 * e["fromProjects"] / e["foundryModels"], 2),
                places=2,
            )
            # Foundry usage with the project tag is charged directly to ACC, with its container apps
            self.assertAlmostEqual(
                rep["totals"]["fromFoundryProjects"], e["fromProjects"], places=2
            )
            self.assertAlmostEqual(acc["direct"], e["direct"]["acc"], places=2)
            # gaps in the sample are reported
            self.assertTrue(
                any("no valid chargebackmodel" in w for w in rep["tagFindings"])
            )  # a tag finding
            self.assertGreater(rep["totals"]["unattributed"], 0)

            idx = json.loads((results / "periods.json").read_text())
            self.assertEqual(idx["periods"], ["2026-11", "2026-10"])
            self.assertTrue((results / "2026-11" / "statement.csv").exists())

    def test_subscription_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            exports, results = Path(tmp, "e"), Path(tmp, "r")
            sample.write(exports, "2026-11", days=2)
            run(
                LocalStore(exports),
                LocalStore(results),
                Settings(subscription_ids=("11111111-1111-1111-1111-111111111111",)),
                Rules(),
            )
            rep = json.loads((results / "2026-11" / "report.json").read_text())
            self.assertEqual(rep["source"]["rows"], 0)


if __name__ == "__main__":
    unittest.main()
