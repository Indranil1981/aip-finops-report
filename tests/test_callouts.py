"""Everything wrong in the tags or worth knowing about the policy is called out in the report (Notes), never fixed.
Tag checks follow the AI Platform Resource Tagging Standard v1.0, whose allowed values rules.json carries."""

import io
import random
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import _paths  # noqa: F401
from chargeback.config import Rules
from chargeback.engine import build_report
from chargeback.environments import likely_environment
from chargeback.focus import CostRow
from report import mailer, workbook
from report.service import _environment_findings

RULES = Rules.load(Path(__file__).resolve().parents[1] / "api" / "rules.json")
TODAY = date(2026, 12, 15)
GOOD = {
    "platform": "aip",
    "environment": "dev",
    "owner": "x@infineum.com",
    "criticality": "low",
    "dataclassification": "confidential",
    "supportgroup": "dna-run-team",
    "lifecyclestatus": "build",
    "service": "app-runtime",
    "sharedresource": "false",
}


def with_rows(read: tuple, extra: list) -> tuple:
    """The export as read, with extra cost rows (they're in the report, as if the export had them)."""
    rows, check = read
    return rows + extra, check


def row(cost, name, rid=None, rg="rg-azeu-aip-acc-dev", **tags):
    merged = dict(GOOD, **tags)
    merged = {k: v for k, v in merged.items() if v is not None}
    return CostRow(
        "2026-12",
        cost,
        "USD",
        "sub",
        rid or f"/r/{name}",
        name,
        "type",
        "svc",
        rg,
        "Usage",
        merged,
    )


def acc(cost, name, **tags):
    return row(cost, name, workloadid="acc", costcenter="CC-ACC", **tags)


def platform(cost, name, **tags):
    tags = dict(
        dict(
            workloadid="platform-shared",
            costcenter="CC-AIP",
            sharedresource="true",
            chargebackmodel="shared-consumption",
        ),
        **tags,
    )
    return row(cost, name, rg="rg-azeu-aip-shd-dev", **tags)


def findings(*rows, usage=None):
    return build_report(list(rows), RULES, "2026-12", usage or {}, today=TODAY)[
        "tagFindings"
    ]


def one(lines, text):
    found = [x for x in lines if text in x]
    assert len(found) == 1, f"expected one line containing {text!r}, got {lines}"
    return found[0]


class CompliantTagsAreQuiet(unittest.TestCase):
    def test_no_findings_for_tags_that_follow_the_standard(self):
        self.assertEqual(
            findings(
                acc(10, "ca-azeu-aip-acc-cae-agt-dev", agentid="cae"),
                row(
                    3,
                    "func-azeu-aip-finops-dev",
                    workloadid="finops",
                    costcenter="CC-FIN",
                    lifecyclestatus="pilot",
                    expirydate="2027-03-31",
                    managedby="terraform:infineum-aip-spoke-iac",
                ),
                platform(
                    5,
                    "srch-azeu-aip-shd-aif-dev",
                    service="knowledge-retrieval",
                    managedby="manual",
                ),
            ),
            [],
        )


class TagValuesAgainstTheStandard(unittest.TestCase):
    def test_values_outside_the_allowed_lists(self):
        lines = findings(
            acc(1, "a-dev", criticality="urgent"),
            acc(2, "b-dev", service="devops"),
            acc(3, "c-dev", environment="development"),
        )
        self.assertIn(
            "(tagging standard v1.0, section 4.7: critical, high, medium, low)",
            one(lines, "criticality = 'urgent'"),
        )
        self.assertIn(
            "section 4.3:", one(lines, "Tag service = 'devops' isn't an allowed value")
        )
        allowed = ", ".join(RULES.tag_standard["allowedValues"]["environment"])
        self.assertIn(
            f"section 4.4: {allowed}",
            one(lines, "Tag environment = 'development' isn't an allowed value"),
        )
        self.assertEqual(
            allowed, "dev, qa, prod"
        )  # the platform's environments, nothing else
        self.assertEqual(
            RULES.tag_standard["expiryRequiredFor"]["environment"], []
        )  # no sandbox, so no sandbox rule

    def test_upper_case_values(self):
        self.assertIn(
            "should be lower case (tagging standard v1.0, section 4.10)",
            one(
                findings(acc(1, "a-dev", lifecyclestatus="Build")),
                "lifecyclestatus = 'Build'",
            ),
        )

    def test_unregistered_use_case_and_unknown_agents(self):
        lines = findings(
            row(4, "x-dev", workloadid="tst", costcenter="CC-T"),
            acc(1, "a-dev", agentid="xyz"),
            row(2, "f-dev", workloadid="finops", costcenter="CC-FIN", agentid="abc"),
        )
        self.assertIn(
            "section 4.2: acc, finops, platform-shared",
            one(lines, "Tag workloadid = 'tst'"),
        )
        self.assertIn(
            "section 4.15: cae, trc",
            one(lines, "agentid = 'xyz' isn't an agent of use case 'acc'"),
        )
        self.assertIn(
            "none registered",
            one(lines, "agentid = 'abc' isn't an agent of use case 'finops'"),
        )

    def test_platform_cost_centre(self):
        line = one(
            findings(
                platform(404.41, "aml-azeu-aip-shd-dev", costcenter="dna"),
                platform(63.21, "srch-x-dev"),
            ),
            "carry costcenter 'dna'",
        )
        self.assertIn(
            "section 5.1 requires CC-AIP. 404.41 on 1 resource(s): aml-azeu-aip-shd-dev.",
            line,
        )

    def test_tags_that_contradict_each_other(self):
        lines = findings(
            platform(1, "p-dev", sharedresource="false"),
            acc(2, "a-dev", sharedresource="true"),
            acc(3, "b-dev", chargebackmodel="shared-consumption"),
            acc(4, "c-prod", environment="dev"),
        )
        one(lines, "sharedresource = 'false' contradicts workloadid 'platform-shared'")
        one(lines, "sharedresource = 'true' contradicts workloadid 'acc'")
        one(lines, "chargebackmodel = 'shared-consumption' is set on use case 'acc'")
        one(
            lines,
            "environment = 'dev' contradicts the resource name, which ends in -prod",
        )

    def test_expiry_dates(self):
        lines = findings(
            acc(1, "a-dev", lifecyclestatus="pilot"),
            acc(2, "b-dev", expirydate="31/03/2027"),
            acc(3, "c-dev", expirydate="2026-12-01"),
            acc(4, "d-dev", expirydate="2027-01-31"),
        )
        one(
            lines,
            "No expirydate, which is required for 'pilot' resources (tagging standard v1.0, section 4.13)",
        )
        one(lines, "expirydate = '31/03/2027' isn't a date in YYYY-MM-DD form")
        self.assertIn(
            "3.00 on 1 resource(s): c-dev",
            one(lines, "Expiry date 2026-12-01 has passed"),
        )
        self.assertFalse(
            [x for x in lines if "2027-01-31" in x]
        )  # a future date is fine

    def test_owner_and_managedby_formats(self):
        lines = findings(
            acc(1, "a-dev", owner="X@Infineum.com"),
            acc(2, "b-dev", owner="not-an-email"),
            acc(3, "c-dev", managedby="terraform"),
            acc(4, "d-dev", managedby="manual"),
        )
        one(lines, "owner = 'X@Infineum.com' isn't a lower-case email address")
        one(lines, "owner = 'not-an-email' isn't a lower-case email address")
        one(lines, "managedby = 'terraform' isn't <tool>:<repository> or manual")

    def test_one_line_per_problem_with_its_cost_and_resources(self):
        line = one(
            findings(
                acc(1.5, "b-dev", service="devops"),
                acc(2.25, "a-dev", service="devops"),
            ),
            "'devops'",
        )
        self.assertTrue(line.endswith("3.75 on 2 resource(s): a-dev, b-dev."))


_RNG = random.Random(
    1216
)  # generated amounts: no figure from a real report is kept in the tests
CHILD_COST, QA_COST, PROD_COST, DEVOPS_COST = (
    round(_RNG.uniform(0.5, 300), 2) for _ in range(4)
)


class EnvironmentCallOuts(unittest.TestCase):
    SUMMARY = {
        "otherEnvironments": {"prod": PROD_COST, "qa": QA_COST},
        "noEnvironmentLikely": [
            {
                "resource": "srch-azeu-aip-acc-aif-dev/foundry-embedding-private-link",
                "environment": "dev",
                "where": "parent srch-azeu-aip-acc-aif-dev",
                "cost": CHILD_COST,
            }
        ],
    }

    def test_environments_the_standard_does_not_list(self):
        """QA and PROD have their own reports, which call out their own environment: the DEV report says nothing about
        them. A value that is none of DEV, QA and PROD belongs to no report, so it is called out."""
        lines = _environment_findings("dev", self.SUMMARY, RULES)
        self.assertFalse([x for x in lines if "'qa'" in x or "'prod'" in x])
        self.assertFalse(
            [
                x
                for x in _environment_findings(
                    "qa", self.SUMMARY, RULES
                )  # qa is in the standard
                if x.startswith("This report's environment")
            ]
        )
        odd = dict(
            self.SUMMARY,
            otherEnvironments={**self.SUMMARY["otherEnvironments"], "staging": 4.5},
        )
        self.assertTrue(
            any("'staging'" in x for x in _environment_findings("dev", odd, RULES))
        )
        # if the standard ever dropped an environment, that environment's report would say so
        std = dict(
            RULES.tag_standard,
            allowedValues={
                **RULES.tag_standard["allowedValues"],
                "environment": ["dev", "prod"],
            },
        )
        without_qa = replace(RULES, tag_standard=std)
        self.assertTrue(
            any(
                x.startswith("This report's environment 'qa'")
                for x in _environment_findings("qa", self.SUMMARY, without_qa)
            )
        )

    def test_a_child_resource_that_looks_like_this_environment(self):
        lines = _environment_findings("dev", self.SUMMARY, RULES)
        self.assertIn(
            "srch-azeu-aip-acc-aif-dev/foundry-embedding-private-link has no environment tag, but its parent "
            f"srch-azeu-aip-acc-aif-dev ends in -dev: its {CHILD_COST:.2f} was left out of this DEV report "
            "(tagging standard v1.0, section 4.4).",
            lines,
        )

    def test_called_as_the_service_calls_it(self):
        """The service passes the environment in upper case ("DEV", for display): no false finding about DEV itself,
        and the likely-DEV resources are still found."""
        lines = _environment_findings("DEV", self.SUMMARY, RULES)
        self.assertFalse(
            [x for x in lines if x.startswith("This report's environment")]
        )
        self.assertTrue(
            [
                x
                for x in lines
                if "foundry-embedding-private-link has no environment tag" in x
            ]
        )

    def test_where_the_hint_comes_from(self):
        child = row(
            1,
            "srch-a-dev/link",
            rid="/subscriptions/s/resourceGroups/rg-x/providers/Microsoft.Search/searchServices/"
            "srch-a-dev/sharedPrivateLinkResources/link",
            rg="rg-x",
        )
        grouped = row(
            1,
            "thing",
            rid="/subscriptions/s/resourceGroups/rg-azeu-aip-shd-dev/providers/Microsoft.X/y/thing",
            rg="rg-azeu-aip-shd-dev",
        )
        org = row(
            1,
            "dtaiplatform",
            rid="/subscriptions/s/providers/Microsoft.VisualStudio/organizations/dtaiplatform",
            rg="",
        )
        self.assertEqual(likely_environment(child), ("dev", "parent srch-a-dev"))
        self.assertEqual(
            likely_environment(grouped), ("dev", "resource group rg-azeu-aip-shd-dev")
        )
        self.assertEqual(likely_environment(org), (None, ""))
        named = row(
            1, "srch-b-qa/link", rid="/r/no-provider-path", rg=""
        )  # the parent only in the name
        self.assertEqual(likely_environment(named), ("qa", "parent srch-b-qa"))

    def test_more_than_ten_likely_resources_are_counted(self):
        summary = {
            "otherEnvironments": {},
            "noEnvironmentLikely": [
                {
                    "resource": f"r{i}",
                    "environment": "dev",
                    "where": "resource group rg-x-dev",
                    "cost": 1.0,
                }
                for i in range(12)
            ],
        }
        lines = _environment_findings("DEV", summary, RULES)
        self.assertEqual(len(lines), 11)
        self.assertEqual(
            lines[-1],
            "2 more resource(s) without an environment tag look like DEV in the same way.",
        )


class EndToEndThroughTheService(unittest.TestCase):
    """The call-outs as the Function App produces them: a real export on disk, plus rows for QA, a child resource with
    no environment under a DEV parent, and the DevOps organisation, through service.generate."""

    def test_environment_and_policy_call_outs(self):
        import shutil
        import tempfile
        from unittest import mock

        import factories
        from chargeback.config import Settings
        from chargeback.store import LocalStore
        from report import service

        tmp = tempfile.mkdtemp()
        try:
            factories.write(Path(tmp), "2026-12", 10, second_use_case=False)
            child_id = (
                "/subscriptions/s/resourceGroups/rg-azeu-aip-acc-dev/providers/Microsoft.Search/searchServices/"
                "srch-azeu-aip-acc-aif-dev/sharedPrivateLinkResources/foundry-embedding-private-link"
            )
            extra = [
                CostRow(
                    "2026-12",
                    QA_COST,
                    "GBP",
                    "sub",
                    "/r/cosmos-azeu-aip-shd-aif-qa",
                    "cosmos-azeu-aip-shd-aif-qa",
                    "t",
                    "svc",
                    "rg-azeu-aip-shd-qa",
                    "Usage",
                    {},
                ),
                CostRow(
                    "2026-12",
                    CHILD_COST,
                    "GBP",
                    "sub",
                    child_id,
                    "srch-azeu-aip-acc-aif-dev/foundry-embedding-private-link",
                    "t",
                    "Virtual Network",
                    "rg-azeu-aip-acc-dev",
                    "Usage",
                    {},
                ),
                CostRow(
                    "2026-12",
                    DEVOPS_COST,
                    "GBP",
                    "sub",
                    "/subscriptions/s/providers/Microsoft.VisualStudio/"
                    "organizations/dtaiplatform",
                    "dtaiplatform",
                    "t",
                    "Azure DevOps",
                    "",
                    "Usage",
                    {},
                ),
            ]
            real = service.read_export
            with mock.patch.object(
                service,
                "read_export",
                side_effect=lambda *a, **k: with_rows(real(*a, **k), extra),
            ):
                rep = service.generate(
                    LocalStore(tmp),
                    Settings(report_environment="dev"),
                    RULES,
                    "month-to-date",
                    today=date(2026, 12, 11),
                ).report
        finally:
            shutil.rmtree(tmp)
        self.assertFalse(
            [x for x in rep["tagFindings"] if x.startswith("This report's environment")]
        )
        self.assertFalse(
            [x for x in rep["tagFindings"] if "'qa'" in x]
        )  # QA's own report covers QA
        # the environments are divided by resource group: the untagged child in rg-azeu-aip-acc-dev is DEV, and its
        # missing tags are called out in this report
        missing = [
            r["resource"]
            for f in rep["tagFindingTable"]
            if f["finding"].startswith("Missing mandatory tag")
            for r in f["resources"]
        ]
        self.assertIn(
            "srch-azeu-aip-acc-aif-dev/foundry-embedding-private-link", missing
        )
        self.assertNotIn(
            "cosmos-azeu-aip-shd-aif-qa", missing
        )  # in rg-azeu-aip-shd-qa: QA
        self.assertIn(
            "It appears in no environment's report, so it is charged to no one.",
            one(rep["policy"], f"dtaiplatform (Azure DevOps, {DEVOPS_COST:.2f})"),
        )


class PolicyCallOuts(unittest.TestCase):
    def test_a_use_case_never_pays_for_a_resource_it_doesnt_use(self):
        """The principle: each use case pays its measured share of a shared resource, and nothing for one it doesn't
        use. FinOps is a use case like any other; usage that isn't recorded is kept by the platform, with the reason."""
        rows = [
            acc(30, "ca-acc-dev"),
            row(10, "func-finops-dev", workloadid="finops", costcenter="CC-FIN"),
            platform(40, "cosmos-x", service="data-platform"),
            platform(20, "srch-x", service="knowledge-retrieval"),
        ]
        usage = {
            "cosmos-x": {
                "signal": "Cosmos DB billed throughput",
                "units": {"aip-acc/acc-trc": 100},
            }
        }
        rep = build_report(rows, RULES, "2026-12", usage, today=TODAY)
        shares = {s["workloadid"]: s["sharedShare"] for s in rep["statement"]}
        self.assertEqual(
            shares, {"acc": 40.0, "finops": 0.0}
        )  # finops uses neither: it pays nothing
        self.assertIn(
            "Kept by the platform: 20.00 of shared cost on 1 resource(s) whose usage per consumer isn't "
            "recorded (largest: srch-x 20.00). Each reason is on Shared chargeback.",
            one(rep["policy"], "Kept by the platform"),
        )
        usage["cosmos-x"]["units"]["aip-finops/finops-state"] = (
            25  # now finops uses a quarter of Cosmos DB
        )
        shares = {
            s["workloadid"]: s["sharedShare"]
            for s in build_report(rows, RULES, "2026-12", usage, today=TODAY)[
                "statement"
            ]
        }
        self.assertEqual(
            shares, {"acc": 32.0, "finops": 8.0}
        )  # 100 : 25 of 40, exactly its usage

    def test_unattributed_cost_is_charged_to_no_one(self):
        rows = [acc(10, "ca-acc-dev"), row(4.5, "untagged-thing", workloadid=None)]
        one(
            build_report(rows, RULES, "2026-12", {}, today=TODAY)["policy"],
            "Unattributed cost of 4.50 (resources without a valid workloadid) isn't charged to any use case",
        )

    def test_a_use_case_charged_only_through_usage_and_not_registered(self):
        rules = replace(
            RULES, usage_mapping=RULES.usage_mapping + [("tst-", "tst", "")]
        )  # mapped, but not registered
        rows = [
            acc(10, "ca-acc-dev"),
            platform(30, "cosmos-x", service="data-platform"),
        ]
        usage = {
            "cosmos-x": {
                "signal": "Cosmos DB",
                "units": {"aip-tst/tst-telemetry": 100, "aip-acc/acc-trc": 100},
            }
        }
        findings = build_report(rows, rules, "2026-12", usage, today=TODAY)[
            "tagFindings"
        ]
        self.assertIn(
            "It isn't a registered use case in tagging standard v1.0 (section 4.2: acc, finops).",
            one(findings, "Use case 'tst' is charged"),
        )


class MethodParts(unittest.TestCase):
    def test_no_parts_for_a_resource_without_cost(self):
        from chargeback.engine import _method_parts

        self.assertEqual(_method_parts(0.0, [("charged by usage", 1.0)]), [])
        self.assertEqual(
            _method_parts(
                10.0, [("charged by usage", 8.79), ("kept by the platform", 1.21)]
            ),
            [
                {"label": "charged by usage", "percent": 87.9},
                {"label": "kept by the platform", "percent": 12.1},
            ],
        )


class NotesSheet(unittest.TestCase):
    def test_figure_first_then_only_warnings_and_policy(self):
        import openpyxl

        rep = build_report(
            [
                acc(10, "a-dev", service="devops"),
                platform(5, "p-dev", costcenter="dna"),
            ],
            RULES,
            "2026-12",
            {},
            today=TODAY,
        )
        book = openpyxl.load_workbook(
            io.BytesIO(workbook.build(rep, "December 2026", True))
        )
        ws = book["Notes"]
        titles = [ws.cell(r, 1).value for r in range(1, 80) if ws.cell(r, 1).value]
        for title in ("Where the cost went", "Warnings", "Policy"):
            self.assertIn(title, titles)
        for gone in (
            "Open decisions",
            "Not checked by this report",
            "Direct cost",
            "Rounding",
        ):
            self.assertNotIn(gone, titles)  # in the README now
        self.assertFalse(
            any(str(t).startswith("Tag findings") for t in titles)
        )  # on Tag compliance now
        self.assertEqual(len(ws._charts), 1)  # the figure
        total_row = next(r for r in range(1, 40) if ws.cell(r, 1).value == "Total")
        self.assertEqual(
            ws.cell(total_row, 2).value, f"=SUM(B8:B{total_row - 1})"
        )  # adds up to the report's total
        amounts = [ws.cell(r, 2).value for r in range(8, total_row)]
        self.assertEqual(round(sum(amounts), 2), rep["totals"]["total"])
        compliance = book["Tag compliance"]
        found = {
            tuple(compliance.cell(r, c).value for c in (1, 2, 3)) for r in range(11, 40)
        }
        self.assertIn(
            ("Value not in the standard", "service", "devops"), found
        )  # one row per finding
        self.assertIn(
            ("Platform resource with a use case's cost centre", "costcenter", "dna"),
            found,
        )
        everything = [
            str(c.value)
            for sheet in book.worksheets
            for r in sheet.iter_rows()
            for c in r
            if c.value
        ]
        self.assertFalse(
            any("Owner:" in t for t in everything)
        )  # no open decisions anywhere


class Email(unittest.TestCase):
    def test_the_email_doesnt_list_or_count_the_notes(self):
        report = {
            "totals": {
                "total": 1.0,
                "chargedToUseCases": 1.0,
                "sharedPool": 0.0,
                "platformBaseline": 0.0,
                "unattributed": 0.0,
            },
            "reconciles": True,
            "warnings": ["w"],
            "currency": "GBP",
            "tagFindings": ["a", "b"],
            "policy": ["c"],
        }
        result = SimpleNamespace(
            report=report,
            period="2026-12",
            period_label="December 2026",
            partial=True,
            file_name="aip-chargeback-dev-2026-12.xlsx",
            content=b"PK\x03\x04x",
        )
        settings = mailer.MailSettings(
            host="smtp.example",
            port=587,
            security="starttls",
            sender="r@infineum.com",
            recipients=("a@infineum.com",),
            allowed_domains=("infineum.com",),
        )
        body = (
            mailer.build_message(result, settings, ["a@infineum.com"])
            .get_body(preferencelist=("plain",))
            .get_content()
        )
        for absent in (
            "Also in the Notes sheet",
            "tag finding",
            "policy note",
            "open decision",
            "Notes (",
        ):
            self.assertNotIn(absent, body)
        self.assertIn("The full workbook, with every detail, is attached.", body)


if __name__ == "__main__":
    unittest.main()
