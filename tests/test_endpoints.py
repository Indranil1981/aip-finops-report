import io
import json
import smtplib
import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import load_workbook
from test_mailer import FakeSMTP

import _paths  # noqa: F401
import factories as sample
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import endpoints, mailer, service
from report.periods import PeriodError


def mail(**kw):
    base = dict(
        host="smtp.example",
        port=587,
        security="starttls",
        sender="finops-reports@infineum.com",
        recipients=("a.b@infineum.com", "x@gmail.com"),
        allowed_domains=("infineum.com",),
    )
    base.update(kw)
    return mailer.MailSettings(**base)


class SendFlow(unittest.TestCase):
    """service.send end to end: sample cost files -> workbook -> email through a fake SMTP server."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        sample.write(Path(self.tmp), "2026-11", days=5)
        self.rules = Rules.load(Settings.rules_path)
        FakeSMTP.instances = []

    def send(self, m, spec="previous-month", store=None, recipients=None):
        return service.send(
            store or LocalStore(self.tmp),
            Settings(),
            self.rules,
            m,
            spec,
            date(2026, 12, 2),
            smtp_cls=FakeSMTP,
            recipients=recipients,
        )

    def test_report_is_built_and_emailed_to_allowed_recipients_only(self):
        summary = self.send(mail())
        self.assertEqual(
            (
                summary["period"],
                summary["recipientsSent"],
                summary["recipientsDropped"],
            ),
            ("2026-11", 1, 1),
        )
        self.assertTrue(summary["reconciles"])
        self.assertNotIn(
            "x@gmail.com", json.dumps(summary)
        )  # no addresses in the summary
        msg = FakeSMTP.instances[0].sent[0]
        self.assertEqual(msg["To"], "a.b@infineum.com")
        wb = load_workbook(io.BytesIO(next(msg.iter_attachments()).get_content()))
        self.assertIn("Shared chargeback", wb.sheetnames)

    def test_settings_and_recipients_are_checked_before_any_work(self):
        empty = tempfile.mkdtemp()  # no cost data at all
        with self.assertRaises(mailer.EmailNotConfigured):
            self.send(mail(host=""), store=LocalStore(empty))
        with self.assertRaises(mailer.NoAllowedRecipients):
            self.send(mail(recipients=("x@gmail.com",)), store=LocalStore(empty))
        self.assertEqual(FakeSMTP.instances, [])  # nothing sent

    def test_copies_are_filtered_and_deduplicated(self):
        m = mail(
            recipients=("a.b@infineum.com",),
            cc=("c@infineum.com", "A.B@infineum.com", "x@gmail.com"),
            bcc=("d@infineum.com", "c@infineum.com"),
        )
        summary = self.send(m)
        msg = FakeSMTP.instances[0].sent[0]
        self.assertEqual(
            (msg["To"], msg["Cc"], msg["Bcc"]),
            ("a.b@infineum.com", "c@infineum.com", "d@infineum.com"),
        )
        self.assertEqual(
            (summary["recipientsSent"], summary["recipientsDropped"]), (3, 1)
        )

    def test_test_recipients_replace_the_list_and_skip_copies(self):
        summary = self.send(
            mail(cc=("c@infineum.com",)),
            recipients=["tester@infineum.com", "x@gmail.com"],
        )
        msg = FakeSMTP.instances[0].sent[0]
        self.assertEqual((msg["To"], msg["Cc"]), ("tester@infineum.com", None))
        self.assertEqual(
            (
                summary["testSend"],
                summary["recipientsSent"],
                summary["recipientsDropped"],
            ),
            (True, 1, 1),
        )

    def test_unreconciled_report_can_be_held_back(self):
        from unittest import mock

        real = service.generate

        def broken(*a, **k):
            r = real(*a, **k)
            r.report["reconciles"] = False
            return r

        with mock.patch.object(service, "generate", broken):
            with self.assertRaises(service.NotReconciled):
                self.send(mail(send_when_not_reconciled=False))
            self.assertEqual(FakeSMTP.instances, [])
            self.assertFalse(
                self.send(mail())["reconciles"]
            )  # default: still sent, with the warning

    def test_attachment_switched_off_or_too_large(self):
        from unittest import mock

        self.assertFalse(self.send(mail(attach_workbook=False))["attached"])
        real = service.generate

        def big(*a, **k):
            r = real(*a, **k)
            r.content = r.content + b"\0" * 200_000
            return r  # make the workbook about 0.2 MB

        with mock.patch.object(service, "generate", big):
            summary = self.send(mail(max_attachment_mb=0.1))
        self.assertFalse(summary["attached"])
        msg = FakeSMTP.instances[-1].sent[0]
        self.assertEqual(list(msg.iter_attachments()), [])
        self.assertIn(
            "larger than the 0.1 MB limit",
            msg.get_body(preferencelist=("plain",)).get_content(),
        )

    def test_missing_month_raises_no_data_and_sends_nothing(self):
        with self.assertRaises(service.NoData):
            self.send(mail(), spec="2026-08")
        self.assertEqual(FakeSMTP.instances, [])


def ok_summary(spec, recipients=None):
    return {
        "period": "2026-11",
        "periodLabel": "November 2026",
        "partial": False,
        "fileName": "f.xlsx",
        "attached": True,
        "testSend": bool(recipients),
        "recipientsSent": 2,
        "recipientsDropped": 0,
        "recipientsRefused": 0,
        "reconciles": True,
        "warnings": 0,
        "spec": spec,
        "recipients": recipients,
    }


def raising(exc):
    def f(spec, recipients=None):
        raise exc

    return f


class Endpoints(unittest.TestCase):
    def test_send_uses_the_body_then_query_then_report_period(self):
        r = endpoints.send(
            {},
            {"period": "2026-10"},
            sender=ok_summary,
            env={"REPORT_PERIOD": "month-to-date"},
        )
        self.assertEqual((r.status, json.loads(r.body)["spec"]), (200, "2026-10"))
        r = endpoints.send({"period": "2026-09"}, {}, sender=ok_summary, env={})
        self.assertEqual(json.loads(r.body)["spec"], "2026-09")
        r = endpoints.send(
            {}, {}, sender=ok_summary, env={"REPORT_PERIOD": "month-to-date"}
        )
        self.assertEqual(json.loads(r.body)["spec"], "month-to-date")
        r = endpoints.send({}, {}, sender=ok_summary, env={})
        self.assertEqual(json.loads(r.body)["spec"], "previous-month")

    def test_send_now_passes_test_recipients(self):
        r = endpoints.send(
            {}, {"recipients": ["tester@infineum.com"]}, sender=ok_summary, env={}
        )
        self.assertEqual(json.loads(r.body)["recipients"], ["tester@infineum.com"])

    def test_send_maps_each_failure_to_a_clear_status(self):
        cases = [
            (PeriodError("bad period"), 400),
            (service.NoData("no data"), 404),
            (mailer.NoAllowedRecipients("none"), 422),
            (mailer.EmailNotConfigured("not set"), 503),
            (service.NotReconciled("does not reconcile"), 409),
            (smtplib.SMTPAuthenticationError(535, b"bad"), 502),
            (ConnectionRefusedError("refused"), 502),
        ]
        for exc, status in cases:
            with self.subTest(exc=type(exc).__name__):
                r = endpoints.send({}, {}, sender=raising(exc), env={})
                self.assertEqual(r.status, status)
                self.assertIn("error", json.loads(r.body))
        r = endpoints.send(
            {}, {}, sender=raising(mailer.EmailNotConfigured("x")), env={}
        )
        self.assertIn("/api/report?format=xlsx", json.loads(r.body)["hint"])

    def test_scheduled_uses_report_period_and_lets_errors_through(self):
        self.assertEqual(
            endpoints.scheduled(
                sender=ok_summary, env={"REPORT_PERIOD": "month-to-date"}
            )["spec"],
            "month-to-date",
        )
        with self.assertLogs("aip.finops.report", level="WARNING") as logs:
            endpoints.scheduled(past_due=True, sender=ok_summary, env={})
        self.assertTrue(any("past due" in m for m in logs.output))
        with self.assertRaises(
            mailer.NoAllowedRecipients
        ):  # failure reaches the runtime -> alert
            endpoints.scheduled(
                sender=raising(mailer.NoAllowedRecipients("none")), env={}
            )

    def test_logs_carry_counts_not_addresses(self):
        with self.assertLogs("aip.finops.report", level="INFO") as logs:
            endpoints.send({}, {}, sender=ok_summary, env={})
        self.assertTrue(any("sent=2" in m for m in logs.output))
        self.assertFalse(any("@" in m for m in logs.output))

    def test_report_download_and_summary(self):
        tmp = tempfile.mkdtemp()
        sample.write(Path(tmp), "2026-11", days=3)
        rules = Rules.load(Settings.rules_path)

        def gen(spec):
            return service.generate(
                LocalStore(tmp), Settings(), rules, spec, date(2026, 12, 2)
            )

        r = endpoints.report({"format": "xlsx"}, {}, generate=gen)
        self.assertEqual((r.status, r.mimetype), (200, service.XLSX))
        self.assertIn("aip-chargeback-2026-11.xlsx", r.headers["Content-Disposition"])
        load_workbook(io.BytesIO(r.body))
        r = endpoints.report({}, {"period": "2026-11"}, generate=gen)
        self.assertEqual(json.loads(r.body)["period"], "2026-11")
        self.assertEqual(
            endpoints.report({}, {"period": "2026-08"}, generate=gen).status, 404
        )
        self.assertEqual(
            endpoints.report({}, {"period": "nonsense"}, generate=gen).status, 400
        )


if __name__ == "__main__":
    unittest.main()
