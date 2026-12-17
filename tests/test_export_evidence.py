"""The Export check sheet: the evidence for the export total. Each file of the run (rows read, rows in the manifest,
totals) and each day of the month by environment add up, by formula, to the Summary's reconciliation; the environment
of this report is named. Exports are generated; the expected figures are computed here from the generated rows."""

import csv
import gzip
import io
import json
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
import recalc
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service

PERIOD = "2026-12"
RULES = Rules.load(Settings.rules_path)


def section(ws, header_first_cell: str) -> tuple[list, dict]:
    """(rows of the table whose header starts with that cell, {check label: result}) on the Export check sheet."""
    top = next(
        r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == header_first_cell
    )
    rows, r = [], top + 1
    while ws.cell(r, 1).value not in (None, "Total"):
        rows.append([ws.cell(r, c).value for c in range(1, 7)])
        r += 1
    checks = {
        ws.cell(x, 1).value: ws.cell(x, 6).value
        for x in range(r, ws.max_row + 1)
        if str(ws.cell(x, 1).value or "").startswith("Check")
    }
    return rows, checks


def extra_rows(rng, days):
    """QA, PROD, an unknown environment value and a resource with no environment, on each day: generated."""
    base = next(iter(factories.rows(PERIOD, 1)))
    out, expected = [], {"qa": 0.0, "prod": 0.0, "": 0.0}
    for d in range(1, days + 1):
        for env, rg, tags in (
            ("qa", "RG-AZEU-AIP-ACC-QA", {}),
            ("prod", "RG-AZEU-AIP-ACC-PROD", {}),
            ("", "rg-shared", {"environment": "staging"}),
            ("", "", {}),
        ):
            cost = round(rng.uniform(0.5, 20), 2)
            out.append(
                {
                    **base,
                    "ChargePeriodStart": f"{PERIOD}-{d:02d}T00:00:00Z",
                    "EffectiveCost": f"{cost:.2f}",
                    "BilledCost": f"{cost:.2f}",
                    "x_ResourceGroupName": rg,
                    "ResourceName": f"x-{env or 'none'}-{len(out)}",
                    "ResourceId": f"/r/x-{len(out)}",
                    "Tags": json.dumps(tags),
                }
            )
            expected[env] += cost
    return out, expected


def write_part(folder: Path, name: str, records: list) -> Path:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=factories.COLUMNS)
    w.writeheader()
    for r in records:
        w.writerow({k: r.get(k, "") for k in factories.COLUMNS})
    path = folder / name
    path.write_bytes(gzip.compress(buf.getvalue().encode("utf-8")))
    return path


class TheEvidence(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(1219)
        self.days = self.rng.randint(3, 10)
        self.tmp = Path(tempfile.mkdtemp())
        self.first = factories.write(self.tmp, PERIOD, self.days)
        self.folder = next(p.parent for p in self.tmp.rglob("manifest.json"))
        self.extra, self.expected_env = extra_rows(self.rng, self.days)
        self.second = write_part(
            self.folder, "part_0_0002.csv.gz", self.extra
        )  # a run in two files
        factories.write_manifest(self.folder, self.tmp, [self.first, self.second])

    def generate(self, env):
        return service.generate(
            LocalStore(str(self.tmp)),
            Settings(exports_prefix="aip", report_environment=env),
            RULES,
            PERIOD,
            today=date(2026, 12, 31),
            usage=factories.projects_usage(False),
        )

    def test_each_file_with_its_rows_and_totals(self):
        res = self.generate("dev")
        files, checks = section(
            openpyxl.load_workbook(io.BytesIO(res.content), data_only=True)[
                "Export check"
            ],
            "File",
        )
        by_name = {f[0]: f for f in files}
        dev_rows = self.days * len(factories.resources())
        self.assertEqual(
            (by_name["part_0_0001.csv.gz"][2], by_name["part_0_0001.csv.gz"][3]),
            (dev_rows, dev_rows),
        )
        self.assertEqual(
            (by_name["part_0_0002.csv.gz"][2], by_name["part_0_0002.csv.gz"][3]),
            (len(self.extra), len(self.extra)),
        )
        self.assertAlmostEqual(
            by_name["part_0_0001.csv.gz"][4],
            factories.expected_total(self.days),
            places=2,
        )
        self.assertAlmostEqual(
            by_name["part_0_0002.csv.gz"][4],
            round(sum(self.expected_env.values()), 2),
            places=2,
        )
        self.assertEqual(
            checks["Check: the files' total is the Summary's export file total"], "Yes"
        )

    def test_each_day_by_environment_names_this_report_and_adds_up(self):
        for env in ("dev", "qa", ""):
            with self.subTest(env=env or "all"):
                res = self.generate(env)
                ws = openpyxl.load_workbook(io.BytesIO(res.content), data_only=True)[
                    "Export check"
                ]
                heading = next(
                    ws.cell(r, 1).value
                    for r in range(1, ws.max_row + 1)
                    if str(ws.cell(r, 1).value or "").startswith(
                        "Each day of the month"
                    )
                )
                self.assertEqual(
                    heading.endswith(f"(this report: {env.upper()})"), bool(env)
                )
                days, checks = section(ws, "Day")
                self.assertEqual(len(days), self.days)
                for d in days:
                    self.assertAlmostEqual(
                        d[1], sum(d[2:6]), places=2
                    )  # every = DEV+QA+PROD+other
                every, dev, qa, prod, other = (
                    round(sum(d[c] for d in days), 2) for c in range(1, 6)
                )
                self.assertAlmostEqual(
                    dev, factories.expected_total(self.days), places=2
                )
                self.assertAlmostEqual(qa, round(self.expected_env["qa"], 2), places=2)
                self.assertAlmostEqual(
                    prod, round(self.expected_env["prod"], 2), places=2
                )
                self.assertAlmostEqual(
                    other, round(self.expected_env[""], 2), places=2
                )  # staging and none
                self.assertAlmostEqual(
                    every,
                    round(
                        factories.expected_total(self.days)
                        + sum(self.expected_env.values()),
                        2,
                    ),
                    places=2,
                )
                self.assertTrue(
                    checks and all(v == "Yes" for v in checks.values()), checks
                )

    def test_each_reconciliation_line_is_one_column_of_the_days(self):
        """The Summary's reconciliation and the Export check group the money the same way: each 'less' line and the
        report line equal one column total of the days by environment."""
        from test_reconciliation import table

        for env in ("dev", "qa"):
            with self.subTest(env=env):
                book = openpyxl.load_workbook(
                    io.BytesIO(self.generate(env).content), data_only=True
                )
                recon = table(book["Summary"])
                days, _ = section(book["Export check"], "Day")
                columns = dict(
                    zip(
                        ["Every environment", "DEV", "QA", "PROD", "Other or none"],
                        (round(sum(d[c] for d in days), 2) for c in range(1, 6)),
                    )
                )
                self.assertEqual(
                    recon["The month in the export"], columns["Every environment"]
                )
                self.assertEqual(
                    recon[f"This report: {env.upper()}"], columns[env.upper()]
                )
                for label in ("DEV", "QA", "PROD"):
                    if label != env.upper():
                        self.assertEqual(recon[f"less: {label}"], columns[label], label)
                other = next(k for k in recon if k.startswith("less: other or none ("))
                self.assertIn("STAGING", other)  # the unknown value is named
                self.assertEqual(recon[other], columns["Other or none"])

    def test_dev_qa_and_prod_each_have_their_own_report_from_one_export(self):
        totals, reports = {}, {}
        for env in ("dev", "qa", "prod", ""):
            reports[env] = self.generate(env).report
            totals[env] = reports[env]["totals"]["total"]
        self.assertAlmostEqual(
            totals["dev"], factories.expected_total(self.days), places=2
        )
        self.assertAlmostEqual(
            totals["qa"], round(self.expected_env["qa"], 2), places=2
        )
        self.assertAlmostEqual(
            totals["prod"], round(self.expected_env["prod"], 2), places=2
        )
        other = round(self.expected_env[""], 2)  # staging and no environment
        self.assertAlmostEqual(
            totals["dev"] + totals["qa"] + totals["prod"] + other, totals[""], places=2
        )
        self.assertEqual(
            len({totals["dev"], totals["qa"], totals["prod"]}), 3
        )  # three different reports

    def test_every_calendar_day_is_listed_even_without_cost(self):
        """A closed month lists all its days (28 to 31); a day with no cost in the export shows 0.00. Month to date
        lists the 1st to the last day the export holds."""
        import calendar

        for period, n in (
            ("2027-02", 28),
            ("2028-02", 29),
            ("2026-11", 30),
            ("2026-12", 31),
        ):
            with self.subTest(period=period), tempfile.TemporaryDirectory() as tmp:
                gap = self.rng.randint(2, n - 1)  # a day with no cost at all
                kept = [
                    r
                    for r in factories.rows(period, n)
                    if int(r["ChargePeriodStart"][8:10]) != gap
                ]
                folder = Path(
                    tmp,
                    "aip",
                    "aip-focus-daily",
                    f"{period.replace('-', '')}01-{period.replace('-', '')}{n}",
                    "run-1",
                )
                folder.mkdir(parents=True)
                factories.write_manifest(
                    folder, Path(tmp), [write_part(folder, "part_0_0001.csv.gz", kept)]
                )
                y, m = map(int, period.split("-"))
                rep = service.generate(
                    LocalStore(tmp),
                    Settings(exports_prefix="aip"),
                    RULES,
                    period,
                    today=date(y + (m == 12), m % 12 + 1, 3),
                    usage=factories.projects_usage(False),
                ).report
                days = rep["exportCheck"]["dailyByEnvironment"]
                self.assertEqual(len(days), calendar.monthrange(y, m)[1])
                empty = next(d for d in days if d["day"] == f"{period}-{gap:02d}")
                self.assertEqual(sum(empty["environments"].values()), 0)
        to_date = self.generate("dev").report["exportCheck"]["dailyByEnvironment"]
        self.assertEqual(
            [d["day"] for d in to_date],
            [f"{PERIOD}-{d:02d}" for d in range(1, self.days + 1)],
        )

    def test_libreoffice_recalculates_the_checks_to_yes(self):
        if not recalc.AVAILABLE:
            self.skipTest("LibreOffice not installed")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "r.xlsx")
            path.write_bytes(self.generate("dev").content)
            copy, errors = recalc.recalculate(path, Path(tmp, "recalculated"))
            self.assertEqual(errors, [])
            ws = openpyxl.load_workbook(copy, data_only=True)["Export check"]
            results = [
                ws.cell(r, 6).value
                for r in range(1, ws.max_row + 1)
                if str(ws.cell(r, 1).value or "").startswith("Check")
            ]
            self.assertEqual(
                results, ["Yes"] * 4
            )  # files, subscriptions, every environment, this report

    def test_a_file_listed_but_not_found_is_shown_with_nothing_read(self):
        self.second.unlink()
        files, _ = section(
            openpyxl.load_workbook(
                io.BytesIO(self.generate("dev").content), data_only=True
            )["Export check"],
            "File",
        )
        missing = next(f for f in files if f[0] == "part_0_0002.csv.gz")
        self.assertEqual(
            (missing[1], missing[2], missing[3]), ("not found", 0, len(self.extra))
        )


if __name__ == "__main__":
    unittest.main()
