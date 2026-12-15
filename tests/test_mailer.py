import smtplib
import unittest
from types import SimpleNamespace

import _paths  # noqa: F401
from report import mailer


class FakeSMTP:
    """Records what the code asks the mail server to do. `script` maps a call name to an exception to raise."""

    instances = []

    def __init__(
        self,
        host,
        port,
        timeout=None,
        context=None,
        local_hostname=None,
        script=None,
        refuse=None,
    ):
        self.host, self.port, self.timeout, self.context, self.local_hostname = (
            host,
            port,
            timeout,
            context,
            local_hostname,
        )
        self.calls, self.sent, self.closed = [], [], False
        self.script, self.refuse = script or {}, refuse or {}
        FakeSMTP.instances.append(self)

    def _call(self, name):
        self.calls.append(name)
        if name in self.script:
            raise self.script[name]

    def ehlo(self):
        self._call("ehlo")

    def starttls(self, context=None):
        self._call("starttls")

    def login(self, user, password):
        self._call("login")
        self.login_args = (user, password)

    def send_message(self, msg):
        self._call("send_message")
        self.sent.append(msg)
        return dict(self.refuse)

    def quit(self):
        self._call("quit")

    def close(self):
        self.closed = True


def scripted(*per_attempt):
    """A connection class whose n-th connection follows the n-th script (later ones succeed)."""
    calls = {"n": 0}

    def factory(*a, **k):
        i = calls["n"]
        calls["n"] += 1
        return FakeSMTP(
            *a, script=per_attempt[i] if i < len(per_attempt) else None, **k
        )

    return factory


def settings(**kw):
    base = dict(
        host="email-smtp.eu-west-1.amazonaws.com",
        port=587,
        security="starttls",
        sender="finops-reports@infineum.com",
        recipients=("a.b@infineum.com",),
        allowed_domains=("infineum.com",),
    )
    base.update(kw)
    return mailer.MailSettings(**base)


def result(warnings=None, partial=False, reconciles=True):
    report = {
        "totals": {
            "total": 1230.0,
            "chargedToUseCases": 1200.0,
            "sharedPool": 100.0,
            "platformBaseline": 20.0,
            "unattributed": 10.0,
        },
        "reconciles": reconciles,
        "warnings": warnings or [],
        "currency": "GBP",
    }
    return SimpleNamespace(
        report=report,
        period="2026-11",
        period_label="November 2026",
        partial=partial,
        file_name="aip-chargeback-2026-11.xlsx",
        content=b"PK\x03\x04fake-workbook",
    )


class SettingsFromEnv(unittest.TestCase):
    def test_defaults_and_parsing(self):
        s = mailer.MailSettings.from_env(
            {
                "SMTP_HOST": " smtp.example ",
                "REPORT_SENDER": "r@infineum.com",
                "REPORT_RECIPIENTS": "a@infineum.com; b@infineum.com,c@infineum.com",
                "REPORT_ALLOWED_DOMAIN": "@Infineum.com",
            }
        )
        self.assertEqual(
            (s.host, s.port, s.security, s.timeout, s.retries, s.retry_delay),
            ("smtp.example", 587, "starttls", 30, 2, 5.0),
        )
        self.assertEqual(
            s.recipients, ("a@infineum.com", "b@infineum.com", "c@infineum.com")
        )
        self.assertEqual(
            (s.allowed_domains, s.allowed_domain), (("infineum.com",), "infineum.com")
        )
        self.assertEqual(
            (s.subject_template, s.footer, s.max_notes),
            (mailer.DEFAULT_SUBJECT, mailer.DEFAULT_FOOTER, 10),
        )
        self.assertEqual(
            (s.attach_workbook, s.max_attachment_mb, s.send_when_not_reconciled),
            (True, 10.0, True),
        )

    def test_every_optional_setting_is_read(self):
        s = mailer.MailSettings.from_env(
            {
                "REPORT_ALLOWED_DOMAINS": "infineum.com, Infineum.co.uk",
                "REPORT_ALLOWED_DOMAIN": "infineum.com",
                "REPORT_CC": "c@infineum.com",
                "REPORT_BCC": "d@infineum.com",
                "REPORT_REPLY_TO": "finops@infineum.com",
                "REPORT_SENDER_NAME": "AI Platform FinOps",
                "REPORT_SUBJECT_TEMPLATE": "Chargeback {period}",
                "REPORT_INTRO": "Hello",
                "REPORT_FOOTER": "Questions: finops@infineum.com",
                "REPORT_MAX_NOTES": "3",
                "REPORT_ATTACH_WORKBOOK": "no",
                "REPORT_MAX_ATTACHMENT_MB": "2.5",
                "REPORT_SEND_WHEN_NOT_RECONCILED": "FALSE",
                "SMTP_TIMEOUT_SECONDS": "60",
                "SMTP_RETRIES": "4",
                "SMTP_RETRY_DELAY_SECONDS": "1.5",
                "SMTP_EHLO_NAME": "finops.infineum.com",
            }
        )
        self.assertEqual(
            s.allowed_domains, ("infineum.com", "infineum.co.uk")
        )  # merged, no duplicates
        self.assertEqual(
            (s.cc, s.bcc, s.reply_to, s.sender_name),
            (
                ("c@infineum.com",),
                ("d@infineum.com",),
                "finops@infineum.com",
                "AI Platform FinOps",
            ),
        )
        self.assertEqual(
            (s.subject_template, s.intro, s.footer, s.max_notes),
            ("Chargeback {period}", "Hello", "Questions: finops@infineum.com", 3),
        )
        self.assertEqual(
            (s.attach_workbook, s.max_attachment_mb, s.send_when_not_reconciled),
            (False, 2.5, False),
        )
        self.assertEqual(
            (s.timeout, s.retries, s.retry_delay, s.ehlo_name),
            (60, 4, 1.5, "finops.infineum.com"),
        )

    def test_bad_values_are_reported_by_name(self):
        s = mailer.MailSettings.from_env(
            {
                "SMTP_PORT": "abc",
                "SMTP_RETRIES": "many",
                "REPORT_ATTACH_WORKBOOK": "maybe",
            }
        )
        with self.assertRaises(mailer.EmailNotConfigured) as ctx:
            s.check()
        for name in (
            "SMTP_PORT",
            "SMTP_RETRIES",
            "REPORT_ATTACH_WORKBOOK",
            "SMTP_HOST",
            "REPORT_SENDER",
        ):
            self.assertIn(name, str(ctx.exception))


class Check(unittest.TestCase):
    def test_complete_settings_pass(self):
        settings().check()
        settings(username="u", password="p", reply_to="finops@infineum.com").check()

    def test_invalid_values_are_rejected(self):
        bad = [
            dict(username="u"),
            dict(security="tls13"),
            dict(port=0),
            dict(retries=9),
            dict(timeout=1),
            dict(max_notes=500),
            dict(max_attachment_mb=0),
            dict(subject_template="{nonsense}"),
            dict(subject_template="{unclosed"),
            dict(reply_to="someone@gmail.com"),
            dict(allowed_domains=()),
        ]
        for b in bad:
            with self.subTest(b=b), self.assertRaises(mailer.EmailNotConfigured):
                settings(**b).check()


class Recipients(unittest.TestCase):
    def test_exact_allowed_domains_only_once(self):
        allowed, dropped = mailer.filter_recipients(
            [
                "A.B@Infineum.com",
                "a.b@infineum.com",
                "x@gmail.com",
                "y@sub.infineum.com",
                "z@infineum.com.evil",
                "no-at-sign",
                "c@infineum.co.uk",
            ],
            ("infineum.com", "infineum.co.uk"),
        )
        self.assertEqual(allowed, ["A.B@Infineum.com", "c@infineum.co.uk"])
        self.assertEqual(
            dropped,
            ["x@gmail.com", "y@sub.infineum.com", "z@infineum.com.evil", "no-at-sign"],
        )

    def test_a_single_domain_string_still_works(self):
        self.assertEqual(
            mailer.filter_recipients(["a@infineum.com"], "infineum.com"),
            (["a@infineum.com"], []),
        )

    def test_no_domain_allows_nobody(self):
        self.assertEqual(
            mailer.filter_recipients(["a@infineum.com"], ()), ([], ["a@infineum.com"])
        )


class Message(unittest.TestCase):
    def body(self, msg, kind="plain"):
        return msg.get_body(preferencelist=(kind,)).get_content()

    def test_default_message(self):
        msg = mailer.build_message(
            result(), settings(), ["a.b@infineum.com", "c@infineum.com"]
        )
        self.assertEqual(msg["Subject"], "AI Platform chargeback: November 2026")
        self.assertEqual(
            (msg["From"], msg["To"]),
            ("finops-reports@infineum.com", "a.b@infineum.com, c@infineum.com"),
        )
        self.assertIsNone(msg["Cc"])
        self.assertIsNone(msg["Reply-To"])
        self.assertIn("Total cost: 1,230.00 GBP", self.body(msg))
        self.assertIn(mailer.DEFAULT_FOOTER, self.body(msg))
        att = next(msg.iter_attachments())
        self.assertEqual(
            (att.get_filename(), att.get_content()),
            ("aip-chargeback-2026-11.xlsx", b"PK\x03\x04fake-workbook"),
        )

    def test_configured_message(self):
        s = settings(
            sender_name="AI Platform FinOps",
            reply_to="finops@infineum.com",
            intro="Monthly figures below.",
            footer="Questions: finops@infineum.com",
            subject_template="[{prefix}] {period} total {total} {currency}{month_to_date}",
        )
        msg = mailer.build_message(
            result(partial=True),
            s,
            ["a@infineum.com"],
            cc=["c@infineum.com"],
            bcc=["d@infineum.com"],
        )
        self.assertEqual(
            msg["Subject"],
            "[AI Platform chargeback] 2026-11 total 1,230.00 GBP (month to date)",
        )
        self.assertEqual(
            msg["From"], "AI Platform FinOps <finops-reports@infineum.com>"
        )
        self.assertEqual(
            (msg["Cc"], msg["Bcc"], msg["Reply-To"]),
            ("c@infineum.com", "d@infineum.com", "finops@infineum.com"),
        )
        text = self.body(msg)
        self.assertTrue(text.startswith("Monthly figures below."))
        self.assertIn("Questions: finops@infineum.com", text)
        self.assertNotIn(mailer.DEFAULT_FOOTER, text)

    def test_notes_limit_and_zero(self):
        warnings = [f"note {i}" for i in range(12)]
        text = self.body(
            mailer.build_message(
                result(warnings=warnings), settings(max_notes=3), ["a@infineum.com"]
            )
        )
        self.assertIn("Notes (12):", text)
        self.assertIn("and 9 more", text)
        self.assertNotIn("note 3", text)
        text = self.body(
            mailer.build_message(
                result(warnings=warnings), settings(max_notes=0), ["a@infineum.com"]
            )
        )
        self.assertIn("Notes: 12, listed in the workbook's Notes sheet.", text)
        self.assertNotIn("note 0", text)

    def test_without_attachment_explains_why(self):
        msg = mailer.build_message(
            result(),
            settings(),
            ["a@infineum.com"],
            attach=False,
            no_attachment_reason="attachments are switched off",
        )
        self.assertEqual(list(msg.iter_attachments()), [])
        self.assertIn("not attached (attachments are switched off)", self.body(msg))

    def test_html_escapes_text(self):
        msg = mailer.build_message(
            result(warnings=["<script>x</script>"]),
            settings(intro="<b>hi</b>"),
            ["a@infineum.com"],
        )
        html = self.body(msg, "html")
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;b&gt;hi&lt;/b&gt;", html)


class Sending(unittest.TestCase):
    def setUp(self):
        FakeSMTP.instances = []
        self.msg = mailer.build_message(result(), settings(), ["a.b@infineum.com"])
        self.waits = []

    def send(self, s, cls=FakeSMTP, ssl_cls=FakeSMTP):
        return mailer.send(
            self.msg, s, smtp_cls=cls, smtp_ssl_cls=ssl_cls, sleep=self.waits.append
        )

    def test_starttls_with_login_and_connection_settings(self):
        self.send(
            settings(
                username="u", password="p", timeout=45, ehlo_name="finops.infineum.com"
            )
        )
        conn = FakeSMTP.instances[0]
        self.assertEqual(
            conn.calls, ["ehlo", "starttls", "ehlo", "login", "send_message", "quit"]
        )
        self.assertEqual(
            (conn.timeout, conn.local_hostname, conn.login_args),
            (45, "finops.infineum.com", ("u", "p")),
        )

    def test_modes(self):
        self.send(settings(security="ssl", port=465), cls=None)
        self.assertEqual(FakeSMTP.instances[-1].calls, ["ehlo", "send_message", "quit"])
        self.assertIsNotNone(FakeSMTP.instances[-1].context)
        self.send(settings(security="none", port=25))
        self.assertNotIn("starttls", FakeSMTP.instances[-1].calls)
        self.assertNotIn("login", FakeSMTP.instances[-1].calls)

    def test_temporary_errors_are_retried_with_growing_waits(self):
        cls = scripted(
            {"ehlo": smtplib.SMTPServerDisconnected("dropped")},
            {"send_message": smtplib.SMTPDataError(451, b"try later")},
        )
        self.send(settings(retries=2, retry_delay=5), cls=cls)
        self.assertEqual(len(FakeSMTP.instances), 3)
        self.assertEqual(self.waits, [5, 10])
        self.assertEqual(len(FakeSMTP.instances[-1].sent), 1)

    def test_permanent_errors_are_not_retried(self):
        cls = scripted(
            {"login": smtplib.SMTPAuthenticationError(535, b"bad credentials")}
        )
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            self.send(settings(username="u", password="bad", retries=3), cls=cls)
        self.assertEqual((len(FakeSMTP.instances), self.waits), (1, []))
        self.assertTrue(FakeSMTP.instances[0].closed)

    def test_retries_give_up_after_the_limit(self):
        cls = scripted(*[{"ehlo": ConnectionRefusedError("refused")}] * 5)
        with self.assertRaises(ConnectionRefusedError):
            self.send(settings(retries=1), cls=cls)
        self.assertEqual((len(FakeSMTP.instances), self.waits), (2, [5.0]))

    def test_failure_after_acceptance_is_not_retried(self):
        cls = scripted({"quit": smtplib.SMTPServerDisconnected("gone")})
        self.assertEqual(self.send(settings(), cls=cls), {})
        self.assertEqual(len(FakeSMTP.instances), 1)  # no duplicate email

    def test_refused_recipients_are_returned(self):
        def refusing(*a, **k):
            return FakeSMTP(
                *a, refuse={"a.b@infineum.com": (550, b"no such user")}, **k
            )

        self.assertEqual(
            list(self.send(settings(), cls=refusing)), ["a.b@infineum.com"]
        )


if __name__ == "__main__":
    unittest.main()
