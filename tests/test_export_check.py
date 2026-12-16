"""The report matches the Cost Management (FOCUS) export it reads, and proves it: every file and row listed in the run's
manifest is read, and every row and cost in the files is accounted for (the month's rows, which are the report, rows of
other months, of other subscriptions, and with no charge period). Exports are generated; the expected totals are
computed here from the generated rows, independently of the report."""

import csv
import gzip
import io
import math
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl
from test_mailer import FakeSMTP
from test_mailer import settings as mail_settings

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import mailer, service

PERIOD, TODAY = "2026-12", date(2026, 12, 16)
RULES = Rules.load(Settings.rules_path)


def run_folder(root: Path) -> Path:
    return next(p.parent for p in root.rglob("manifest.json"))


def write_part(folder: Path, name: str, records: list) -> Path:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=factories.COLUMNS)
    w.writeheader()
    for r in records:
        w.writerow({k: r.get(k, "") for k in factories.COLUMNS})
    path = folder / name
    path.write_bytes(gzip.compress(buf.getvalue().encode("utf-8")))
    return path


def generate(root: Path, **settings):
    return service.generate(
        LocalStore(str(root)),
        Settings(exports_prefix="aip", **settings),
        RULES,
        PERIOD,
        today=TODAY,
        usage=factories.projects_usage(False),
    )


class TheReportMatchesTheExport(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(20261216)
        self.days = self.rng.randint(5, 15)
        self.tmp = Path(tempfile.mkdtemp())
        self.first = factories.write(self.tmp, PERIOD, self.days)
        self.folder = run_folder(self.tmp)

    def test_a_complete_read_matches_the_files_total(self):
        res = generate(self.tmp)
        check, expected = res.report["exportCheck"], factories.expected_total(self.days)
        self.assertIs(check["complete"], True)
        self.assertEqual(check["rowsRead"], self.days * len(factories.resources()))
        self.assertAlmostEqual(check["fileTotal"], expected, places=2)
        self.assertAlmostEqual(
            res.report["totals"]["total"], check["fileTotal"], places=2
        )  # the report = the file
        self.assertTrue(mailer.matches_bill(res.report))
        notes = openpyxl.load_workbook(io.BytesIO(res.content))["Notes"]["B5"].value
        self.assertTrue(notes.startswith("Complete: all 1 file(s)"))
        self.assertIn(f"EffectiveCost {expected:,.2f} (used here)", notes)

    def test_a_file_listed_in_the_manifest_but_not_read_makes_it_incomplete(self):
        extra = list(factories.rows(PERIOD, self.rng.randint(1, 3)))
        second = write_part(self.folder, "part_0_0002.csv.gz", extra)
        factories.write_manifest(self.folder, self.tmp, [self.first, second])
        second.unlink()  # listed, but gone
        res = generate(self.tmp)
        check = res.report["exportCheck"]
        self.assertIs(check["complete"], False)
        self.assertEqual(check["manifest"]["missingFiles"], ["part_0_0002.csv.gz"])
        self.assertFalse(mailer.matches_bill(res.report))
        self.assertTrue(any("part_0_0002.csv.gz" in w for w in res.report["warnings"]))
        message = mailer.build_message(
            res, mail_settings(), ["a.b@infineum.com"], [], [], True
        )
        text = message.get_body(preferencelist=("plain",)).get_content()
        html_part = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("the figures do NOT match the Azure bill", text)
        self.assertIn("Doesn't match the Azure bill", html_part)  # the red badge
        self.assertIn("The cost data wasn't read completely", text)

    def test_a_row_count_that_differs_from_the_manifest_makes_it_incomplete(self):
        actual = self.days * len(factories.resources())
        factories.write_manifest(
            self.folder,
            self.tmp,
            [self.first],
            {self.first.name: actual + self.rng.randint(1, 9)},
        )
        check = generate(self.tmp).report["exportCheck"]
        self.assertIs(check["complete"], False)
        self.assertEqual(check["rowsRead"], actual)

    def test_without_a_manifest_it_says_it_couldnt_verify(self):
        (self.folder / "manifest.json").unlink()
        res = generate(self.tmp)
        self.assertIsNone(res.report["exportCheck"]["complete"])
        self.assertTrue(mailer.matches_bill(res.report))  # nothing contradicts the bill
        notes = openpyxl.load_workbook(io.BytesIO(res.content))["Notes"]["B5"].value
        self.assertTrue(
            notes.startswith("Not verified: the export run has no manifest")
        )

    def test_every_row_and_cost_in_the_files_is_accounted_for(self):
        sub = factories.subscription_id()

        def costed(record, cost):
            return {
                **record,
                "EffectiveCost": f"{cost:.2f}",
                "BilledCost": f"{cost:.2f}",
            }

        base = next(iter(factories.rows(PERIOD, 1)))
        amounts = [round(self.rng.uniform(1, 90), 2) for _ in range(4)]
        other_month = costed(
            {**base, "ChargePeriodStart": "2026-11-30T00:00:00Z"}, amounts[0]
        )
        other_sub = costed(
            {
                **base,
                "SubAccountId": "/subscriptions/00000000-1111-2222-3333-444444444444",
            },
            amounts[1],
        )
        no_period = costed({**base, "ChargePeriodStart": ""}, amounts[2])
        unreadable = {**base, "EffectiveCost": "n/a", "BilledCost": f"{amounts[3]:.2f}"}
        second = write_part(
            self.folder,
            "part_0_0002.csv.gz",
            [other_month, other_sub, no_period, unreadable],
        )
        factories.write_manifest(self.folder, self.tmp, [self.first, second])
        res = generate(self.tmp, subscription_ids=(sub,))
        check, total = res.report["exportCheck"], res.report["totals"]["total"]
        self.assertIs(check["complete"], True)
        self.assertEqual(
            (
                check["otherMonths"]["cost"],
                check["otherSubscriptions"]["cost"],
                check["noPeriod"]["cost"],
            ),
            (amounts[0], amounts[1], amounts[2]),
        )
        accounted = (
            total
            + check["otherMonths"]["cost"]
            + check["otherSubscriptions"]["cost"]
            + check["noPeriod"]["cost"]
        )
        self.assertAlmostEqual(
            accounted, check["fileTotal"], places=2
        )  # the files' total, every cost placed
        self.assertAlmostEqual(
            check["fileTotal"],
            factories.expected_total(self.days) + sum(amounts[:3]),
            places=2,
        )
        self.assertEqual(check["unreadableCosts"], {"rows": 1, "examples": ["n/a"]})
        self.assertFalse(mailer.matches_bill(res.report))  # a cost couldn't be read
        self.assertTrue(any("aren't numbers" in w for w in res.report["warnings"]))
        self.assertTrue(any("no charge period" in w for w in res.report["warnings"]))

    def test_the_files_total_is_given_in_both_cost_columns(self):
        base = next(iter(factories.rows(PERIOD, 1)))
        effective, billed = (
            round(self.rng.uniform(1, 50), 2),
            round(self.rng.uniform(51, 100), 2),
        )  # amortised
        second = write_part(
            self.folder,
            "part_0_0002.csv.gz",
            [
                {
                    **base,
                    "EffectiveCost": f"{effective:.2f}",
                    "BilledCost": f"{billed:.2f}",
                }
            ],
        )
        factories.write_manifest(self.folder, self.tmp, [self.first, second])
        check = generate(self.tmp).report["exportCheck"]
        self.assertAlmostEqual(
            check["fileTotalBilled"] - check["fileTotal"], billed - effective, places=2
        )

    def test_nothing_is_sent_when_the_export_wasnt_read_completely_unless_allowed(self):
        actual = self.days * len(factories.resources())
        factories.write_manifest(
            self.folder, self.tmp, [self.first], {self.first.name: actual + 1}
        )
        FakeSMTP.instances.clear()
        with self.assertRaises(service.NotReconciled):
            service.send(
                LocalStore(str(self.tmp)),
                Settings(exports_prefix="aip"),
                RULES,
                mail_settings(send_when_not_reconciled=False),
                PERIOD,
                today=TODAY,
                usage_collector=lambda s, p: (factories.projects_usage(False), []),
                smtp_cls=FakeSMTP,
                smtp_ssl_cls=FakeSMTP,
                sleep=lambda s: None,
            )
        self.assertEqual([m for c in FakeSMTP.instances for m in c.sent], [])


class TheReadingItself(unittest.TestCase):
    def test_amounts_and_their_readability(self):
        from chargeback.build import _amount

        rng = random.Random(3)
        value = round(rng.uniform(-50, 50), 4)
        self.assertEqual(_amount(str(value)), (value, True))
        self.assertEqual(_amount(""), (0.0, True))
        self.assertEqual(_amount(None), (0.0, True))
        self.assertEqual(
            _amount("1,234.56"), (0.0, False)
        )  # not a plain number: counted, never hidden
        self.assertTrue(math.isclose(_amount("1.5E-05")[0], 1.5e-05))


if __name__ == "__main__":
    unittest.main()
