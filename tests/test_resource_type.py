"""Microsoft's FOCUS export puts a display name in ResourceType ("Azure Cosmos DB account") and the Azure Resource Manager
type code in x_ResourceType: the report reads the code, so its rules for Foundry, container apps, private endpoints and
the shared resources it measures work on real exports. Values are generated."""

import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.build import latest_run_per_period, load_rows
from chargeback.config import Rules, Settings
from chargeback.focus import resource_type, to_row, type_from_id
from chargeback.store import LocalStore
from chargeback.usage import discover_shared
from report import service


class TheResourceTypeCode(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1217)
        self.code = self.rng.choice(sorted(factories.DISPLAY_NAMES))
        self.rid = f"/subscriptions/s/resourceGroups/rg/providers/{self.code}/res-{self.rng.randint(1, 99)}"

    def test_the_code_from_x_resource_type_not_the_display_name(self):
        rec = {
            "ChargePeriodStart": "2026-12-01",
            "ResourceType": factories.display_name(self.code),
            "x_ResourceType": self.code.upper(),
            "ResourceId": "",
        }
        self.assertNotEqual(
            rec["ResourceType"].lower(), self.code
        )  # a display name, as Microsoft writes it
        self.assertEqual(to_row(rec, "EffectiveCost").resource_type, self.code)

    def test_without_x_resource_type_the_code_comes_from_the_resource_id(self):
        rec = {
            "ResourceType": factories.display_name(self.code),
            "ResourceId": self.rid,
        }
        self.assertEqual(resource_type(rec), self.code)

    def test_nested_types_and_ids_without_a_provider(self):
        project = f"{self.rid.replace(self.code, 'Microsoft.CognitiveServices/accounts')}/projects/proj-a"
        self.assertEqual(
            type_from_id(project), "microsoft.cognitiveservices/accounts/projects"
        )
        self.assertEqual(type_from_id("/subscriptions/s/resourceGroups/rg"), "")
        self.assertEqual(
            resource_type({"ResourceType": "Marketplace offer", "ResourceId": "abc"}),
            "marketplace offer",
        )


class OnARealShapedExport(unittest.TestCase):
    """The generated export is shaped as Microsoft's (display names in ResourceType): Foundry is recognised, so the shared
    Foundry model cost is shown, and the shared resources to measure are found from the type codes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        factories.write(Path(self.tmp), "2026-12", random.Random(5).randint(3, 12))
        self.rules = Rules.load(Settings.rules_path)

    def test_the_shared_foundry_model_cost_is_shown(self):
        res = service.generate(
            LocalStore(self.tmp),
            Settings(exports_prefix="aip"),
            self.rules,
            "2026-12",
            today=date(2026, 12, 16),
            usage=factories.demo_usage(False),
        )
        self.assertGreater(res.report["foundry"]["sharedFoundryModelCost"], 0)

    def test_the_shared_resources_to_measure_are_found(self):
        store = LocalStore(self.tmp)
        folder, blobs = latest_run_per_period(store, "aip")["2026-12"]
        found = discover_shared(load_rows(store, blobs, self.rules, "2026-12", ()))
        self.assertTrue(found["cosmos"] and found["search"] and found["foundry"])


if __name__ == "__main__":
    unittest.main()
