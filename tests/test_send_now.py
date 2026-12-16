"""Send now for a one-environment report (REPORT_ENVIRONMENT set, as on each Function App): the report is built from
a generated export, the email is built and handed to a stand-in mail server, end to end apart from Azure."""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_mailer import FakeSMTP, settings

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
from chargeback import environments
from chargeback.build import latest_run_per_period, load_rows
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import mailer, service

PERIOD, TODAY = "2026-12", date(2026, 12, 16)


def generated_export(folder: Path) -> LocalStore:
    factories.write(folder, PERIOD, TODAY.day)
    return LocalStore(str(folder))


def parts(message) -> tuple[str, str]:
    """The email's plain text and HTML."""
    text = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    return text, html


class SendNowForOneEnvironment(unittest.TestCase):
    def setUp(self):
        FakeSMTP.instances.clear()
        self.rules = Rules.load(factories.demo_rules_file())

    def test_send_now_builds_and_sends_the_email(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = generated_export(Path(tmp))
            summary = service.send(
                store,
                Settings(exports_prefix="aip", report_environment="dev"),
                self.rules,
                settings(),
                PERIOD,
                today=TODAY,
                usage_collector=lambda s, p: ({}, []),
                smtp_cls=FakeSMTP,
                smtp_ssl_cls=FakeSMTP,
                sleep=lambda s: None,
            )
        self.assertEqual(summary["recipientsSent"], 1)
        sent = [m for c in FakeSMTP.instances for m in c.sent]
        self.assertEqual(len(sent), 1)
        self.assertIn("(DEV)", sent[0]["Subject"])
        text, html = parts(sent[0])
        self.assertIn("· DEV", text)
        self.assertIn("· DEV", html)
        self.assertIn(
            "charset=utf-8", html
        )  # the HTML says how it's encoded, so saved copies show "·" too

    def test_the_email_names_each_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = generated_export(Path(tmp))
            result = service.generate(
                store,
                Settings(exports_prefix="aip", report_environment="dev"),
                self.rules,
                PERIOD,
                today=TODAY,
                usage={},
            )
            folder, blobs = latest_run_per_period(store, "aip")[PERIOD]
            rows = load_rows(store, blobs, self.rules, PERIOD, ())
        for name in environments.NAMES:
            result.report["environment"] = environments.split(rows, name)[
                1
            ]  # the summary, as service sets it
            self.assertEqual(mailer.environment_name(result.report), name.upper())
            message = mailer.build_message(
                result, settings(), ["a.b@infineum.com"], [], [], True
            )
            self.assertIn(f"({name.upper()})", message["Subject"], name)
            self.assertIn(f"· {name.upper()}", parts(message)[0], name)

    def test_a_report_over_every_environment_names_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = service.generate(
                generated_export(Path(tmp)),
                Settings(exports_prefix="aip"),
                self.rules,
                PERIOD,
                today=TODAY,
                usage={},
            )
        self.assertIsNone(result.report.get("environment"))
        self.assertEqual(mailer.environment_name(result.report), "")
        message = mailer.build_message(
            result, settings(), ["a.b@infineum.com"], [], [], True
        )
        text = parts(message)[0]
        for name in environments.NAMES:
            self.assertNotIn(f"· {name.upper()}", text, name)
            self.assertNotIn(f"({name.upper()})", message["Subject"], name)


if __name__ == "__main__":
    unittest.main(argv=sys.argv)
