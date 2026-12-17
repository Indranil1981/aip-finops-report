"""The Resources sheet: every resource of the report, from the export, with its readable resource type and service,
where its cost went, and its resource ID. Each column adds up to the Summary, the total to this report. Exports are
generated; each resource's expected cost is computed here from the generated rows."""

import io
import random
import tempfile
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path

import openpyxl
from test_export_evidence import extra_rows, write_part

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
import recalc
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service

PERIOD = "2026-12"
RULES = Rules.load(Settings.rules_path)


COLUMNS = [
    "Resource",
    "Part",
    "Resource type",
    "Service",
    "Resource group",
    "Subscription",
    "workloadid tag",
    "Charged to",
    "Also on",
    "Charged to use cases",
    "Kept by the platform",
    "Awaiting mapping",
    "Unattributed",
    "Total",
    "First day with cost",
    "Last day with cost",
    "Resource ID",
]


def sheet(book):
    """({resource: {column: value}} with a resource's part rows added together, the Total row's amounts, the checks)."""
    ws = book["Resources"]
    top = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Resource")
    assert [ws.cell(top, c).value for c in range(1, 18)] == COLUMNS
    rows, r = {}, top + 1
    while ws.cell(r, 1).value not in (None, "Total"):
        row = dict(zip(COLUMNS, (ws.cell(r, c).value for c in range(1, 18))))
        acc = rows.setdefault(row["Resource"], {**row, "Total": 0.0, "parts": []})
        acc["Total"] = round(acc["Total"] + (row["Total"] or 0), 2)
        acc["parts"].append(row["Part"])
        r += 1
    totals = [ws.cell(r, c).value for c in range(10, 15)]
    checks = [
        ws.cell(x, 10).value
        for x in range(r + 1, ws.max_row + 1)
        if str(ws.cell(x, 1).value or "").startswith("Check")
    ]
    return rows, totals, checks


class TheResourcesSheet(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1221)
        self.days = self.rng.randint(3, 16)
        self.tmp = Path(tempfile.mkdtemp())
        first = factories.write(self.tmp, PERIOD, self.days, second_use_case=True)
        folder = next(p.parent for p in self.tmp.rglob("manifest.json"))
        self.extra, _ = extra_rows(
            self.rng, self.days
        )  # QA, PROD, staging, no environment
        factories.write_manifest(
            folder,
            self.tmp,
            [first, write_part(folder, "part_0_0002.csv.gz", self.extra)],
        )

    def generate(self, env):
        return service.generate(
            LocalStore(str(self.tmp)),
            Settings(exports_prefix="aip", report_environment=env),
            RULES,
            PERIOD,
            today=date(2026, 12, 31),
            usage=factories.demo_usage(True),
        )

    def expected(self, env):
        """Each resource's cost in the export for that environment, by name (the DEV sample, or the extra rows)."""
        out = defaultdict(float)
        if env == "dev":
            for name, _, _, _, _, daily in factories.resources(True):
                out[name] += self.days * round(daily, 2)
        else:
            rg = {"qa": "RG-AZEU-AIP-ACC-QA", "prod": "RG-AZEU-AIP-ACC-PROD"}[env]
            for r in self.extra:
                if r["x_ResourceGroupName"] == rg:
                    out[r["ResourceName"]] += float(r["EffectiveCost"])
        return out

    def test_every_resource_of_each_environment_with_its_cost(self):
        for env in ("dev", "qa", "prod"):
            with self.subTest(env=env):
                rows, _, _ = sheet(
                    openpyxl.load_workbook(
                        io.BytesIO(self.generate(env).content), data_only=True
                    )
                )
                want = self.expected(env)
                self.assertEqual(set(rows), set(want))  # every resource, and only these
                for name, cost in want.items():
                    self.assertAlmostEqual(
                        rows[name]["Total"], round(cost, 2), delta=0.01, msg=name
                    )

    def test_what_each_resource_is_and_where_to_find_it(self):
        rows, _, _ = sheet(
            openpyxl.load_workbook(
                io.BytesIO(self.generate("dev").content), data_only=True
            )
        )
        for name, _, rtype, svc, _, _ in factories.resources(True):
            row = rows[name]
            self.assertEqual(
                row["Resource type"], factories.display_name(rtype)
            )  # the export's readable type
            self.assertEqual(row["Service"], svc)
            self.assertTrue(
                row["Resource ID"].startswith("/subscriptions/")
                and row["Resource ID"].endswith(name)
            )

    def test_an_agent_is_named_only_for_one_agents_cost(self):
        """The ACC project's calls come from two agents (trc and cae): its row names the use case, not one agent; a
        Cosmos DB container used by one agent names it."""
        rows = [r for r in self.generate("dev").report["resources"]]
        acc_project = next(r for r in rows if r["part"] == "proj-azeu-aip-acc-dev")
        self.assertEqual(acc_project["chargedTo"], "acc")
        container = next(r for r in rows if r["part"] == "trc-telemetry")
        self.assertEqual(container["chargedTo"], "acc (agent trc)")

    def test_first_and_last_cost_days_and_a_resource_that_stopped_costing(self):
        """A resource with cost only on the first days of the month (deleted, say) shows its last cost day, highlighted;
        one with cost every day shows the report's last day."""
        stop = self.rng.randint(1, self.days - 1)
        base = next(iter(factories.rows(PERIOD, 1)))
        gone = [
            {
                **base,
                "ChargePeriodStart": f"{PERIOD}-{d:02d}T00:00:00Z",
                "ResourceName": "res-deleted-later",
                "ResourceId": "/subscriptions/s/resourceGroups/RG-AZEU-AIP-SHD-DEV/providers/x/y/res-deleted-later",
                "x_ResourceGroupName": "RG-AZEU-AIP-SHD-DEV",
                "EffectiveCost": "3.00",
                "BilledCost": "3.00",
            }
            for d in range(1, stop + 1)
        ]
        folder = next(p.parent for p in self.tmp.rglob("manifest.json"))
        files = sorted(folder.glob("part_*.csv.gz")) + [
            write_part(folder, "part_0_0003.csv.gz", gone)
        ]
        factories.write_manifest(folder, self.tmp, files)
        res = self.generate("dev")
        found = {r["resource"]: r for r in res.report["resources"]}
        self.assertEqual(
            (
                found["res-deleted-later"]["firstDay"],
                found["res-deleted-later"]["lastDay"],
            ),
            (f"{PERIOD}-01", f"{PERIOD}-{stop:02d}"),
        )
        self.assertEqual(
            found["ACA-AZEU-AIP-SHD-DEV"]["lastDay"], f"{PERIOD}-{self.days:02d}"
        )
        ws = openpyxl.load_workbook(io.BytesIO(res.content))["Resources"]
        top = next(
            r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Resource"
        )
        row = next(
            r
            for r in range(top, ws.max_row + 1)
            if ws.cell(r, 1).value == "res-deleted-later"
        )
        self.assertNotEqual(
            ws.cell(row, 16).font.color, ws.cell(row, 15).font.color
        )  # the last day stands out

    def test_columns_add_up_to_the_summary_and_the_total_to_this_report(self):
        for env in ("dev", ""):
            with self.subTest(env=env or "all"):
                res = self.generate(env)
                t = res.report["totals"]
                _, totals, checks = sheet(
                    openpyxl.load_workbook(io.BytesIO(res.content), data_only=True)
                )
                self.assertEqual(
                    totals,
                    [
                        t["chargedToUseCases"],
                        round(t["platformBaseline"] + t["keptByPlatform"], 2),
                        t["awaitingMapping"],
                        t["unattributed"],
                        t["total"],
                    ],
                )
                self.assertEqual(
                    checks, ["Yes"] * 4
                )  # columns, total, Shared chargeback rows, Foundry rows

    def test_libreoffice_recalculates_the_same(self):
        if not recalc.AVAILABLE:
            self.skipTest("LibreOffice not installed")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "r.xlsx")
            path.write_bytes(self.generate("dev").content)
            shown = sheet(openpyxl.load_workbook(path, data_only=True))
            copy, errors = recalc.recalculate(path, Path(tmp, "recalculated"))
            self.assertEqual(errors, [])
            self.assertEqual(sheet(openpyxl.load_workbook(copy, data_only=True)), shown)


if __name__ == "__main__":
    unittest.main()
