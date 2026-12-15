"""The test data generator (tests/factories.py): generated from rules, reproducible, and free of hard-coded data."""

import json
import re
import unittest
from unittest import mock

import _paths  # noqa: F401
import factories


class GeneratedFromRules(unittest.TestCase):
    def test_same_seed_same_data(self):
        self.assertEqual(factories.resources(True), factories.resources(True))
        self.assertEqual(factories.demo_usage(), factories.demo_usage())
        self.assertEqual(factories.cosmos_account(), factories.cosmos_account())

    def test_another_seed_changes_the_amounts_not_the_platform(self):
        before = factories.resources(True)
        with mock.patch.object(factories, "SEED", factories.SEED + 1):
            after = factories.resources(True)
        self.assertEqual(
            [r[:5] for r in before], [r[:5] for r in after]
        )  # same names, types and tags
        self.assertNotEqual(
            [r[5] for r in before], [r[5] for r in after]
        )  # different daily costs

    def test_use_cases_and_agents_come_from_the_real_rules(self):
        rules = json.loads((factories.ROOT / "api" / "rules.json").read_text())
        expected = {}
        for m in rules["usageMapping"]:
            if m.get("agentid"):
                expected.setdefault(m["workloadid"], set()).add(m["agentid"])
        self.assertEqual(
            {k: set(v) for k, v in factories.use_cases().items()}, expected
        )
        apps = {
            r[4].get("agentid")
            for r in factories.resources()
            if r[2] == "microsoft.app/containerapps"
        }
        self.assertEqual(
            apps, set().union(*expected.values())
        )  # one container app per agent

    def test_names_follow_the_naming_standard_and_the_gaps_are_there(self):
        patterns = [
            r"^[A-Z]+-AZEU-AIP-SHD(-AIF)?-DEV$",
            r"^[a-z]+-azeu-aip-shd(-aif)?-dev$",
            r"^(cr)?azeuaipshd(aif)?dev$",
            r"^ca-azeu-aip-[a-z0-9]+-[a-z0-9]+-agt-dev$",
        ]
        for name, rg, *_ in factories.resources(True):
            self.assertTrue(any(re.match(p, name) for p in patterns), name)
            self.assertRegex(rg, r"^RG-AZEU-AIP-[A-Z0-9]+-DEV$")
        tags = [r[4] for r in factories.resources()]
        self.assertIn({}, tags)  # an untagged resource
        shared = [t for t in tags if t.get("workloadid") == "platform-shared"]
        self.assertTrue(
            any("chargebackmodel" not in t for t in shared)
        )  # a shared one without the model

    def test_cosmos_containers_follow_section_4_13(self):
        account = factories.cosmos_account()
        for c in account["containers"]:
            if c["owner"] in ("shared", "orphaned"):
                self.assertEqual(c["database"], "enterprise_memory")
                self.assertRegex(
                    c["container"], r"^[0-9a-f-]{36}-[a-z0-9-]+$"
                )  # <project ID>-<agent service name>
            else:
                self.assertEqual(c["database"], f"aip-{c['owner']}")
                self.assertTrue(c["container"].startswith(f"{c['owner']}-"))

    def test_the_generator_holds_no_data_lists(self):
        source = (factories.ROOT / "tests" / "factories.py").read_text()
        self.assertNotRegex(source, r"\d+\.\d{2}\),")  # no (…, 2.50), cost tuples
        self.assertNotRegex(
            source, r'"[a-z]+-telemetry":\s*\d'
        )  # no fixed usage figures
        self.assertNotRegex(
            source, r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        )  # no fixed IDs
