"""The email for business stakeholders: one page, two columns, plain words and each figure once. The month and whether
the figures match the Azure bill; four headline figures; cost by use case beside daily cost; what the money is spent on
beside the points to note. Every detail is in the attached workbook."""

import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

import factories
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import mailer, service


def generated(reconciles=True):
    tmp = tempfile.mkdtemp()
    factories.write(Path(tmp), "2026-11", 30, second_use_case=True)
    res = service.generate(
        LocalStore(tmp),
        Settings(exports_prefix="aip"),
        Rules.load(factories.demo_rules_file()),
        "2026-11",
        today=date(2026, 12, 9),
        usage=factories.demo_usage(True),
    )
    res.report["reconciles"] = reconciles
    return res


def settings():
    return mailer.MailSettings(
        host="smtp.example",
        port=587,
        security="starttls",
        sender="finops@infineum.com",
        recipients=("a@infineum.com",),
        allowed_domains=("infineum.com",),
    )


def html_of(res):
    return (
        mailer.build_message(res, settings(), ["a@infineum.com"])
        .get_body(preferencelist=("html",))
        .get_content()
    )


class Figures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = generated().report

    def test_the_headline_figures(self):
        t = self.rep["totals"]
        self.assertEqual(
            mailer.kpis(self.rep),
            [
                ("Total cost", t["total"]),
                ("Charged to use cases", t["chargedToUseCases"]),
                (
                    "Held by the platform",
                    round(t["platformBaseline"] + t["keptByPlatform"], 2),
                ),
                (
                    "Not yet assigned",
                    round(t["awaitingMapping"] + t["unattributed"], 2),
                ),
            ],
        )
        self.assertAlmostEqual(
            sum(a for _, a in mailer.kpis(self.rep)[1:]), t["total"], places=2
        )  # the three add up

    def test_what_the_money_is_spent_on_in_plain_words(self):
        b = self.rep["breakdowns"]
        expected = {}
        for x in (
            b["byService"] + b["sharedByService"]
        ):  # the whole platform, by service
            name = mailer.SERVICE_NAMES[x["service"]]
            expected[name] = expected.get(name, 0.0) + x["cost"]
        top = mailer.top_services(self.rep)
        self.assertEqual(len(top), mailer.TOP_N)
        self.assertEqual([v for _, v in top], sorted((v for _, v in top), reverse=True))
        for name, amount in top:
            self.assertAlmostEqual(amount, expected[name], places=2)
            self.assertNotIn("-", name)  # "AI models", not "model-hosting"

    def test_the_days_add_up_to_the_total(self):
        days = self.rep["daily"]
        self.assertEqual(len(days), 30)
        self.assertEqual(
            round(sum(d["cost"] for d in days), 2), self.rep["totals"]["total"]
        )


class OnePage(unittest.TestCase):
    def test_two_columns_within_the_width(self):
        html = html_of(generated())
        self.assertEqual(2 * mailer.COLUMN_PX + mailer.GAP_PX, mailer.WIDTH)
        widths = [int(w) for w in re.findall(r"<table width='(\d+)'", html)]
        self.assertTrue(widths and max(widths) <= mailer.WIDTH)
        self.assertEqual(
            html.count(f"<td width='{mailer.COLUMN_PX}' valign='top'>"), 4
        )  # 2 rows x 2 columns
        order = [
            "Dear all,",
            "The full workbook, with every detail, is attached.",
            "<b>AI Platform cost summary</b>",
            "Total cost",
            "Charged to use cases",
            "Held by the platform",
            "Not yet assigned",
            "Cost by use case",
            "Daily cost",
            "What the money is spent on",
            "Points to note",
            "Thanks and Regards,",
        ]
        positions = [html.index(label) for label in order]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("<img", html)

    def test_plain_words_nothing_technical(self):
        html = html_of(generated())
        for technical in (
            "cosmos-",
            "srch-",
            "LAW-",
            "AIF-",
            "ACA-",
            "workloadid",
            "Tag compliance",
            "Awaiting mapping",
            "Shared chargeback",
            "reconcile",
            "model-hosting",
            "app-runtime",
            "unattributed",
        ):
            self.assertNotIn(technical, html, technical)

    def test_each_figure_once(self):
        res = generated()
        html = html_of(res)
        for _, amount in (
            mailer.kpis(res.report)
            + [(s["workloadid"], s["total"]) for s in res.report["statement"]]
            + mailer.top_services(res.report)
        ):
            money = mailer._money(amount, res.report["currency"])
            self.assertEqual(html.count(money), 1, money)
        self.assertEqual(
            html.count(res.period_label), 1
        )  # the month once, in the header

    def test_the_badge_says_whether_the_figures_match_the_bill(self):
        self.assertIn(">Matches the Azure bill</b>", html_of(generated()))
        bad = html_of(generated(reconciles=False))
        self.assertIn(">Doesn't match the Azure bill</b>", bad)
        self.assertIn("bgcolor='#C00000'", bad)

    def test_the_daily_chart_is_drawn_to_scale(self):
        res = generated()
        days = res.report["daily"]
        days[3]["cost"] = 2 * max(
            d["cost"] for d in days
        )  # one day twice as high as any other
        chart = re.search(
            r"<table class='daily'[^>]*>((?:<tr>.*?</tr>)+)</table>", html_of(res), re.S
        ).group(1)
        rows = re.findall(r"<tr>(.*?)</tr>", chart, re.S)
        self.assertEqual(len(rows), mailer.DAILY_LEVELS)
        columns = [re.findall(r"<td[^>]*>", row) for row in rows]
        self.assertTrue(all(len(c) == len(days) for c in columns))
        filled = [
            sum(
                mailer.DAILY_COLOUR in columns[r][d] for r in range(mailer.DAILY_LEVELS)
            )
            for d in range(len(days))
        ]
        self.assertEqual(
            filled[3], mailer.DAILY_LEVELS
        )  # the highest day fills its column
        self.assertEqual(
            max(filled[:3] + filled[4:]), round(mailer.DAILY_LEVELS / 2)
        )  # the others reach half

    def test_the_plain_text_carries_the_same_content(self):
        text = (
            mailer.build_message(generated(), settings(), ["a@infineum.com"])
            .get_body(preferencelist=("plain",))
            .get_content()
        )
        for heading in (
            "the figures match the Azure bill",
            "Cost by use case:",
            "Daily cost:",
            "What the money is spent on:",
            "Points to note:",
            "Thanks and Regards,",
        ):
            self.assertIn(heading, text)


if __name__ == "__main__":
    unittest.main()
