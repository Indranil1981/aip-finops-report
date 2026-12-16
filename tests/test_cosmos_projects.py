"""Cosmos DB in DEV, with the real containers: the agent service's containers are named after Foundry project IDs and
mapped through the project's own workloadid tag (never platform-shared); independent containers by name."""

import io
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import openpyxl

import _paths  # noqa: F401
import factories
from chargeback.config import PROJECTS_KEY, Rules
from chargeback.engine import build_report
from chargeback.focus import CostRow
from chargeback.usage import collect, list_projects
from report import workbook

RULES = Path(__file__).resolve().parents[1] / "api" / "rules.json"
ACCOUNT = (
    factories.cosmos_account()
)  # generated from the naming rules (naming convention, README)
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


TAGS = factories.projects(
    second_use_case=False
)  # each project's own tags, generated: acc's tagged acc; the
#                                                        platform's shared project tagged platform-shared (a tagging error)


def usage(units, projects=PROJECTS, tags=TAGS):
    """Cosmos DB usage per container with the projects' internal IDs, and the projects' own tags, as collected."""
    found = {
        "cosmos-azeu-aip-shd-aif-dev": {
            "signal": "Cosmos DB request units per container",
            "units": units,
            "projects": projects,
        }
    }
    if tags is not None:
        found[PROJECTS_KEY] = {
            "signal": "Foundry projects and their tags",
            "projects": tags,
        }
    return found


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
    """The Cosmos DB row's three parts for `cost`, computed from the generated volumes as the report rounds them: the use
    cases' containers are charged; nothing is kept; the platform-shared project's agent storage (a project belongs to
    one use case, never platform-shared) and the orphaned project's await mapping."""
    total = units_of(*USE_CASE_OWNERS, "shared", "orphaned")
    measured = cost * units_of(*USE_CASE_OWNERS) / total
    return round(measured, 2), 0.0, round(cost - measured, 2)


def orphan_reason():
    return (
        f"agent storage named after Foundry project ID(s) {ORPHAN}, which match no project in the declared Foundry "
        "account(s)"
    )


def parts(rep, name="cosmos-azeu-aip-shd-aif-dev"):
    """A shared resource's three parts as the report shows them: charged by usage (its row's allocations), kept by the
    platform (its row's column) and awaiting mapping (the Awaiting mapping sheet)."""
    c = next(
        (r for r in rep["sharedChargeback"]["resources"] if r["resource"] == name), None
    )
    charged = round(sum(a["amount"] for a in c["allocations"]), 2) if c else 0.0
    waiting = round(
        sum(
            w["amount"]
            for w in rep["awaitingMapping"]["resources"]
            if w["resource"] == name
        ),
        2,
    )
    return charged, (c["keptByPlatform"] if c else 0.0), waiting


def awaiting(rep, name="cosmos-azeu-aip-shd-aif-dev"):
    return next(w for w in rep["awaitingMapping"]["resources"] if w["resource"] == name)


class Parts(unittest.TestCase):
    def assertParts(self, got, expected):
        """Each part within a cent: each column is rounded to the Summary's figure, so a part can move by one cent."""
        for g, e in zip(got, expected):
            self.assertAlmostEqual(g, e, delta=0.011)


class APlatformSharedProject(Parts):
    """The sample's shared project is tagged platform-shared, which a project never is: its agent storage awaits mapping
    and the project is called out, instead of being kept by the platform."""

    def setUp(self):
        self.rules = Rules.load(RULES)
        self.rep = build_report(rows(), self.rules, "2026-12", usage(REAL_UNITS))
        self.cosmos = next(
            r
            for r in self.rep["sharedChargeback"]["resources"]
            if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
        )

    def test_the_three_parts(self):
        self.assertParts(
            parts(self.rep), expected_parts()
        )  # charged, kept by the platform, awaiting mapping
        self.assertEqual(
            workbook.method_text(self.cosmos), "measured"
        )  # nothing kept beside the charged part

    def test_use_cases_pay_their_measured_share_only(self):
        s = {x["workloadid"]: x for x in self.rep["statement"]}
        total = units_of(*USE_CASE_OWNERS, "shared", "orphaned")
        self.assertAlmostEqual(
            s["acc"]["sharedShare"], 100 * units_of("acc") / total, delta=0.011
        )
        self.assertAlmostEqual(
            s["tst"]["sharedShare"], 100 * units_of("tst") / total, delta=0.011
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

    def test_the_orphan_and_the_platform_shared_project_await_mapping_and_the_project_is_called_out(
        self,
    ):
        waiting = awaiting(self.rep)
        shared_project = next(
            n for n, tags in TAGS.items() if tags["workloadid"] == "platform-shared"
        )
        self.assertIn(orphan_reason(), waiting["reason"])
        self.assertIn(
            f"agent storage of Foundry project(s) {shared_project}, which carry no use case's workloadid",
            waiting["reason"],
        )
        self.assertTrue(
            all(
                i["item"].startswith((ORPHAN, SHD)) or i["item"].startswith("and ")
                for i in waiting["items"]
            )
        )
        self.assertIn(
            "Tag each Foundry project with its use case's workloadid", waiting["fix"]
        )
        [called_out] = [
            f
            for f in self.rep["tagFindingTable"]
            if f["finding"].startswith("Foundry project without")
        ]
        self.assertEqual(
            [(r["resource"], r["found"]) for r in called_out["resources"]],
            [(shared_project, "platform-shared")],
        )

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


class OtherTargets(Parts):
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
        self.assertEqual(
            (s["acc"]["sharedShare"], s["tst"]["sharedShare"]), (75.0, 25.0)
        )  # 30/40 and 10/40 of 100
        self.assertEqual(
            rep["sharedChargeback"]["measuredPercent"], round(100 * 100 / 100.61, 2)
        )

    def test_tagging_the_project_with_its_use_case_charges_it_with_nothing_else_changed(
        self,
    ):
        """Once the project carries its use case's workloadid, its model cost and agent storage go to that use case."""
        shared_project = next(
            n for n, tags in TAGS.items() if tags["workloadid"] == "platform-shared"
        )
        before = build_report(rows(), self.rules, "2026-12", usage(REAL_UNITS))
        retagged = {**TAGS, shared_project: {"workloadid": "acc"}}
        after = build_report(
            rows(), self.rules, "2026-12", usage(REAL_UNITS, tags=retagged)
        )
        self.assertAlmostEqual(
            after["totals"]["awaitingMapping"],
            before["totals"]["awaitingMapping"]
            - 0.61
            - 100 * units_of("shared") / sum(REAL_UNITS.values()),
            delta=0.02,
        )
        self.assertFalse(
            [
                f
                for f in after["tagFindingTable"]
                if f["finding"].startswith("Foundry project without")
            ]
        )
        self.assertTrue(after["reconciles"])
        ws = openpyxl.load_workbook(
            io.BytesIO(workbook.build(after, "December 2026", True))
        )
        self.assertIn("Charged to acc", [c.value for c in ws["Shared chargeback"][4]])

    def test_a_project_that_isnt_listed_is_named_in_awaiting_mapping(self):
        projects = {**PROJECTS, ORPHAN.replace("-", ""): "proj-azeu-aip-old-dev"}
        rep = build_report(rows(), self.rules, "2026-12", usage(REAL_UNITS, projects))
        container = f"{ORPHAN}-thread-message-store"
        pct = round(100 * REAL_UNITS[container] / sum(REAL_UNITS.values()), 1)
        self.assertIn(
            {"item": f"{container} (project proj-azeu-aip-old-dev)", "percent": pct},
            awaiting(rep)["items"],
        )

    def test_without_the_project_list_project_containers_await_mapping(self):
        rep = build_report(
            rows(), self.rules, "2026-12", usage(REAL_UNITS, projects={})
        )
        measured = 100 * units_of(*USE_CASE_OWNERS) / sum(REAL_UNITS.values())
        self.assertParts(
            parts(rep), (round(measured, 2), 0.0, round(100 - measured, 2))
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
                        "tags": {"WorkloadId": " acc ", "agentid": "cae"},
                    }
                ]
            },
        }
        got = list_projects(
            "/subscriptions/s/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/AIF",
            lambda url: pages["p2" if url == "p2" else "p1"],
        )
        self.assertEqual(
            {info["internal"]: name for name, info in got.items()}, PROJECTS
        )
        self.assertEqual(
            got["proj-azeu-aip-acc-dev"]["tags"],
            {"workloadid": "acc", "agentid": "cae"},
        )  # its own tags
        self.assertEqual(got["proj-azeu-aip-shd-dev"]["tags"], {})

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

    def lister(self, account):
        return {
            name: {"internal": internal, "tags": dict(TAGS.get(name, {}))}
            for internal, name in PROJECTS.items()
        }

    def test_the_projects_and_their_tags_come_with_the_usage(self):
        usage_, notes = collect(
            self.settings(),
            "2026-12",
            self.metrics(),
            None,
            projects_lister=self.lister,
        )
        self.assertEqual(
            usage_["cosmos-x"]["projects"], PROJECTS
        )  # agent storage -> project
        self.assertEqual(
            usage_[PROJECTS_KEY]["projects"], {n: TAGS[n] for n in PROJECTS.values()}
        )  # project -> tags
        self.assertEqual(notes, [])

    def test_the_tags_are_read_even_without_cosmos_db_usage(self):
        settings = self.settings()
        settings.usage_cosmos_account_ids = []
        usage_, _ = collect(
            settings, "2026-12", self.metrics(), None, projects_lister=self.lister
        )
        self.assertIn(PROJECTS_KEY, usage_)

    def test_a_failed_lookup_is_a_short_note(self):
        def fail(account):
            raise PermissionError("(AuthorizationFailed) denied")

        with self.assertLogs("aip.finops.report", "WARNING"):
            usage_, notes = collect(
                self.settings(), "2026-12", self.metrics(), None, projects_lister=fail
            )
        self.assertEqual(usage_["cosmos-x"]["projects"], {})
        self.assertNotIn(
            PROJECTS_KEY, usage_
        )  # no tags: the report says they couldn't be read, blames no project
        self.assertIn(
            "Foundry projects of AIF-AZEU-AIP-SHD-DEV not read (access refused",
            notes[0],
        )
        self.assertNotIn("\n", notes[0])


class NamingConvention(Parts):
    """Keys as Azure Monitor now returns them: "<database>/<container>" (naming convention, README)."""

    def setUp(self):
        self.rules = Rules.load(RULES)
        self.rows = rows() + [
            row(20, "ca-azeu-aip-hrq-dev", workloadid="hrq", costcenter="CC-HR")
        ]

    def cosmos(self, units):
        rep = build_report(self.rows, self.rules, "2026-12", usage(units))
        return rep, next(
            (
                r
                for r in rep["sharedChargeback"]["resources"]
                if r["resource"] == "cosmos-azeu-aip-shd-aif-dev"
            ),
            None,
        )

    def test_the_real_account_with_database_names(self):
        rep, c = self.cosmos(DB_UNITS)
        self.assertParts(parts(rep), expected_parts())
        agents = {(a["workloadid"], a["agentid"]) for a in c["agentAllocations"]}
        self.assertEqual(
            agents, {("acc", a) for a in factories.use_cases()["acc"]}
        )  # explicit lines still win
        self.assertIn(orphan_reason(), awaiting(rep)["reason"])

    def test_each_pattern(self):
        units = {
            "aip-hrq/documents": 40,  # 3. dedicated database: any container name
            "aip-shared/acc-cache": 10,  # 4. shared database, use case prefix
            "aip-shared/hrq-search-history": 10,
            "aip-shared/shared-reference-data": 30,  # 5. shared by design: kept by the platform
            "aip-shared/app-logs": 10,
        }  # unknown prefix: awaits mapping
        rep, c = self.cosmos(units)
        alloc = {a["workloadid"]: a["amount"] for a in c["allocations"]}
        self.assertEqual(
            alloc, {"acc": 10.0, "hrq": 50.0}
        )  # measured only; tst pays nothing
        self.assertEqual(parts(rep), (60.0, 30.0, 10.0))
        self.assertEqual(
            awaiting(rep)["items"], [{"item": "aip-shared/app-logs", "percent": 10.0}]
        )
        self.assertTrue(rep["reconciles"])

    def test_unknown_use_cases_are_not_guessed(self):
        rep, _ = self.cosmos(
            {"aip-xyz/data": 10, "aip-shared/xyz-cache": 10}
        )  # xyz isn't a known use case
        self.assertEqual(parts(rep), (0.0, 0.0, 100.0))  # all of it awaits mapping

    def test_older_keys_without_a_database_still_work(self):
        rep, _ = self.cosmos({"acc-cae": 10, "hrq-documents": 10})
        self.assertEqual(parts(rep), (100.0, 0.0, 0.0))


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
        for mode in (
            "manual",
            "autoscale",
        ):  # one generated container of each billing mode
            key = next(k for k, (kind, _) in sorted(LAYOUT.items()) if kind == mode)
            rus = LAYOUT[key][1]
            expected = (
                rus * HOURS if mode == "manual" else rus // 10 * HOURS * 1.5
            )  # as set; 10% minimum at 1.5x
            self.assertEqual(w["/".join(key)], expected, key)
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
        got = parts(rep)
        self.assertAlmostEqual(
            got[0], cost * use_cases / total, delta=0.011
        )  # charged: ACC + TST
        self.assertEqual(got[1], 0.0)  # nothing kept
        self.assertAlmostEqual(
            got[2], cost * (shared + orphaned) / total, delta=0.011
        )  # the platform-shared project
        #                                                                         and the orphaned one await mapping
        agents = {
            (a["workloadid"], a["agentid"]): a["amount"] for a in c["agentAllocations"]
        }
        self.assertAlmostEqual(
            agents[("acc", "cae")],
            cost * hourly_weight(("aip-acc", "acc-cae")) / total,
            places=2,
        )
        self.assertIn(orphan_reason(), awaiting(rep)["reason"])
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
        note = next(
            w for w in rep["tagFindings"] if "more than one costcenter" in w
        )  # a tag finding
        self.assertIn(
            "CC-ACC (cosmos-azeu-aip-acc-aif-dev); dna (ca-azeu-aip-acc-cae-agt-dev, ca-azeu-aip-acc-trc-agt-dev)",
            note,
        )
        self.assertIn("a single value per use case", note)


class SearchWithoutUsage(unittest.TestCase):
    """AI Search with no usage recorded is kept by the platform, with the reason. (rules.json's sharedByDesign list,
    which split resources by the rule on purpose, is gone with the rule.)"""

    def test_no_usage_means_the_platform_keeps_it_with_the_reason(self):
        search = typed(10.5, SEARCH_ID, "microsoft.search/searchservices", **SHARED)
        rep = build_report(
            [rows()[0], rows()[1], search], Rules.load(RULES), "2026-12", {}
        )
        [r] = rep["sharedChargeback"]["resources"]
        self.assertEqual(
            (r["method"], r["allocations"], r["keptByPlatform"]),
            ("kept by the platform", [], 10.5),
        )
        self.assertIn("AI Search usage couldn't be read this month", r["keptReason"])

    def test_the_rules_file_has_no_shared_by_design_list(self):
        import json

        self.assertNotIn(
            "sharedByDesign", json.loads(RULES.read_text(encoding="utf-8"))
        )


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

    def test_unreadable_sizes_and_no_logs_the_platform_keeps_it_with_a_note(self):
        def unreachable(service):
            raise ConnectionError("timed out")

        with self.assertLogs("aip.finops.report", "WARNING"):
            u, notes = collect(
                self.settings(), "2026-12", None, None, index_reader=unreachable
            )
        self.assertNotIn("srch-azeu-aip-shd-aif-dev", u)
        self.assertIn("kept by the platform.", notes[0])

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
        self.assertEqual(
            parts(rep, "srch-azeu-aip-shd-aif-dev"), (8.4, 0.0, 2.1)
        )  # 80% named, 20% not
        waiting = awaiting(rep, "srch-azeu-aip-shd-aif-dev")
        self.assertEqual(
            waiting["items"],
            [
                {"item": "ks-file-52-index", "percent": 15.0},
                {"item": "ks-file-166-index", "percent": 5.0},
            ],
        )
        self.assertIn("tagging standard, section 5.2", waiting["fix"])
        self.assertTrue(rep["reconciles"])

    def test_no_named_index_means_all_of_it_awaits_mapping(self):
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
        self.assertEqual(
            parts(rep, "srch-azeu-aip-shd-aif-dev"), (0.0, 0.0, 10.5)
        )  # charged to no one
        self.assertEqual(
            awaiting(rep, "srch-azeu-aip-shd-aif-dev")["items"],
            [
                {"item": "ks-file-52-index", "percent": 75.0},
                {"item": "ks-file-796-index", "percent": 25.0},
            ],
        )


if __name__ == "__main__":
    unittest.main()
