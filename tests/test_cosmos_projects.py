"""Cosmos DB in DEV, with the real containers: the agent service's containers are named after Foundry project IDs and
mapped through foundryProjects (project name -> use case, "shared" or "platform"); independent containers by name."""

import io
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS

import openpyxl

import _paths  # noqa: F401
import factories
from chargeback.config import Rules
from chargeback.engine import build_report
from chargeback.focus import CostRow
from chargeback.usage import collect, list_projects
from report import workbook

RULES = Path(__file__).resolve().parents[1] / "api" / "rules.json"
ACCOUNT = (
    factories.cosmos_account()
)  # generated from the naming rules (tagging standard, 4.13)
SHD = ACCOUNT["shared"]  # the internal ID of PROJ-AZEU-AIP-SHD-DEV
ORPHAN = ACCOUNT["orphaned"]  # a project ID that matches no current project
ACC_PROJECT = factories.project_id(
    "PROJ-AZEU-AIP-ACC-DEV"
)  # a use case project on the shared Foundry
PROJECTS = {
    SHD.replace("-", ""): "proj-azeu-aip-shd-dev",
    ACC_PROJECT.replace("-", ""): "proj-azeu-aip-acc-dev",
}
RULES = (
    Path(__file__).resolve().parents[1] / "api" / "rules.json"
)  # the real rules, wherever the tests run from
FULL = {
    "platform": "aip",
    "environment": "dev",
    "owner": "x@infineum.com",
    "criticality": "low",
    "dataclassification": "confidential",
    "supportgroup": "dna",
    "lifecyclestatus": "build",
    "service": "data-platform",
}


def row(cost, name, **tags):
    return CostRow(
        "2026-12",
        cost,
        "GBP",
        "sub",
        f"/r/{name}",
        name,
        "type",
        "svc",
        "rg",
        "Usage",
        dict(FULL, **tags),
    )


def rows():
    return [
        row(60, "ca-azeu-aip-acc-cae-agt-dev", workloadid="acc", costcenter="dna"),
        row(20, "ca-azeu-aip-tst-dev", workloadid="tst", costcenter="dna"),
        row(
            100,
            "cosmos-azeu-aip-shd-aif-dev",
            workloadid="platform-shared",
            costcenter="dna",
            chargebackmodel="shared-consumption",
            sharedresource="true",
        ),
        row(
            0.61,
            "AIF-AZEU-AIP-SHD-DEV",
            workloadid="platform-shared",
            costcenter="dna",
            project="proj-azeu-aip-shd-dev",
            chargebackmodel="shared-consumption",
            sharedresource="true",
        ),
    ]


def usage(units, projects=PROJECTS):
    return {
        "cosmos-azeu-aip-shd-aif-dev": {
            "signal": "Cosmos DB request units per container",
            "units": units,
            "projects": projects,
        }
    }


CONTAINERS = ACCOUNT["containers"]
REAL_UNITS = {
    c["container"]: c["units"] for c in CONTAINERS
}  # keys as before Azure Monitor gave databases
DB_UNITS = {f"{c['database']}/{c['container']}": c["units"] for c in CONTAINERS}
USE_CASE_OWNERS = {c["owner"] for c in CONTAINERS} - {"shared", "orphaned"}


def units_of(*owners, agent=None):
    return sum(
        c["units"]
        for c in CONTAINERS
        if c["owner"] in owners and (agent is None or c["agent"] == agent)
    )


def expected_parts(cost=100.0):
    """The Cosmos DB row's three parts for `cost`, computed from the generated volumes as the report rounds them."""
    total = units_of(*USE_CASE_OWNERS, "shared", "orphaned")
    measured = (
        cost * units_of(*USE_CASE_OWNERS) / total
    )  # each part rounded from its exact value
    design = cost * units_of("shared") / total
    return round(measured, 2), round(design, 2), round(cost - measured - design, 2)


def method_text(parts=None, cost=100.0):
    """The Method text from the exact volumes (not the rounded amounts): each part to 0.1%, adding up to 100.0%, the
    leftover tenths going to the parts rounding moved furthest (largest remainder). Computed here independently."""
    total = units_of(*USE_CASE_OWNERS, "shared", "orphaned")
    exact = [
        100.0 * units_of(*USE_CASE_OWNERS) / total,
        100.0 * units_of("shared") / total,
    ]
    exact.append(100.0 - sum(exact))
    tenths = [round(p * 10) for p in exact]
    remainder = [round(exact[i] * 10 - tenths[i], 9) for i in range(3)]
    order = sorted(
        range(3), key=lambda i: -remainder[i] if 1000 > sum(tenths) else remainder[i]
    )
    for i in range(abs(1000 - sum(tenths))):
        tenths[order[i]] += 1 if 1000 > sum(tenths) else -1
    labels = ("measured", "shared by design", "rule")
    return ", ".join(f"{label} {t / 10:g}%" for label, t in zip(labels, tenths) if t)


def orphan_note(cost=100.0):
    total, orphaned = (
        units_of(*USE_CASE_OWNERS, "shared", "orphaned"),
        units_of("orphaned"),
    )
    count = sum(1 for c in CONTAINERS if c["owner"] == "orphaned")
    return (
        f"orphaned agent storage: {count} container(s) named after Foundry project ID(s) {ORPHAN}, which match no "
        f"project in the declared Foundry account(s); their {round(100 * orphaned / total, 1)}% "
        f"({cost * orphaned / total:,.2f}) was split by the agreed rule"
    )


class SharedProjectByDesign(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.load(RULES)
        self.rep = build_report(rows(), self.rules, "2026-12", usage(REAL_UNITS))
        self.cosmos = next(
            r
            for r in self.rep["sharedChargeback"]["resources"]
            if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
        )

    def test_the_three_parts(self):
        c = self.cosmos
        self.assertEqual(
            (c["measuredAmount"], c["sharedByDesignAmount"], c["ruleAmount"]),
            expected_parts(),
        )
        self.assertEqual(workbook.method_text(c), method_text(expected_parts()))

    def test_measured_shares_and_the_rule_for_the_rest(self):
        s = {x["workloadid"]: x for x in self.rep["statement"]}
        total = units_of(*USE_CASE_OWNERS, "shared", "orphaned")
        by_rule = (
            100 * units_of("shared", "orphaned") / total + 0.61
        )  # split 60 : 20 (direct costs)
        self.assertAlmostEqual(
            s["acc"]["sharedShare"],
            100 * units_of("acc") / total + by_rule * 0.75,
            places=2,
        )
        self.assertAlmostEqual(
            s["tst"]["sharedShare"],
            100 * units_of("tst") / total + by_rule * 0.25,
            places=2,
        )
        agents = {
            (a["workloadid"], a["agentid"]): a["amount"]
            for a in self.cosmos["agentAllocations"]
        }
        self.assertEqual(
            set(agents), {("acc", a) for a in factories.use_cases()["acc"]}
        )
        for (_, agent), amount in agents.items():
            self.assertAlmostEqual(
                amount, 100 * units_of("acc", agent=agent) / total, places=2
            )
        self.assertTrue(self.rep["reconciles"])

    def test_only_the_orphan_is_reported_and_the_shared_project_is_silent(self):
        notes = " ".join(self.rep["warnings"])
        self.assertIn(orphan_note(), notes)
        self.assertNotIn("matches no use case", notes)  # nothing else is unmatched
        self.assertNotIn(SHD, notes)  # shared by design: no warning
        self.assertNotIn("proj-azeu-aip-shd-dev", notes)  # model cost too

    def test_the_summary_measured_figure_is_exact(self):
        measured = (
            100
            * units_of(*USE_CASE_OWNERS)
            / units_of(*USE_CASE_OWNERS, "shared", "orphaned")
        )  # exact amount
        self.assertAlmostEqual(
            self.rep["sharedChargeback"]["measuredPercent"],
            round(100 * measured / 100.61, 2),
            places=2,
        )


class OtherTargets(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.load(RULES)

    def test_a_use_case_project_is_measured_by_its_name(self):
        rep = build_report(
            rows(),
            self.rules,
            "2026-12",
            usage({f"{ACC_PROJECT}-run-state-v1": 30, "tst-telemetry": 10}),
        )
        s = {x["workloadid"]: x for x in rep["statement"]}
        self.assertAlmostEqual(
            s["acc"]["sharedShare"], 75 + 0.61 * 0.75, places=2
        )  # 30/40 of 100, by project name
        self.assertEqual(
            rep["sharedChargeback"]["measuredPercent"], round(100 * 100 / 100.61, 2)
        )

    def test_platform_keeps_its_share_and_it_reconciles(self):
        rules = replace(
            self.rules,
            foundry_projects={
                **self.rules.foundry_projects,
                "proj-azeu-aip-shd-dev": "platform",
            },
        )
        rep = build_report(rows(), rules, "2026-12", usage(REAL_UNITS))
        self.assertEqual(rep["totals"]["keptByPlatform"], expected_parts()[1])
        self.assertEqual(
            rep["totals"]["platformBaseline"], 0.61
        )  # the shared project's model cost too
        self.assertTrue(rep["reconciles"])
        ws = openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", True))
        )
        cells = {
            str(c.value)
            for r in ws["Summary"].iter_rows()
            for c in r
            if c.value is not None
        }
        self.assertIn("Kept by the platform (measured platform usage)", cells)
        headers = [c.value for c in ws["Shared chargeback"][4]]
        self.assertIn("Kept by the platform", headers)

    def test_a_project_that_isnt_listed_is_named_in_the_note(self):
        projects = {**PROJECTS, ORPHAN.replace("-", ""): "proj-azeu-aip-old-dev"}
        rep = build_report(rows(), self.rules, "2026-12", usage(REAL_UNITS, projects))
        container = f"{ORPHAN}-thread-message-store"
        pct = round(100 * REAL_UNITS[container] / sum(REAL_UNITS.values()), 1)
        self.assertIn(
            f"{container} (project proj-azeu-aip-old-dev) ({pct}%)",
            " ".join(rep["warnings"]),
        )

    def test_without_the_project_list_it_behaves_as_before(self):
        rep = build_report(
            rows(), self.rules, "2026-12", usage(REAL_UNITS, projects={})
        )
        c = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
        )
        measured = 100 * units_of(*USE_CASE_OWNERS) / sum(REAL_UNITS.values())
        self.assertEqual(
            (c["measuredAmount"], c["sharedByDesignAmount"], c["ruleAmount"]),
            (round(measured, 2), 0.0, round(100 - measured, 2)),
        )


class ProjectLookup(unittest.TestCase):
    def test_ids_lose_their_dashes_names_lose_the_account_and_pages_are_followed(self):
        pages = {
            "p1": {
                "value": [
                    {
                        "name": "AIF-AZEU-AIP-SHD-DEV/PROJ-AZEU-AIP-SHD-DEV",
                        "properties": {"internalId": SHD.replace("-", "")},
                    }
                ],
                "nextLink": "p2",
            },
            "p2": {
                "value": [
                    {
                        "name": "AIF-AZEU-AIP-SHD-DEV/PROJ-AZEU-AIP-ACC-DEV",
                        "properties": {"internalId": ACC_PROJECT},
                    }
                ]
            },
        }
        got = list_projects(
            "/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/AIF",
            lambda url: pages["p2" if url == "p2" else "p1"],
        )
        self.assertEqual(got, PROJECTS)

    def settings(self, foundry=("/acct/AIF-AZEU-AIP-SHD-DEV",)):
        return NS(
            usage_cosmos_account_ids=[
                "/subscriptions/s/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-x"
            ],
            usage_search_services=[],
            usage_law_workspace_id="",
            usage_law_resource_name="",
            usage_foundry_account_ids=foundry,
        )

    def metrics(self):
        return NS(query_resource=lambda *a, **k: NS(metrics=[]))

    def test_the_project_list_is_attached_to_the_cosmos_usage(self):
        usage_, notes = collect(
            self.settings(),
            "2026-12",
            self.metrics(),
            None,
            projects_lister=lambda a: dict(PROJECTS),
        )
        self.assertEqual(usage_["cosmos-x"]["projects"], PROJECTS)
        self.assertEqual(notes, [])

    def test_a_failed_lookup_is_a_short_note(self):
        def fail(account):
            raise PermissionError("(AuthorizationFailed) denied")

        with self.assertLogs("aip.finops.report", "WARNING"):
            usage_, notes = collect(
                self.settings(), "2026-12", self.metrics(), None, projects_lister=fail
            )
        self.assertEqual(usage_["cosmos-x"]["projects"], {})
        self.assertIn(
            "Foundry projects of AIF-AZEU-AIP-SHD-DEV not read (access refused",
            notes[0],
        )
        self.assertNotIn("\n", notes[0])


class NamingConvention(unittest.TestCase):
    """Keys as Azure Monitor now returns them: "<database>/<container>" (tagging standard, section 4.13)."""

    def setUp(self):
        self.rules = Rules.load(RULES)
        self.rows = rows() + [
            row(20, "ca-azeu-aip-hrq-dev", workloadid="hrq", costcenter="CC-HR")
        ]

    def cosmos(self, units):
        rep = build_report(self.rows, self.rules, "2026-12", usage(units))
        return rep, next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
        )

    def test_the_real_account_with_database_names(self):
        rep, c = self.cosmos(DB_UNITS)
        self.assertEqual(
            (c["measuredAmount"], c["sharedByDesignAmount"], c["ruleAmount"]),
            expected_parts(),
        )
        agents = {(a["workloadid"], a["agentid"]) for a in c["agentAllocations"]}
        self.assertEqual(
            agents, {("acc", a) for a in factories.use_cases()["acc"]}
        )  # explicit lines still win
        self.assertIn(orphan_note(), " ".join(rep["warnings"]))

    def test_each_pattern(self):
        units = {
            "aip-hrq/documents": 40,  # 3. dedicated database: any container name
            "aip-shared/acc-cache": 10,  # 4. shared database, use case prefix
            "aip-shared/hrq-search-history": 10,
            "aip-shared/shared-reference-data": 30,  # 5. shared by design
            "aip-shared/app-logs": 10,
        }  # unknown prefix: unmatched, reported
        rep, c = self.cosmos(units)
        alloc = {a["workloadid"]: a["amount"] for a in c["allocations"]}
        direct = {"acc": 60, "tst": 20, "hrq": 20}  # rule weights: 60%, 20%, 20%
        for w, measured in (("acc", 10), ("hrq", 50), ("tst", 0)):
            self.assertAlmostEqual(
                alloc.get(w, 0.0), measured + 40 * direct[w] / 100, places=2
            )
        self.assertEqual(
            (c["measuredAmount"], c["sharedByDesignAmount"], c["ruleAmount"]),
            (60.0, 30.0, 10.0),
        )
        notes = " ".join(rep["warnings"])
        self.assertIn("Unmatched: aip-shared/app-logs (10.0%)", notes)
        self.assertNotIn("shared-reference-data", notes)
        self.assertTrue(rep["reconciles"])

    def test_unknown_use_cases_are_not_guessed(self):
        _, c = self.cosmos(
            {"aip-xyz/data": 10, "aip-shared/xyz-cache": 10}
        )  # xyz isn't a known use case
        self.assertEqual(c["method"], "rule")

    def test_older_keys_without_a_database_still_work(self):
        _, c = self.cosmos({"acc-cae": 10, "hrq-documents": 10})
        self.assertEqual(c["measuredAmount"], 100.0)


class MetricQuery(unittest.TestCase):
    def test_two_dimensions_are_joined(self):
        from chargeback.usage import aggregate_metric

        series = [
            NS(
                metadata_values={
                    "databasename": "aip-acc",
                    "collectionname": "acc-cae",
                },
                data=[NS(total=7), NS(total=3)],
            ),
            NS(
                metadata_values={
                    "DatabaseName": "enterprise_memory",
                    "CollectionName": f"{SHD}-run-state-v1",
                },
                data=[NS(total=5)],
            ),
            NS(metadata_values={"CollectionName": "no-database"}, data=[NS(total=2)]),
        ]
        got = aggregate_metric(
            NS(metrics=[NS(timeseries=series)]), ("DatabaseName", "CollectionName")
        )
        self.assertEqual(
            got,
            {
                "aip-acc/acc-cae": 10,
                f"enterprise_memory/{SHD}-run-state-v1": 5,
                "no-database": 2,
            },
        )

    def test_all_series_are_requested_not_the_top_10(self):
        calls = []
        metrics = NS(query_resource=lambda *a, **k: calls.append(k) or NS(metrics=[]))
        settings = NS(
            usage_cosmos_account_ids=[
                "/subscriptions/s/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/c"
            ],
            usage_search_services=[],
            usage_law_workspace_id="",
            usage_law_resource_name="",
            usage_foundry_account_ids=(),
        )
        collect(settings, "2026-12", metrics, None)
        self.assertEqual(
            calls[0]["filter"], "DatabaseName eq '*' and CollectionName eq '*'"
        )
        self.assertGreaterEqual(
            calls[0]["max_results"], 1000
        )  # Azure Monitor's default is 10 series


def metric(name, series):
    """A metrics result like azure-monitor-query's: series = {(database, container): [hourly maxima]}."""
    ts = [
        NS(
            metadata_values={"DatabaseName": db, "CollectionName": c},
            data=[NS(maximum=v) for v in values],
        )
        for (db, c), values in series.items()
    ]
    return NS(name=name, timeseries=ts)


HOURS = ACCOUNT["hours"]  # 14 days
DECEMBER_COST = ACCOUNT[
    "throughputCost"
]  # the account's throughput cost over those hours
LAYOUT = {(c["database"], c["container"]): (c["mode"], c["rus"]) for c in CONTAINERS}
OWNER = {(c["database"], c["container"]): c["owner"] for c in CONTAINERS}


def hourly_weight(key):
    """A container's billed weight per hour, as the flat daily cost suggests: manual at its RU/s, autoscale at its 10%
    minimum, at the autoscale rate (1.5x)."""
    mode, rus = LAYOUT[key]
    return rus if mode == "manual" else rus // 10 * 1.5


def weight_of(selected):
    return sum(hourly_weight(k) for k in LAYOUT if selected(k))


def december_metrics():
    """Hourly billed RU/s as the flat daily cost suggests: manual at its setting, autoscale at its 10% minimum."""
    provisioned = {
        k: [rus if kind == "manual" else rus // 10] * HOURS
        for k, (kind, rus) in LAYOUT.items()
    }
    autoscale_max = {
        k: [rus] * HOURS for k, (kind, rus) in LAYOUT.items() if kind == "autoscale"
    }
    return NS(
        metrics=[
            metric("ProvisionedThroughput", provisioned),
            metric("AutoscaleMaxThroughput", autoscale_max),
        ]
    )


class BilledCapacity(unittest.TestCase):
    def test_weights_are_billed_rus_hours_with_the_autoscale_rate(self):
        from chargeback.usage import billed_capacity

        w = billed_capacity(december_metrics())
        self.assertEqual(
            w["aip-acc/acc-cae"], LAYOUT[("aip-acc", "acc-cae")][1] * HOURS
        )  # manual: as set, every hour
        self.assertEqual(
            w["aip-tst/tst-telemetry"],
            LAYOUT[("aip-tst", "tst-telemetry")][1] // 10 * HOURS * 1.5,
        )
        self.assertEqual(len(w), len(LAYOUT))

    def test_the_december_split_of_the_real_throughput_cost(self):
        from chargeback.usage import billed_capacity

        cosmos = row(
            DECEMBER_COST,
            "cosmos-azeu-aip-shd-aif-dev",
            workloadid="platform-shared",
            costcenter="dna",
            chargebackmodel="shared-consumption",
            sharedresource="true",
        )
        rep = build_report(
            [rows()[0], rows()[1], cosmos],
            Rules.load(RULES),
            "2026-12",
            usage(billed_capacity(december_metrics())),
        )
        c = next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
        )
        total = weight_of(lambda k: True)
        use_cases = weight_of(lambda k: OWNER[k] in USE_CASE_OWNERS)
        shared, orphaned = (
            weight_of(lambda k: OWNER[k] == "shared"),
            weight_of(lambda k: OWNER[k] == "orphaned"),
        )
        cost = DECEMBER_COST
        self.assertAlmostEqual(
            c["measuredAmount"], cost * use_cases / total, places=2
        )  # ACC + TST
        self.assertAlmostEqual(
            c["sharedByDesignAmount"], cost * shared / total, places=2
        )  # the shared project
        self.assertAlmostEqual(
            c["ruleAmount"], cost * orphaned / total, places=2
        )  # orphaned
        agents = {
            (a["workloadid"], a["agentid"]): a["amount"] for a in c["agentAllocations"]
        }
        self.assertAlmostEqual(
            agents[("acc", "cae")],
            cost * hourly_weight(("aip-acc", "acc-cae")) / total,
            places=2,
        )
        self.assertIn(
            f"their {round(100 * orphaned / total, 1)}% ({cost * orphaned / total:,.2f}) was split by the "
            "agreed rule",
            " ".join(rep["warnings"]),
        )
        self.assertTrue(rep["reconciles"])

    def collect_with(self, capacity_result):
        calls = []

        def query_resource(rid, **k):
            calls.append(k)
            if "ProvisionedThroughput" in k["metric_names"]:
                if isinstance(capacity_result, Exception):
                    raise capacity_result
                return capacity_result
            return NS(
                metrics=[
                    NS(
                        name="TotalRequestUnits",
                        timeseries=[
                            NS(
                                metadata_values={
                                    "DatabaseName": "aip-acc",
                                    "CollectionName": "acc-cae",
                                },
                                data=[NS(total=50)],
                            )
                        ],
                    )
                ]
            )

        settings = NS(
            usage_cosmos_account_ids=[
                "/subscriptions/s/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/c"
            ],
            usage_search_services=[],
            usage_law_workspace_id="",
            usage_law_resource_name="",
            usage_foundry_account_ids=(),
        )
        return collect(
            settings, "2026-12", NS(query_resource=query_resource), None
        ), calls

    def test_the_collector_splits_by_billed_capacity_and_keeps_consumption(self):
        (u, notes), calls = self.collect_with(december_metrics())
        self.assertIn("billed throughput", u["c"]["signal"])
        self.assertEqual(
            u["c"]["units"]["aip-acc/acc-cae"],
            LAYOUT[("aip-acc", "acc-cae")][1] * HOURS,
        )
        self.assertEqual(u["c"]["consumed"], {"aip-acc/acc-cae": 50})
        cap = next(k for k in calls if "ProvisionedThroughput" in k["metric_names"])
        self.assertEqual(
            (cap["aggregations"], cap["granularity"].total_seconds()),
            (["Maximum"], 3600),
        )
        self.assertGreaterEqual(cap["max_results"], 1000)
        self.assertEqual(notes, [])

    def test_if_capacity_cant_be_read_it_falls_back_to_consumption_with_a_note(self):
        with self.assertLogs("aip.finops.report", "WARNING"):
            (u, notes), _ = self.collect_with(
                PermissionError("(AuthorizationFailed) denied")
            )
        self.assertEqual(u["c"]["units"], {"aip-acc/acc-cae": 50})
        self.assertIn("billed throughput not read (access refused", notes[0])
        self.assertIn("split by request units consumed instead", notes[0])


class CostCentreCallOut(unittest.TestCase):
    def test_the_note_names_the_resources_per_value(self):
        r = [
            row(
                10, "cosmos-azeu-aip-acc-aif-dev", workloadid="acc", costcenter="CC-ACC"
            ),
            row(10, "ca-azeu-aip-acc-cae-agt-dev", workloadid="acc", costcenter="dna"),
            row(10, "ca-azeu-aip-acc-trc-agt-dev", workloadid="acc", costcenter="dna"),
        ]
        rep = build_report(r, Rules.load(RULES), "2026-12", {})
        note = next(w for w in rep["warnings"] if "more than one costcenter" in w)
        self.assertIn(
            "CC-ACC (cosmos-azeu-aip-acc-aif-dev); dna (ca-azeu-aip-acc-cae-agt-dev, ca-azeu-aip-acc-trc-agt-dev)",
            note,
        )
        self.assertIn("a single value per use case", note)


class SharedByDesignList(unittest.TestCase):
    """rules.json sharedByDesign: shared resources split by the agreed rule on purpose (AI Search for now)."""

    def setUp(self):
        self.search = row(
            10.5,
            "srch-azeu-aip-shd-aif-dev",
            workloadid="platform-shared",
            costcenter="dna",
            chargebackmodel="shared-consumption",
            sharedresource="true",
        )

    def report(self, usage_):
        rules = replace(
            Rules.load(RULES), shared_by_design=frozenset({"srch-azeu-aip-shd-aif-dev"})
        )
        return build_report(
            [rows()[0], rows()[1], self.search], rules, "2026-12", usage_
        )

    def resource(self, rep):
        return next(
            r
            for r in rep["sharedChargeback"]["resources"]
            if r["resource"] == "srch-azeu-aip-shd-aif-dev"
        )

    def test_split_by_the_rule_labelled_and_silent(self):
        rep = self.report({})
        r = self.resource(rep)
        self.assertEqual(
            (
                r["method"],
                r["measuredAmount"],
                r["sharedByDesignAmount"],
                r["ruleAmount"],
            ),
            ("shared by design", 0.0, 10.5, 0.0),
        )
        self.assertEqual(workbook.method_text(r), "shared by design")
        alloc = {a["workloadid"]: a["amount"] for a in r["allocations"]}
        self.assertEqual(
            alloc, {"acc": round(10.5 * 0.75, 2), "tst": round(10.5 * 0.25, 2)}
        )  # direct 60 : 20
        self.assertFalse(any("srch-azeu-aip-shd-aif-dev" in w for w in rep["warnings"]))
        self.assertTrue(rep["reconciles"])

    def test_the_list_wins_over_any_usage_collected(self):
        rep = self.report(
            {
                "srch-azeu-aip-shd-aif-dev": {
                    "signal": "AI Search queries per index",
                    "units": {"ks-file-52-index": 4},
                }
            }
        )
        self.assertEqual(self.resource(rep)["method"], "shared by design")
        self.assertFalse(any("ks-file-52-index" in w for w in rep["warnings"]))

    def test_the_rules_file_lists_nothing_ai_search_is_condition_based(self):
        self.assertEqual(Rules.load(RULES).shared_by_design, frozenset())


SEARCH_ID = "/subscriptions/s/resourcegroups/rg-azeu-aip-shd-dev/providers/microsoft.search/searchservices/srch-azeu-aip-shd-aif-dev"
COSMOS_ID = "/subscriptions/s/resourcegroups/rg-azeu-aip-shd-dev/providers/microsoft.documentdb/databaseaccounts/cosmos-azeu-aip-shd-aif-dev"
FOUNDRY_ID = "/subscriptions/s/resourcegroups/rg-azeu-aip-shd-dev/providers/microsoft.cognitiveservices/accounts/aif-azeu-aip-shd-dev"
SHARED = dict(
    workloadid="platform-shared",
    costcenter="dna",
    chargebackmodel="shared-consumption",
    sharedresource="true",
)


def typed(cost, rid, rtype, **tags):
    return CostRow(
        "2026-12",
        cost,
        "GBP",
        "sub",
        rid,
        rid.rsplit("/", 1)[-1],
        rtype,
        "svc",
        "rg",
        "Usage",
        dict(FULL, **tags),
    )


class FoundFromTheTags(unittest.TestCase):
    """The shared resources to measure come from the cost data's tags: nothing to declare per environment."""

    def rows(self):
        return [
            typed(5, SEARCH_ID, "microsoft.search/searchservices", **SHARED),
            typed(
                5, SEARCH_ID, "microsoft.search/searchservices", **SHARED
            ),  # same, twice
            typed(9, COSMOS_ID, "microsoft.documentdb/databaseaccounts", **SHARED),
            typed(1, FOUNDRY_ID, "Microsoft.CognitiveServices/accounts", **SHARED),
            typed(
                3,
                "/x/cosmos-azeu-aip-acc-aif-dev",
                "microsoft.documentdb/databaseaccounts",
                workloadid="acc",
            ),
            typed(
                2,
                "/x/aif-azeu-aip-shd-qa",
                "microsoft.cognitiveservices/accounts",
                **dict(SHARED, chargebackmodel="platform-baseline"),
            ),
        ]  # kept by platform

    def test_shared_consumption_resources_by_kind(self):
        from chargeback.usage import discover_shared

        self.assertEqual(
            discover_shared(self.rows()),
            {
                "cosmos": [COSMOS_ID],
                "search": ["srch-azeu-aip-shd-aif-dev"],
                "foundry": [FOUNDRY_ID],
            },
        )

    def test_found_resources_fill_unset_settings_only(self):
        from chargeback.config import Settings
        from report.service import with_discovered

        s = with_discovered(Settings(), self.rows())
        self.assertEqual(
            (
                s.usage_cosmos_account_ids,
                s.usage_search_services,
                s.usage_foundry_account_ids,
            ),
            ((COSMOS_ID,), ("srch-azeu-aip-shd-aif-dev",), (FOUNDRY_ID,)),
        )
        override = with_discovered(
            Settings(usage_search_services=("srch-other",)), self.rows()
        )
        self.assertEqual(
            override.usage_search_services, ("srch-other",)
        )  # a set list is an override


class AiSearchConditions(unittest.TestCase):
    """AI Search: index size when readable, else queries, else the rule; each fallback noted with its reason."""

    def settings(self, workspace=""):
        return NS(
            usage_cosmos_account_ids=[],
            usage_search_services=["srch-azeu-aip-shd-aif-dev"],
            usage_law_workspace_id=workspace,
            usage_law_resource_name="",
            usage_foundry_account_ids=(),
        )

    def test_index_sizes_are_storage_plus_vectors(self):
        from chargeback.usage import index_sizes

        calls, answers = (
            [],
            {
                "indexes?": {
                    "value": [{"name": "acc-documents"}, {"name": "ks-file-52-index"}]
                },
                "acc-documents/stats": {"storageSize": 3000, "vectorIndexSize": 1000},
                "ks-file-52-index/stats": {"storageSize": 500, "vectorIndexSize": None},
            },
        )

        def get_json(url):
            calls.append(url)
            return next(v for k, v in answers.items() if k in url)

        self.assertEqual(
            index_sizes("srch-azeu-aip-shd-aif-dev", get_json),
            {"acc-documents": 4000, "ks-file-52-index": 500},
        )
        self.assertTrue(
            calls[0].startswith(
                "https://srch-azeu-aip-shd-aif-dev.search.windows.net/indexes?api-version="
            )
        )
        self.assertIn("$select=name", calls[0])

    def test_readable_sizes_are_the_basis(self):
        u, notes = collect(
            self.settings(),
            "2026-12",
            None,
            None,
            index_reader=lambda s: {
                "acc-documents": 4000,
                "ks-file-52-index": 500,
                "empty": 0,
            },
        )
        self.assertEqual(
            u["srch-azeu-aip-shd-aif-dev"]["units"],
            {"acc-documents": 4000, "ks-file-52-index": 500},
        )
        self.assertIn("index storage", u["srch-azeu-aip-shd-aif-dev"]["signal"])
        self.assertEqual(notes, [])

    def test_unreadable_sizes_fall_back_to_queries_with_a_note(self):
        logs = NS(
            query_workspace=lambda *a, **k: NS(tables=[NS(rows=[("acc-documents", 7)])])
        )

        def refused(service):
            raise PermissionError("(Forbidden) 403")

        with self.assertLogs("aip.finops.report", "WARNING"):
            u, notes = collect(
                self.settings("ws"), "2026-12", None, logs, index_reader=refused
            )
        self.assertEqual(
            u["srch-azeu-aip-shd-aif-dev"]["signal"], "AI Search queries per index"
        )
        self.assertIn(
            "index sizes not read (access refused: the app's identity needs Search Service Contributor "
            "on the search service); split by search queries instead.",
            notes[0],
        )

    def test_unreadable_sizes_and_no_logs_fall_back_to_the_rule_with_a_note(self):
        def unreachable(service):
            raise ConnectionError("timed out")

        with self.assertLogs("aip.finops.report", "WARNING"):
            u, notes = collect(
                self.settings(), "2026-12", None, None, index_reader=unreachable
            )
        self.assertNotIn("srch-azeu-aip-shd-aif-dev", u)
        self.assertIn("split by the agreed rule.", notes[0])

    def test_the_split_by_index_size_and_the_call_out(self):
        search = typed(10.5, SEARCH_ID, "microsoft.search/searchservices", **SHARED)
        rep = build_report(
            [rows()[0], rows()[1], search],
            Rules.load(RULES),
            "2026-12",
            {
                "srch-azeu-aip-shd-aif-dev": {
                    "signal": "AI Search index storage (bytes, vectors included)",
                    "units": {
                        "acc-documents": 6000,
                        "tst-logs": 2000,
                        "ks-file-52-index": 1500,
                        "ks-file-166-index": 500,
                    },
                }
            },
        )
        r = next(
            x
            for x in rep["sharedChargeback"]["resources"]
            if x["resource"] == "srch-azeu-aip-shd-aif-dev"
        )
        self.assertEqual(
            (r["measuredAmount"], r["ruleAmount"]), (8.4, 2.1)
        )  # 80% named, 20% not
        notes = " ".join(rep["warnings"])
        self.assertIn(
            "Unmatched: ks-file-52-index (15.0%), ks-file-166-index (5.0%).", notes
        )
        self.assertTrue(rep["reconciles"])

    def test_no_named_index_means_the_rule_with_every_index_called_out(self):
        search = typed(10.5, SEARCH_ID, "microsoft.search/searchservices", **SHARED)
        rep = build_report(
            [rows()[0], rows()[1], search],
            Rules.load(RULES),
            "2026-12",
            {
                "srch-azeu-aip-shd-aif-dev": {
                    "signal": "AI Search index storage (bytes, vectors included)",
                    "units": {"ks-file-52-index": 1500, "ks-file-796-index": 500},
                }
            },
        )
        r = next(
            x
            for x in rep["sharedChargeback"]["resources"]
            if x["resource"] == "srch-azeu-aip-shd-aif-dev"
        )
        self.assertEqual(r["method"], "rule")
        self.assertIn(
            "none matches a use case in rules.json; split by the agreed rule. Unmatched: ks-file-52-index (75.0%), "
            "ks-file-796-index (25.0%).",
            " ".join(rep["warnings"]),
        )


if __name__ == "__main__":
    unittest.main()
