"""One subscription, three environments: each environment's report covers only its own resources."""

import io
import os
import random
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import openpyxl

import _paths  # noqa: F401
import factories
from chargeback import environments
from chargeback.config import Rules, Settings
from chargeback.focus import CostRow
from chargeback.store import LocalStore
from report import mailer, service
from report.errors import ReportError

ROOT = Path(__file__).resolve().parents[1]
RULES = factories.demo_rules_file()


def with_rows(read: tuple, extra: list) -> tuple:
    """The export as read, with extra cost rows (they're in the report, as if the export had them)."""
    rows, check = read
    return rows + extra, check


def row(
    name,
    cost,
    env_tag=None,
    rtype="microsoft.documentdb/databaseaccounts",
    period="2026-12",
):
    tags = {"workloadid": "platform-shared"} | (
        {"environment": env_tag} if env_tag else {}
    )
    return CostRow(
        period,
        cost,
        "GBP",
        "sub",
        f"/subscriptions/s/resourceGroups/rg/providers/x/{name}",
        name,
        rtype,
        "svc",
        "rg",
        "Usage",
        tags,
    )


class FindingTheEnvironment(unittest.TestCase):
    def test_names_and_aliases(self):
        for value, expected in (
            ("dev", "dev"),
            ("DEV", "dev"),
            ("development", "dev"),
            ("qa", "qa"),
            ("prod", "prod"),
            ("PRD", "prod"),
            ("production", "prod"),
        ):
            self.assertEqual(environments.normalise(value), expected)
        for bad in ("qa1", "test", "sbx", ""):
            with self.assertRaises(ValueError):
                environments.normalise(bad)

    def test_tag_first_then_the_name_suffix(self):
        self.assertEqual(
            environments.environment_of(row("cosmos-azeu-aip-shd-aif-qa", 1, "dev")),
            "dev",
        )  # tag wins
        self.assertEqual(
            environments.environment_of(row("anything", 1, "prd")), "prod"
        )  # alias
        self.assertEqual(
            environments.environment_of(row("anything", 1, "sbx")), "sbx"
        )  # other env
        self.assertEqual(
            environments.environment_of(row("cosmos-azeu-aip-shd-aif-qa", 1)), "qa"
        )
        self.assertEqual(environments.environment_of(row("POOL-AIP-DEV", 1)), "dev")
        self.assertEqual(
            environments.environment_of(row("func-azeu-aip-finops-prd", 1)), "prod"
        )
        self.assertEqual(environments.environment_of(row("my_vm_prod", 1)), "prod")
        self.assertIsNone(environments.environment_of(row("shared-thing", 1)))
        self.assertIsNone(
            environments.environment_of(row("devcenter", 1))
        )  # not a suffix

    def test_storage_accounts_and_registries_end_without_a_hyphen(self):
        st = "microsoft.storage/storageaccounts"
        self.assertEqual(
            environments.environment_of(row("azeuaipfinopsdev", 1, rtype=st)), "dev"
        )
        self.assertEqual(
            environments.environment_of(row("azeuaipfinopsprd", 1, rtype=st)), "prod"
        )
        self.assertEqual(
            environments.environment_of(
                row("crazeuaipshdqa", 1, rtype="microsoft.containerregistry/registries")
            ),
            "qa",
        )
        self.assertIsNone(
            environments.environment_of(row("azeuaipfinopsdev", 1))
        )  # other types need the hyphen

    def test_split_keeps_one_environment_and_counts_the_rest(self):
        rows = [
            row("a-dev", 10),
            row("b", 5, "dev"),
            row("c-qa", 3),
            row("d", 2, "prod"),
            row("e", 0.5, "sbx"),
            row("untagged-x", 1.25),
            row("untagged-y", 0.25),
        ]
        kept, s = environments.split(rows, "dev")
        self.assertEqual([r.resource_name for r in kept], ["a-dev", "b"])
        self.assertEqual(s["included"], 15)
        self.assertEqual(s["otherEnvironments"], {"prod": 2, "qa": 3, "sbx": 0.5})
        self.assertEqual(s["noEnvironment"], 1.5)
        self.assertEqual(
            s["noEnvironmentLargest"][0],
            {"resource": "untagged-x", "service": "svc", "cost": 1.25},
        )
        self.assertEqual(
            s["exportTotal"], 22
        )  # 15 + 5.5 + 1.5: everything is accounted for


class TheSetting(unittest.TestCase):
    def test_empty_means_no_filter_and_values_are_normalised(self):
        for value, expected in (("", ""), ("  ", ""), ("QA", "qa"), ("prd", "prod")):
            with mock.patch.dict(os.environ, {"REPORT_ENVIRONMENT": value}):
                self.assertEqual(Settings.from_env().report_environment, expected)

    def test_a_wrong_value_is_a_clear_configuration_error(self):
        env = {
            "REPORT_ENVIRONMENT": "qa1",
            "EXPORTS_ACCOUNT_URL": "https://x.blob.core.windows.net",
        }
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(ReportError) as ctx:
                service.load_config()
        self.assertEqual(ctx.exception.kind, "configuration")
        self.assertIn("REPORT_ENVIRONMENT must be dev, qa or prod", str(ctx.exception))


class AnEnvironmentsReport(unittest.TestCase):
    """A full report from an export holding DEV, QA, PROD and untagged rows."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        factories.write(Path(cls.tmp), "2026-12", 30, second_use_case=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    QA, PROD, NONE = (
        round(random.Random(f"env-{k}").uniform(0.5, 50), 2)
        for k in ("qa", "prod", "none")
    )

    def generate(self, environment):
        real = service.read_export
        extra = [
            row("cosmos-azeu-aip-shd-aif-qa", self.QA),
            row("aif-azeu-aip-shd-prd", self.PROD, "prod"),
            row("mystery-resource", self.NONE),
        ]
        with mock.patch.object(
            service,
            "read_export",
            side_effect=lambda *a, **k: with_rows(real(*a, **k), extra),
        ):
            return service.generate(
                LocalStore(self.tmp),
                Settings(report_environment=environment),
                Rules.load(RULES),
                "month-to-date",
                today=date(2026, 12, 11),
            )

    def test_dev_report_has_only_dev_and_accounts_for_the_rest(self):
        res = self.generate("dev")
        rep, env = res.report, res.report["environment"]
        self.assertTrue(rep["reconciles"])
        self.assertEqual(env["otherEnvironments"], {"prod": self.PROD, "qa": self.QA})
        self.assertEqual(env["noEnvironment"], self.NONE)
        self.assertEqual(
            env["included"], rep["totals"]["total"]
        )  # the report covers DEV only
        self.assertEqual(
            env["exportTotal"],
            round(env["included"] + self.QA + self.PROD + self.NONE, 2),
        )
        self.assertTrue(res.file_name.startswith("aip-chargeback-dev-2026-12"))
        note = next(
            w for w in rep["policy"] if "no environment" in w
        )  # cost charged to no one: Policy
        self.assertIn(
            "It appears in no environment's report, so it is charged to no one.", note
        )
        self.assertIn(
            f"left out of this DEV report. Largest: mystery-resource (svc, {self.NONE:.2f}).",
            note,
        )
        ws = openpyxl.load_workbook(io.BytesIO(res.content))["Summary"]
        cells = {str(c.value) for r in ws.iter_rows() for c in r if c.value is not None}
        self.assertIn("Environment", cells)
        self.assertIn(
            "DEV only (by resource group; else the environment tag, else the name's suffix)",
            cells,
        )
        self.assertIn("Left out: other environments", cells)
        self.assertIn(f"PROD {self.PROD:.2f}, QA {self.QA:.2f}", cells)
        self.assertIn("Export total, all environments", cells)
        self.assertEqual(
            mailer.subject(res, mailer.MailSettings()),
            "AI Platform chargeback (DEV): December 2026 (month to date)",
        )

    def test_qa_report_and_an_environment_with_no_cost(self):
        res = self.generate("qa")
        self.assertEqual(res.report["totals"]["total"], self.QA)
        self.assertIn("(QA)", mailer.subject(res, mailer.MailSettings()))
        with self.assertRaises(service.NoData) as ctx:
            real = service.read_export
            with mock.patch.object(
                service, "read_export", side_effect=lambda *a, **k: real(*a, **k)
            ):
                service.generate(
                    LocalStore(self.tmp),
                    Settings(report_environment="prod"),
                    Rules.load(RULES),
                    "month-to-date",
                    today=date(2026, 12, 11),
                )
        self.assertIn("No PROD cost", str(ctx.exception))

    def test_no_setting_no_change(self):
        res = service.generate(
            LocalStore(self.tmp),
            Settings(),
            Rules.load(RULES),
            "month-to-date",
            today=date(2026, 12, 11),
        )
        self.assertIsNone(res.report["environment"])
        self.assertEqual(res.file_name, "aip-chargeback-2026-12-month-to-date.xlsx")
        self.assertEqual(
            mailer.subject(res, mailer.MailSettings()),
            "AI Platform chargeback: December 2026 (month to date)",
        )


if __name__ == "__main__":
    unittest.main()
