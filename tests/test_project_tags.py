"""One shared Foundry resource, one project per use case, each project tagged with its use case: the project's own tags
decide who pays its model cost, with no list kept anywhere. Projects, use cases, agents and costs are generated (fixed
seed); the expected results are computed here, independently of the engine."""

import json
import math
import random
import tempfile
import unittest
from pathlib import Path

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.config import PLATFORM_SHARED, PROJECTS_KEY, Rules, Settings
from chargeback.engine import build_report
from chargeback.focus import CostRow
from chargeback.usage import collect, list_projects

PERIOD = "2026-12"
FOUNDRY = "microsoft.cognitiveservices/accounts"


def tags_usage(projects: dict) -> dict:
    return {
        PROJECTS_KEY: {
            "signal": "Foundry projects and their tags",
            "projects": projects,
        }
    }


def charge(
    rng, project: str | None, resource_tags: dict | None = None, **extra
) -> CostRow:
    """A model charge on the shared Foundry resource; Foundry adds the project tag (and agent.name for agent calls)."""
    tags = dict(
        resource_tags
        if resource_tags is not None
        else {
            "workloadid": PLATFORM_SHARED,
            "sharedresource": "true",
            "chargebackmodel": "shared-consumption",
            "service": "model-hosting",
            "costcenter": "CC-AIP",
        }
    )
    if project:
        tags["project"] = project
    tags.update(extra)
    return CostRow(
        PERIOD,
        round(rng.uniform(0.5, 200), 2),
        "GBP",
        "sub",
        "/r/aif-shared",
        "AIF-SHARED",
        FOUNDRY,
        "Cognitive Services",
        "rg-azeu-aip-shd-dev",
        "Usage",
        tags,
        day=f"{PERIOD}-01",
    )


class EachProjectsOwnTagsDecide(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(20261216)
        self.use_cases = sorted({f"uc{self.rng.randint(10, 99)}" for _ in range(4)})
        self.projects = {
            f"proj-azeu-aip-{uc}-{i}": {"workloadid": uc}
            for uc in self.use_cases
            for i in range(self.rng.randint(1, 2))
        }

    def test_every_projects_model_cost_goes_to_its_own_tags_use_case(self):
        rows = [
            charge(self.rng, name.upper())
            for name in self.projects
            for _ in range(self.rng.randint(1, 3))
        ]
        rep = build_report(rows, Rules(), PERIOD, tags_usage(self.projects))
        expected = {}
        for r in rows:
            uc = self.projects[r.tags["project"].lower()]["workloadid"]
            expected[uc] = expected.get(uc, 0.0) + r.cost
        got = {s["workloadid"]: s["fromFoundryProject"] for s in rep["statement"]}
        for uc, cost in expected.items():
            self.assertAlmostEqual(
                got[uc], round(cost, 2), delta=0.01 * len(rows), msg=uc
            )
        self.assertEqual(rep["totals"]["awaitingMapping"], 0.0)
        self.assertTrue(rep["reconciles"])

    def test_the_charge_decides_whatever_the_foundry_resources_own_tags(self):
        name = next(iter(self.projects))
        rows = [
            charge(self.rng, name, resource_tags={})
            for _ in range(self.rng.randint(1, 4))
        ]  # untagged resource
        rep = build_report(rows, Rules(), PERIOD, tags_usage(self.projects))
        uc = self.projects[name]["workloadid"]
        got = {s["workloadid"]: s["fromFoundryProject"] for s in rep["statement"]}
        self.assertAlmostEqual(
            got[uc], math.fsum(r.cost for r in rows), delta=0.01 * len(rows)
        )
        self.assertEqual(rep["totals"]["unattributed"], 0.0)

    def test_the_projects_agentid_gives_the_agent(self):
        name = next(iter(self.projects))
        agent = f"agt{self.rng.randint(100, 999)}"
        projects = {**self.projects, name: {**self.projects[name], "agentid": agent}}
        rows = [charge(self.rng, name) for _ in range(self.rng.randint(1, 3))]
        rep = build_report(rows, Rules(), PERIOD, tags_usage(projects))
        agents = {
            (a["workloadid"], a["agentid"]): a["cost"]
            for a in rep["breakdowns"]["byAgent"]
        }
        self.assertAlmostEqual(
            agents[(projects[name]["workloadid"], agent)],
            math.fsum(r.cost for r in rows),
            delta=0.01 * len(rows),
        )

    def test_a_project_without_a_use_cases_workloadid_awaits_mapping_and_is_called_out(
        self,
    ):
        untagged, platform = (
            f"proj-x{self.rng.randint(100, 999)}",
            f"proj-y{self.rng.randint(100, 999)}",
        )
        projects = {
            **self.projects,
            untagged: {"owner": "someone@infineum.com"},
            platform: {"workloadid": PLATFORM_SHARED},
        }
        bad = [charge(self.rng, untagged), charge(self.rng, platform)]
        rep = build_report(bad, Rules(), PERIOD, tags_usage(projects))
        self.assertAlmostEqual(
            rep["totals"]["awaitingMapping"], math.fsum(r.cost for r in bad), delta=0.02
        )
        self.assertEqual(
            rep["totals"]["keptByPlatform"], 0.0
        )  # never kept: a project isn't shared
        [called_out] = [
            f
            for f in rep["tagFindingTable"]
            if f["finding"].startswith("Foundry project without")
        ]
        self.assertEqual(
            {(r["resource"], r["found"]) for r in called_out["resources"]},
            {(untagged, "None"), (platform, PLATFORM_SHARED)},
        )
        self.assertAlmostEqual(
            called_out["cost"], math.fsum(r.cost for r in bad), delta=0.02
        )

    def test_tags_that_couldnt_be_read_blame_no_project(self):
        rows = [charge(self.rng, name) for name in self.projects]
        rep = build_report(rows, Rules(), PERIOD, {})  # no projects' tags this month
        self.assertAlmostEqual(
            rep["totals"]["awaitingMapping"],
            math.fsum(r.cost for r in rows),
            delta=0.01 * len(rows),
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertIn("couldn't be read", waiting["reason"])
        self.assertFalse(
            [
                f
                for f in rep["tagFindingTable"]
                if f["finding"].startswith("Foundry project without")
            ]
        )

    def test_usage_without_a_project_is_kept_by_the_platform(self):
        rows = [
            charge(self.rng, None) for _ in range(self.rng.randint(1, 3))
        ]  # Marketplace or other partner models
        rep = build_report(rows, Rules(), PERIOD, tags_usage(self.projects))
        self.assertAlmostEqual(
            rep["totals"]["keptByPlatform"],
            math.fsum(r.cost for r in rows),
            delta=0.01 * len(rows),
        )
        self.assertEqual(rep["totals"]["awaitingMapping"], 0.0)


class NothingKeptByHand(unittest.TestCase):
    def test_rules_json_has_no_project_list_and_an_old_one_is_ignored(self):
        shipped = json.loads(Path(Settings.rules_path).read_text())
        self.assertNotIn("foundryProjects", shipped)
        rng = random.Random(7)
        with tempfile.TemporaryDirectory() as tmp:
            old = dict(
                shipped, foundryProjects={"proj-a": f"uc{rng.randint(10, 99)}"}
            )  # an old file
            path = Path(tmp, "rules.json")
            path.write_text(json.dumps(old))
            rules = Rules.load(path)
        rep = build_report(
            [charge(rng, "proj-a")], rules, PERIOD, tags_usage({"proj-a": {}})
        )
        self.assertEqual(
            [s["workloadid"] for s in rep["statement"]], []
        )  # the old list decides nothing
        self.assertGreater(rep["totals"]["awaitingMapping"], 0)

    def test_the_generators_key_is_the_apps(self):
        self.assertEqual(factories.PROJECTS_KEY, PROJECTS_KEY)


class TheFoundryResourceIsFoundFromItsCharges(unittest.TestCase):
    """The report reads the projects of the Foundry resource whose charges carry Foundry's project tag, whatever the
    resource's own tags, so an untagged Foundry resource doesn't stop its projects' cost from being charged."""

    def test_found_from_the_project_tag_whatever_its_own_tags(self):
        from chargeback.usage import discover_shared

        rng = random.Random(17)
        account = f"/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/AIF-{rng.randint(1, 99)}"
        untagged = CostRow(
            PERIOD,
            1.0,
            "GBP",
            "sub",
            account,
            "AIF",
            FOUNDRY,
            "Cognitive Services",
            "rg",
            "Usage",
            {"project": "proj-a"},
        )
        as_project = CostRow(
            PERIOD,
            1.0,
            "GBP",
            "sub",
            f"{account}/projects/proj-b",
            "proj-b",
            f"{FOUNDRY}/projects",
            "Cognitive Services",
            "rg",
            "Usage",
            {"project": "proj-b"},
        )
        self.assertEqual(
            discover_shared([untagged, as_project])["foundry"], [account]
        )  # the resource, once

    def test_the_service_passes_the_rules_project_tag(self):
        from report.service import with_discovered

        rng = random.Random(19)
        account = f"/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/AIF-{rng.randint(1, 99)}"
        row = CostRow(
            PERIOD,
            1.0,
            "GBP",
            "sub",
            account,
            "AIF",
            FOUNDRY,
            "Cognitive Services",
            "rg",
            "Usage",
            {"foundryproject": "proj-a"},
        )
        found = with_discovered(Settings(), [row], project_tag="foundryproject")
        self.assertEqual(found.usage_foundry_account_ids, (account,))


class TheCollectorReadsTheProjectsTags(unittest.TestCase):
    ACCOUNT = "/subscriptions/s/resourceGroups/rg-azeu-aip-shd-dev/providers/Microsoft.CognitiveServices/accounts/AIF"

    def pages(self, rng):
        names = [f"PROJ-AZEU-AIP-UC{rng.randint(10, 99)}-{i}" for i in range(3)]
        first = [
            {
                "name": f"AIF/{n}",
                "properties": {"internalId": f"{i:08d}-0000-0000-0000-000000000000"},
                "tags": {"WorkloadId": f" {n.split('-')[3].lower()} "},
            }
            for i, n in enumerate(names[:2])
        ]
        second = [
            {
                "name": f"AIF/{names[2]}",
                "properties": {"internalId": "99999999-0000-0000-0000-000000000000"},
            }
        ]
        return names, {
            "first": {"value": first, "nextLink": "second"},
            "second": {"value": second},
        }

    def test_names_ids_and_tags_with_the_pages_followed(self):
        rng = random.Random(11)
        names, pages = self.pages(rng)
        got = list_projects(
            self.ACCOUNT, lambda url: pages["second" if url == "second" else "first"]
        )
        self.assertEqual(set(got), {n.lower() for n in names})
        for n in names[:2]:
            self.assertEqual(
                got[n.lower()]["tags"], {"workloadid": n.split("-")[3].lower()}
            )  # keys lower, trimmed
        self.assertEqual(got[names[2].lower()]["tags"], {})
        self.assertEqual(
            got[names[2].lower()]["internal"], "99999999000000000000000000000000"
        )

    def settings(self, cosmos=()):
        from types import SimpleNamespace as NS

        return NS(
            usage_cosmos_account_ids=list(cosmos),
            usage_search_services=[],
            usage_law_workspace_id="",
            usage_law_resource_name="",
            usage_foundry_account_ids=(self.ACCOUNT,),
        )

    def test_the_tags_come_with_the_usage_even_without_other_usage(self):
        rng = random.Random(13)
        names, pages = self.pages(rng)
        usage, notes = collect(
            self.settings(),
            PERIOD,
            None,
            None,
            projects_lister=lambda a: list_projects(
                a, lambda url: pages["second" if url == "second" else "first"]
            ),
        )
        self.assertEqual(
            set(usage[PROJECTS_KEY]["projects"]), {n.lower() for n in names}
        )
        self.assertEqual(notes, [])

    def test_a_failed_read_leaves_no_tags_and_says_so(self):
        def refused(account):
            raise PermissionError("(AuthorizationFailed) denied")

        with self.assertLogs("aip.finops.report", "WARNING"):
            usage, notes = collect(
                self.settings(), PERIOD, None, None, projects_lister=refused
            )
        self.assertNotIn(PROJECTS_KEY, usage)
        self.assertIn("can't be matched to use cases", notes[0])


if __name__ == "__main__":
    unittest.main()
