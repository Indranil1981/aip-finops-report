"""Shared cost is charged by measured usage only: each consumer pays its share of what it uses, and nothing for what it
doesn't. Private endpoints follow the resource they serve; the Container Apps load balancer follows the apps; what
can't be measured is kept by the platform, with the reason; usage that can't be attributed awaits mapping."""

import io
import re
import unittest
import zipfile

import _paths  # noqa: F401
from chargeback.config import PROJECTS_KEY, Rules
from chargeback.engine import (
    DEFAULT_KEPT_REASON,
    FIXES,
    KEPT_REASONS,
    build_report,
    statement_csv,
)
from chargeback.focus import CostRow
from report import mailer, workbook
from report.service import _service_attention

FULL = {
    "platform": "aip",
    "environment": "dev",
    "owner": "x@infineum.com",
    "criticality": "low",
    "dataclassification": "confidential",
    "supportgroup": "dna",
    "lifecyclestatus": "build",
    "costcenter": "dna",
}


def res(cost, name, rtype="type", rg="RG-AZEU-AIP-SHD-DEV", rid=None, **tags):
    return CostRow(
        "2026-12",
        cost,
        "GBP",
        "sub",
        rid or f"/r/{name}",
        name,
        rtype,
        "svc",
        rg,
        "Usage",
        dict(FULL, service=tags.pop("service", "app-runtime"), **tags),
    )


def shared(cost, name, rtype="type", rg="RG-AZEU-AIP-SHD-DEV", rid=None, **tags):
    return res(
        cost,
        name,
        rtype,
        rg,
        rid,
        workloadid="platform-shared",
        chargebackmodel="shared-consumption",
        sharedresource="true",
        **tags,
    )


def rows_of(rep):
    return {r["resource"]: r for r in rep["sharedChargeback"]["resources"]}


def alloc(row):
    return {a["workloadid"]: a["amount"] for a in row["allocations"]}


SEARCH, STORAGE, FOUNDRY = (
    "microsoft.search/searchservices",
    "microsoft.storage/storageaccounts",
    "microsoft.cognitiveservices/accounts",
)


class PrivateEndpointsFollowTheirResource(unittest.TestCase):
    def report(self, extra=(), usage=None):
        rows = [
            res(30, "ca-acc", workloadid="acc"),
            res(10, "ca-uc2", workloadid="uc2"),
            shared(8, "srch-x", SEARCH),
            shared(4, "stshared", STORAGE),
            *extra,
        ]
        return build_report(
            rows,
            Rules(),
            "2026-12",
            usage
            if usage is not None
            else {
                "srch-x": {
                    "signal": "queries per index",
                    "units": {"acc-docs": 3, "uc2-docs": 1},
                }
            },
        )

    def test_a_search_endpoint_splits_like_the_search_service(self):
        rep = self.report(
            [shared(2, "pe-srch-x", "microsoft.network/privateendpoints")]
        )
        pe = rows_of(rep)["pe-srch-x"]
        self.assertEqual(
            (pe["method"], alloc(pe)), ("follows srch-x", {"acc": 1.5, "uc2": 0.5})
        )  # 3 : 1, like srch-x
        self.assertIn("the endpoint exists only to reach it", pe["signal"])

    def test_a_storage_endpoint_is_kept_like_its_storage(self):
        rep = self.report(
            [shared(1, "pe-stshared-blob", "microsoft.network/privateendpoints")]
        )
        pe = rows_of(rep)["pe-stshared-blob"]  # the -blob subresource is recognised
        self.assertEqual(
            (pe["method"], alloc(pe), pe["keptByPlatform"]),
            ("follows stshared", {}, 1.0),
        )

    def test_an_endpoint_whose_name_points_nowhere_awaits_mapping(self):
        rep = self.report(
            [shared(1, "pe-nothing-here", "microsoft.network/privateendpoints")]
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            (waiting["resource"], waiting["amount"]), ("pe-nothing-here", 1.0)
        )
        self.assertEqual(waiting["fix"], FIXES["microsoft.network/privateendpoints"])

    def test_a_foundry_endpoint_follows_foundrys_project_usage(self):
        def model(cost, project=None):
            extra = {"project": project} if project else {}
            return shared(cost, "aif-x", FOUNDRY, service="model-hosting", **extra)

        tags = {
            "proj-acc": {"workloadid": "acc"},
            "proj-uc2": {"workloadid": "uc2"},
        }  # each project's own tags
        rows = [
            res(30, "ca-acc", workloadid="acc"),
            res(10, "ca-uc2", workloadid="uc2"),
            model(30, "proj-acc"),
            model(10, "proj-uc2"),
            model(10),  # 10 with no project: kept
            shared(5, "pe-aif-x", "microsoft.network/privateendpoints"),
        ]
        usage = {
            PROJECTS_KEY: {
                "signal": "Foundry projects and their tags",
                "projects": tags,
            }
        }
        pe = rows_of(build_report(rows, Rules(), "2026-12", usage))["pe-aif-x"]
        self.assertEqual(
            (alloc(pe), pe["keptByPlatform"]), ({"acc": 3.0, "uc2": 1.0}, 1.0)
        )  # 30 : 10 : 10


class TheLoadBalancerFollowsTheApps(unittest.TestCase):
    def test_split_by_the_apps_usage_and_the_platforms_share_is_kept(self):
        rows = [
            res(60, "ca-acc", "microsoft.app/containerapps", workloadid="acc"),
            res(20, "ca-uc2", "microsoft.app/containerapps", workloadid="uc2"),
            shared(
                20, "ca-shd-mcp", "microsoft.app/containerapps"
            ),  # the platform's own app
            res(5, "func-finops", workloadid="finops"),  # FinOps runs no container apps
            shared(
                10,
                "capp-svc-lb",
                "microsoft.network/loadbalancers",
                rg="me_aca-x_rg-x_westeurope",
            ),
        ]
        rep = build_report(rows, Rules(), "2026-12", {})
        lb = rows_of(rep)["capp-svc-lb"]
        self.assertEqual(
            (lb["method"], alloc(lb), lb["keptByPlatform"]),
            ("follows the apps", {"acc": 6.0, "uc2": 2.0}, 2.0),
        )
        shares = {s["workloadid"]: s["sharedShare"] for s in rep["statement"]}
        self.assertEqual(shares["finops"], 0.0)  # it uses none of it: it pays nothing
        self.assertEqual(
            rows_of(rep)["ca-shd-mcp"]["keptReason"],
            KEPT_REASONS["microsoft.app/containerapps"],
        )

    def test_a_load_balancer_outside_a_managed_environment_is_just_kept(self):
        rows = [
            res(60, "ca-acc", "microsoft.app/containerapps", workloadid="acc"),
            shared(10, "lb-other", "microsoft.network/loadbalancers"),
        ]
        lb = rows_of(build_report(rows, Rules(), "2026-12", {}))["lb-other"]
        self.assertEqual(
            (lb["method"], lb["keptReason"]),
            ("kept by the platform", DEFAULT_KEPT_REASON),
        )


class KeptWithTheReason(unittest.TestCase):
    def test_each_type_says_why(self):
        types = {
            "cr-x": "microsoft.containerregistry/registries",
            "kv-x": "microsoft.keyvault/vaults",
            "st-x": STORAGE,
            "other-x": "microsoft.web/sites",
            "srch-x": SEARCH,
        }
        rep = build_report(
            [res(10, "ca-acc", workloadid="acc")]
            + [shared(1, n, t) for n, t in types.items()],
            Rules(),
            "2026-12",
            {},
        )
        reasons = {n: r["keptReason"] for n, r in rows_of(rep).items()}
        for name in ("cr-x", "kv-x", "st-x"):
            self.assertEqual(reasons[name], KEPT_REASONS[types[name]])
        self.assertEqual(reasons["other-x"], DEFAULT_KEPT_REASON)
        self.assertIn("AI Search usage couldn't be read this month", reasons["srch-x"])
        self.assertEqual(rep["totals"]["keptByPlatform"], 5.0)
        self.assertEqual(
            {s["workloadid"]: s["sharedShare"] for s in rep["statement"]}, {"acc": 0.0}
        )

    def test_foundry_usage_without_a_project_is_kept_and_a_platform_shared_project_awaits_mapping(
        self,
    ):
        """Foundry records no project for Marketplace and other partner models: the platform keeps that, with the reason. A
        project always belongs to one use case, so one tagged platform-shared isn't kept: it awaits mapping."""
        usage = {
            PROJECTS_KEY: {
                "signal": "Foundry projects and their tags",
                "projects": {"proj-shd": {"workloadid": "platform-shared"}},
            }
        }
        rows = [
            res(10, "ca-acc", workloadid="acc"),
            shared(3, "aif-x", FOUNDRY, project="proj-shd"),
            shared(2, "aif-x", FOUNDRY),
        ]
        rep = build_report(rows, Rules(), "2026-12", usage)
        row = rows_of(rep)["aif-x"]
        self.assertEqual(row["keptByPlatform"], 2.0)
        self.assertIn("Foundry records no project for this usage", row["keptReason"])
        self.assertNotIn("by design", row["keptReason"])
        self.assertEqual(rep["totals"]["awaitingMapping"], 3.0)


class EachConsumerPaysItsOwnLogs(unittest.TestCase):
    def test_a_source_resources_own_tag_decides(self):
        ids = {
            w: f"/subscriptions/s/resourcegroups/rg/providers/microsoft.web/sites/{w}-app"
            for w in ("acc", "finops", "shd")
        }
        rows = [
            res(10, "acc-app", rid=ids["acc"], workloadid="acc"),
            res(10, "finops-app", rid=ids["finops"], workloadid="finops"),
            res(
                1,
                "shd-app",
                rid=ids["shd"],
                workloadid="platform-shared",
                chargebackmodel="platform-baseline",
                sharedresource="true",
            ),
            shared(
                10,
                "law-x",
                "microsoft.operationalinsights/workspaces",
                service="observability",
            ),
        ]
        usage = {
            "law-x": {
                "signal": "billable data per source resource",
                "units": {
                    ids["acc"]: 50,
                    ids["finops"]: 20,
                    ids["shd"]: 20,
                    "/subscriptions/s/gone": 10,
                },
            }
        }
        rep = build_report(rows, Rules(), "2026-12", usage)
        law = rows_of(rep)["law-x"]
        self.assertEqual(
            (alloc(law), law["keptByPlatform"]), ({"acc": 5.0, "finops": 2.0}, 2.0)
        )  # each its own logs
        self.assertEqual(
            workbook.method_text(law),
            "charged by usage 77.8%, kept by the platform 22.2%",
        )
        [waiting] = rep["awaitingMapping"]["resources"]
        self.assertEqual(
            (waiting["amount"], waiting["items"]),
            (1.0, [{"item": "/subscriptions/s/gone", "percent": 10.0}]),
        )
        self.assertEqual(
            waiting["fix"], FIXES["microsoft.operationalinsights/workspaces"]
        )


class AttentionForTheEmail(unittest.TestCase):
    def report(self, unmatched):
        rows = [res(100, "ca-acc", workloadid="acc"), shared(10, "cosmos-x")]
        usage = {
            "cosmos-x": {
                "signal": "s",
                "units": {"acc-data": 100 - unmatched, "misc": unmatched},
            }
        }
        return build_report(rows, Rules(), "2026-12", usage)

    def test_awaiting_mapping_from_two_percent_of_the_total(self):
        rep = self.report(unmatched=30)  # 3.00 of 110: 2.7%
        [item] = rep["attention"]
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            item["text"],
            "3.00 (3% of the total) isn't assigned to a use case yet, because some usage "
            "can't be matched to one.",
        )
        self.assertEqual(
            self.report(unmatched=10)["attention"], []
        )  # 1.00 of 110: below 2%

    def test_the_service_adds_unread_usage_once_and_cost_without_an_environment(self):
        notes = [
            "Log Analytics usage not collected (x); the platform keeps its cost this month.",
            "AI Search (srch) index sizes not read (y); kept by the platform.",
            "something else",
        ]
        items = _service_attention(notes, {"exportTotal": 100.0, "noEnvironment": 5.0})
        self.assertEqual([i["severity"] for i in items], ["critical", "high"])
        self.assertEqual(
            items[0]["text"],
            "Some usage couldn't be measured this month, so the platform holds that cost for now.",
        )
        self.assertEqual(
            items[1]["text"],
            "5.00 (5% of the subscription's cost) has no environment, so it isn't charged to anyone.",
        )
        self.assertEqual(
            _service_attention([], {"exportTotal": 100.0, "noEnvironment": 1.0}), []
        )


class StatementLinesAndSheets(unittest.TestCase):
    def report(self):
        rows = [
            res(50, "ca-acc", workloadid="acc"),
            shared(10, "cosmos-x"),
            shared(4, "kv-x", "microsoft.keyvault/vaults"),
        ]
        usage = {
            "cosmos-x": {
                "signal": "s",
                "units": {"acc-data": 60, "ks-file-1-index": 40},
            }
        }
        return build_report(rows, Rules(), "2026-12", usage)

    def test_the_csv_has_the_new_lines(self):
        csv = statement_csv(self.report())
        self.assertIn("2026-12,kept-by-platform,,4.0,,4.0", csv)
        self.assertIn("2026-12,awaiting-mapping,,4.0,,4.0", csv)
        self.assertNotIn("unallocated", csv)

    def test_the_awaiting_mapping_sheet_adds_up_to_its_summary_line(self):
        import openpyxl

        rep = self.report()
        book = openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", True))
        )
        ws = book["Awaiting mapping"]
        self.assertEqual(
            [ws.cell(4, c).value for c in range(1, 7)],
            [
                "Resource",
                "Service",
                "Amount",
                "Usage items (share of the resource's usage)",
                "Reason",
                "Fix",
            ],
        )
        self.assertEqual(
            (ws.cell(5, 1).value, ws.cell(5, 3).value, ws.cell(5, 4).value),
            ("cosmos-x", 4.0, "ks-file-1-index 40%"),
        )
        summary = book["Summary"]
        line = next(
            r
            for r in range(1, 40)
            if summary.cell(r, 1).value
            == "Awaiting mapping (see the Awaiting mapping sheet)"
        )
        self.assertEqual(summary.cell(line, 3).value, 4.0)
        shared_sheet = book["Shared chargeback"]
        self.assertIn(
            "A further 4.00 awaits mapping and isn't charged",
            shared_sheet.cell(2, 1).value,
        )

    def test_nothing_awaiting_says_so(self):
        import openpyxl

        rep = build_report(
            [res(50, "ca-acc", workloadid="acc")], Rules(), "2026-12", {}
        )
        ws = openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", True))
        )["Awaiting mapping"]
        self.assertEqual(ws.cell(4, 1).value, "Nothing awaits mapping this month.")

    def test_the_notes_chart_uses_the_emails_colours(self):
        rep = self.report()
        content = workbook.build(rep, "December 2026", True)
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            charts = [
                z.read(n).decode()
                for n in z.namelist()
                if n.startswith("xl/charts/chart")
            ]
        notes_chart = next(c for c in charts if "Where the cost went" in c)
        colours = re.findall(r'<a:srgbClr val="([0-9A-Fa-f]{6})"', notes_chart)
        expected = [
            mailer.COLOURS[label].lstrip("#").upper()
            for label, _ in mailer.cost_split(rep)
        ]
        self.assertEqual([c.upper() for c in colours[: len(expected)]], expected)


if __name__ == "__main__":
    unittest.main()
