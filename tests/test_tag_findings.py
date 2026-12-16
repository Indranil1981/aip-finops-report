"""The tag findings in table form (the Tag compliance and Tag findings sheets).

Each kind of finding is produced from generated resources with random costs (fixed seed); the expected resources, cost
and values are computed here, independently of the engine. Then the two sheets are checked against the engine's table,
for every combination of the sample data.
"""

import io
import math
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import openpyxl

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback import environments
from chargeback.config import PLATFORM_SHARED, Rules, Settings
from chargeback.engine import build_report
from chargeback.focus import CostRow
from chargeback.store import LocalStore
from report import service, workbook

RULES = Rules.load(factories.demo_rules_file())
STD = RULES.tag_standard
ALLOWED = STD["allowedValues"]
TODAY = date(2026, 12, 16)
PERIOD = "2026-12"
USE_CASE = STD["registeredUseCases"][0]


def first_allowed(tag: str, avoid=()) -> str:
    return next(v for v in ALLOWED[tag] if v not in avoid)


def compliant_tags(workload: str = USE_CASE) -> dict:
    """A tag set that follows the standard, built from its allowed values (rules.json): no finding on its own."""
    platform = workload == PLATFORM_SHARED
    tags = {
        "platform": first_allowed("platform"),
        "workloadid": workload,
        "environment": first_allowed(
            "environment", STD["expiryRequiredFor"]["environment"]
        ),
        "owner": f"{workload}.owner@infineum.com",
        "costcenter": STD["platformCostCenter"]
        if platform
        else f"CC-{workload.upper()}",
        "criticality": first_allowed("criticality"),
        "dataclassification": first_allowed("dataclassification"),
        "supportgroup": f"{workload}-support",
        "lifecyclestatus": first_allowed(
            "lifecyclestatus", STD["expiryRequiredFor"]["lifecyclestatus"]
        ),
        "service": first_allowed("service"),
        "sharedresource": "true" if platform else "false",
    }
    if platform:
        tags["chargebackmodel"] = next(
            v for v in ALLOWED["chargebackmodel"] if v != "shared-consumption"
        )
    assert set(RULES.mandatory_tags) <= set(tags)
    return tags


def resources(
    rng,
    prefix: str,
    workload: str = USE_CASE,
    tags: dict | None = None,
    suffix: str = "",
    days: int = 1,
) -> list:
    """1 to 5 generated resources, each with a random cost on each of `days` days."""
    rows = []
    for i in range(rng.randint(1, 5)):
        name = f"{prefix}-{workload}-{i:02d}{suffix}"
        for d in range(1, days + 1):
            rows.append(
                CostRow(
                    PERIOD,
                    round(rng.uniform(0.5, 400), 2),
                    "GBP",
                    "sub",
                    f"/r/{name}",
                    name,
                    "microsoft.web/sites",
                    "svc",
                    f"RG-{workload.upper()}",
                    "Usage",
                    dict(tags if tags is not None else compliant_tags(workload)),
                    day=f"{PERIOD}-{d:02d}",
                )
            )
    return rows


def expected(rows) -> tuple[set, float]:
    names = {r.resource_name for r in rows}
    return names, round(math.fsum(r.cost for r in rows), 2)


def only(report, name: str, tag: str) -> dict:
    hits = [
        f for f in report["tagFindingTable"] if f["finding"] == name and f["tag"] == tag
    ]
    assert len(hits) == 1, (
        name,
        tag,
        [(f["finding"], f["tag"]) for f in report["tagFindingTable"]],
    )
    return hits[0]


class EachKindOfFinding(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(20261216)
        self.background = resources(self.rng, "ok")  # compliant: must add no finding

    def report(self, rows):
        return build_report(self.background + rows, RULES, PERIOD, {}, today=TODAY)

    def check(self, rows, name, tag, found, expected_value=None):
        report = self.report(rows)
        f = only(report, name, tag)
        names, cost = expected(rows)
        self.assertEqual({r["resource"] for r in f["resources"]}, names)
        self.assertEqual(f["cost"], cost)
        self.assertAlmostEqual(
            sum(r["cost"] for r in f["resources"]), cost, places=6
        )  # rows add up exactly
        self.assertEqual(f["found"], found)
        if expected_value is not None:
            self.assertEqual(f["expected"], expected_value)
        for key in ("finding", "tag", "found", "expected", "fix", "section"):
            self.assertTrue(f[key], key)
        return f

    def with_tags(self, prefix, workload=USE_CASE, suffix="", **changes):
        tags = compliant_tags(workload)
        tags.update(changes)
        return resources(self.rng, prefix, workload, tags, suffix)

    def test_compliant_resources_have_no_finding(self):
        self.assertEqual(self.report([])["tagFindingTable"], [])

    def test_value_not_in_the_standard(self):
        value = f"env{self.rng.randint(100, 999)}"
        self.check(
            self.with_tags("val", environment=value),
            "Value not in the standard",
            "environment",
            value,
            ", ".join(ALLOWED["environment"]),
        )

    def test_value_not_in_lower_case(self):
        value = first_allowed("service").upper()
        self.check(
            self.with_tags("case", service=value),
            "Value not in lower case",
            "service",
            value,
            value.lower(),
        )

    def test_agent_not_registered(self):
        agent = f"agt{self.rng.randint(100, 999)}"
        self.check(
            self.with_tags("agent", agentid=agent),
            "Agent not registered for its use case",
            "agentid",
            f"{agent} (use case {USE_CASE})",
        )

    def test_platform_resource_with_a_use_case_cost_centre(self):
        value = f"CC-X{self.rng.randint(100, 999)}"
        self.check(
            self.with_tags("pcc", PLATFORM_SHARED, costcenter=value),
            "Platform resource with a use case's cost centre",
            "costcenter",
            value,
            STD["platformCostCenter"],
        )

    def test_shared_flag_contradicts_workloadid(self):
        self.check(
            self.with_tags("flag", sharedresource="true"),
            "sharedresource contradicts workloadid",
            "sharedresource",
            f"true (workloadid {USE_CASE})",
        )

    def test_chargebackmodel_on_a_use_case(self):
        model = ALLOWED["chargebackmodel"][0]
        self.check(
            self.with_tags("model", chargebackmodel=model),
            "chargebackmodel on a use case's resource",
            "chargebackmodel",
            f"{model} (workloadid {USE_CASE})",
        )

    def test_environment_contradicts_the_name(self):
        tag_env = compliant_tags()["environment"]
        other = next(
            n
            for n in environments.NAMES
            if n != environments.ALIASES.get(tag_env, tag_env)
        )
        self.check(
            self.with_tags("name", suffix=f"-{other}"),
            "environment contradicts the resource name",
            "environment",
            tag_env,
        )

    def test_expiry_missing_expiry_format_expired_owner_managedby(self):
        needs = STD["expiryRequiredFor"]["lifecyclestatus"][0]
        self.check(
            self.with_tags("exp", lifecyclestatus=needs),
            "No expirydate where it's required",
            "expirydate",
            "None",
        )
        bad = f"{self.rng.randint(10, 28)}/12/2027"
        self.check(
            self.with_tags("fmt", expirydate=bad),
            "expirydate not in YYYY-MM-DD form",
            "expirydate",
            bad,
        )
        past = (TODAY - timedelta(days=self.rng.randint(1, 300))).isoformat()
        self.check(
            self.with_tags("old", expirydate=past),
            "Expiry date passed, still costing",
            "expirydate",
            past,
        )
        owner = f"Owner{self.rng.randint(1, 99)}@Infineum.com"
        self.check(
            self.with_tags("own", owner=owner),
            "owner isn't a lower-case email address",
            "owner",
            owner,
        )
        managed = f"terraform repo{self.rng.randint(1, 99)}"
        self.check(
            self.with_tags("mgd", managedby=managed),
            "managedby not in the standard's form",
            "managedby",
            managed,
        )

    def test_missing_mandatory_tags_grouped_by_what_is_missing(self):
        optional = [t for t in RULES.mandatory_tags if t != "workloadid"]
        gone = sorted(
            self.rng.sample(optional, 2), key=list(RULES.mandatory_tags).index
        )
        tags = {k: v for k, v in compliant_tags().items() if k not in gone}
        rows = resources(self.rng, "miss", tags=tags)
        self.check(rows, "Missing mandatory tags", ", ".join(gone), "None")
        bare = resources(self.rng, "bare", tags={})
        f = self.check(
            bare,
            "Missing mandatory tags",
            f"All {len(RULES.mandatory_tags)} mandatory tags",
            "None",
        )
        self.assertEqual(f["fix"], "Tag the resource with every mandatory tag")

    def test_a_use_case_with_more_than_one_cost_centre(self):
        a, b = sorted(f"CC-{self.rng.randint(100, 999)}{x}" for x in "AB")
        rows = self.with_tags("cca", costcenter=a) + self.with_tags("ccb", costcenter=b)
        report = self.report(rows)
        f = only(report, "Use case with more than one cost centre", "costcenter")
        values = sorted(
            {compliant_tags()["costcenter"], a, b}
        )  # the compliant background is the same use case
        self.assertEqual(f["found"], ", ".join(values))
        by_resource = {r["resource"]: r["found"] for r in f["resources"]}
        for r in rows:
            self.assertEqual(
                by_resource[r.resource_name], r.tags["costcenter"]
            )  # each resource shows its own

    def test_tagged_part_way_through_the_month(self):
        days = self.rng.randint(3, 9)
        untagged_days = self.rng.randint(1, days - 1)
        rows = resources(self.rng, "late", days=days)
        for r in rows:
            if int(r.day[-2:]) <= untagged_days:
                r.tags.pop("workloadid")
        report = self.report(rows)
        f = only(report, "Tagged part-way through the month", "workloadid")
        untagged = [r for r in rows if "workloadid" not in r.tags]
        names, cost = expected(untagged)
        self.assertEqual({r["resource"] for r in f["resources"]}, names)
        self.assertEqual(f["cost"], cost)
        first, last = f"{PERIOD}-01", f"{PERIOD}-{untagged_days:02d}"
        when = (
            f"None on {first}" if untagged_days == 1 else f"None from {first} to {last}"
        )
        self.assertEqual({r["found"] for r in f["resources"]}, {when})

    def test_platform_resource_without_a_valid_chargebackmodel(self):
        tags = compliant_tags(PLATFORM_SHARED)
        tags["chargebackmodel"] = f"model{self.rng.randint(1, 99)}"
        rows = resources(self.rng, "cbm", PLATFORM_SHARED, tags)
        f = self.check(
            rows,
            "No valid chargebackmodel on a platform-shared resource",
            "chargebackmodel",
            "None, or not allowed",
        )
        self.assertEqual(
            {r["found"] for r in f["resources"]}, {tags["chargebackmodel"]}
        )

    def test_findings_are_listed_largest_cost_first(self):
        rows = (
            self.with_tags("val", environment="envx")
            + self.with_tags("case", service="APP")
            + resources(self.rng, "bare", tags={})
        )
        costs = [f["cost"] for f in self.report(rows)["tagFindingTable"]]
        self.assertEqual(costs, sorted(costs, key=lambda c: -abs(c)))


class TheResourceGroupDecidesTheEnvironment(unittest.TestCase):
    """One subscription, DEV, QA and PROD divided by resource group: the group's name decides; the tag only when the
    group names no environment; a tag that contradicts its group is called out once, and the resource counts as the
    group's environment."""

    def setUp(self):
        self.rng = random.Random(1216)

    def rows(self, prefix, group, tags):
        return [
            CostRow(
                PERIOD,
                round(self.rng.uniform(0.5, 300), 2),
                "GBP",
                "sub",
                f"/r/{prefix}-{i}",
                f"{prefix}-{i}",
                "microsoft.web/sites",
                "svc",
                group,
                "Usage",
                dict(tags),
                day=f"{PERIOD}-01",
            )
            for i in range(self.rng.randint(1, 4))
        ]

    def test_the_group_decides_then_the_tag(self):
        for group_env in environments.NAMES:
            for tag_env in environments.NAMES:
                rows = self.rows(
                    "r",
                    f"RG-AZEU-AIP-ACC-{group_env.upper()}",
                    dict(compliant_tags(), environment=tag_env),
                )
                kept, _ = environments.split(rows, group_env)
                self.assertEqual(
                    len(kept), len(rows), (group_env, tag_env)
                )  # always the group's
        tagged = self.rows("t", "rg-shared", dict(compliant_tags(), environment="dev"))
        self.assertEqual(
            len(environments.split(tagged, "dev")[0]), len(tagged)
        )  # no environment in the group
        managed = self.rows(
            "m", "me_aca-azeu-aip-shd-dev_rg-azeu-aip-shd-dev_westeurope", {}
        )
        self.assertEqual(
            len(environments.split(managed, "dev")[0]), len(managed)
        )  # Azure's managed group

    def test_a_tag_that_contradicts_its_group_is_called_out_once(self):
        for group_env in environments.NAMES:
            tag_env = next(n for n in environments.NAMES if n != group_env)
            rows = self.rows(
                "x",
                f"RG-AZEU-AIP-ACC-{group_env.upper()}",
                dict(compliant_tags(), environment=tag_env),
            )
            report = build_report(rows, RULES, PERIOD, {}, today=TODAY)
            f = only(
                report, "environment tag contradicts the resource group", "environment"
            )
            self.assertEqual(f["found"], tag_env)
            self.assertEqual(
                {r["resource"] for r in f["resources"]}, {r.resource_name for r in rows}
            )
            self.assertEqual(f["cost"], expected(rows)[1])
            self.assertIn(f"Set environment = {group_env}", f["fix"])
            others = [
                x
                for x in report["tagFindingTable"]
                if x is not f and x["tag"] == "environment"
            ]
            self.assertEqual(others, [])  # not also "value not in the standard"

    def test_each_report_keeps_to_its_own_environment(self):
        """The DEV report says nothing about QA or PROD resources (their own reports do); a value that is none of
        DEV, QA and PROD belongs to no report, so it is called out with its resources and groups; an untagged
        resource whose group names no environment but whose parent does is named."""
        key = "dev"
        qa = self.rows(
            "qa", "RG-AZEU-AIP-ACC-QA", dict(compliant_tags(), environment="qa")
        )
        odd_value = f"env{self.rng.randint(100, 999)}"
        odd = self.rows(
            "odd", "rg-shared", dict(compliant_tags(), environment=odd_value)
        )
        untagged = {k: v for k, v in compliant_tags().items() if k != "environment"}
        child = [
            CostRow(
                PERIOD,
                round(self.rng.uniform(0.5, 50), 2),
                "GBP",
                "sub",
                f"/subscriptions/s/resourceGroups/rg-shared/providers/Microsoft.Search/searchServices/srch-a-{key}"
                f"/sharedPrivateLinkResources/link{i}",
                f"link{i}",
                "t",
                "svc",
                "rg-shared",
                "Usage",
                dict(untagged),
                day=f"{PERIOD}-01",
            )
            for i in range(self.rng.randint(1, 3))
        ]
        here = self.rows(
            "here",
            f"RG-AZEU-AIP-ACC-{key.upper()}",
            dict(compliant_tags(), environment=key),
        )
        kept, summary = environments.split(here + qa + odd + child, key)
        self.assertEqual(len(kept), len(here))
        found = service._environment_finding_rows(key.upper(), summary, RULES)
        self.assertFalse([f for f in found if f["found"] == "qa"])
        lines = service._environment_findings(key.upper(), summary, RULES)
        self.assertFalse([x for x in lines if "'qa'" in x])
        in_no_report = next(f for f in found if f["found"] == odd_value)
        self.assertEqual(
            {r["resource"] for r in in_no_report["resources"]},
            {r.resource_name for r in odd},
        )
        self.assertEqual(
            {r["resourceGroup"] for r in in_no_report["resources"]}, {"rg-shared"}
        )
        self.assertAlmostEqual(
            in_no_report["cost"], math.fsum(r.cost for r in odd), places=6
        )
        none = next(f for f in found if f["finding"] == "No environment tag")
        self.assertEqual(
            {r["resource"] for r in none["resources"]}, {r.resource_name for r in child}
        )
        self.assertEqual(none["fix"], f"Add environment = {key}")


def sheet_rows(ws, first_row):
    rows = []
    for r in range(first_row, ws.max_row + 1):
        values = [ws.cell(r, c).value for c in range(1, 9)]
        if not any(v not in (None, "") for v in values):
            break
        rows.append(values)
    return rows


class TheTwoSheets(unittest.TestCase):
    def test_both_sheets_show_the_engine_table_for_every_sample_combination(self):
        for case in factories.scenarios():
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as tmp:
                factories.write(
                    Path(tmp),
                    PERIOD,
                    case["days"],
                    gz=case["gzip"],
                    second_use_case=case["second_use_case"],
                )
                usage = (
                    factories.demo_usage(case["second_use_case"])
                    if case["measured_usage"]
                    else factories.projects_usage(case["second_use_case"])
                )
                for env in ("", "dev"):
                    res = service.generate(
                        LocalStore(tmp),
                        Settings(exports_prefix="aip", report_environment=env),
                        RULES,
                        PERIOD,
                        today=TODAY,
                        usage=usage,
                    )
                    self.check_sheets(
                        res.report, openpyxl.load_workbook(io.BytesIO(res.content))
                    )

    def check_sheets(self, report, book):
        table = report["tagFindingTable"]
        summary, detail = book["Tag compliance"], book["Tag findings"]
        self.assertEqual(summary["A10"].value, "Finding")
        shown = sheet_rows(summary, 11)
        self.assertEqual(
            shown,
            [
                [
                    f["finding"],
                    f["tag"],
                    f["found"],
                    f["expected"],
                    f["fix"],
                    f["section"],
                    len(f["resources"]),
                    f["cost"],
                ]
                for f in table
            ],
        )
        rows = sheet_rows(detail, 5)
        self.assertEqual(
            len(rows), sum(len(f["resources"]) for f in table)
        )  # one row per resource and finding
        for f in table:
            mine = [
                r
                for r in rows
                if r[2] == f["finding"]
                and r[3] == f["tag"]
                and {x["resource"] for x in f["resources"]} >= {r[0]}
            ]
            if f["resources"]:
                self.assertAlmostEqual(
                    sum(r[7] for r in mine), f["cost"], places=6, msg=f["finding"]
                )
        self.assertEqual(summary["B6"].value, len(table))
        self.assertEqual(summary["B7"].value, len({r[0] for r in rows}))
        self.assertEqual(
            detail.auto_filter.ref, f"A4:H{4 + len(rows)}" if rows else None
        )
        costs = [r[7] for r in rows]
        self.assertEqual(costs, sorted(costs, key=lambda c: -abs(c)))

    def test_no_finding_says_so_on_both_sheets(self):
        rng = random.Random(7)
        report = build_report(resources(rng, "ok"), RULES, PERIOD, {}, today=TODAY)
        book = openpyxl.load_workbook(
            io.BytesIO(workbook.build(report, "December 2026", True))
        )
        self.assertEqual(
            book["Tag compliance"]["A10"].value, "None: the tags follow the standard."
        )
        self.assertEqual(
            book["Tag findings"]["A4"].value,
            "No resource has a finding against the tagging standard.",
        )


if __name__ == "__main__":
    unittest.main()
