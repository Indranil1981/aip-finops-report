"""Every failure gets a clear answer: explained storage, identity, network, file and configuration errors."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
import factories
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import endpoints, service
from report.errors import ExplainingStore, ReportError, explain_storage

ROOT = Path(__file__).resolve().parents[1]
RULES = factories.demo_rules_file()


# Stand-ins named like Azure's exceptions (azure.core.exceptions, azure.identity), with the same attributes.
class HttpResponseError(Exception):
    def __init__(self, status=None, code=""):
        super().__init__(f"{status} {code}")
        self.status_code, self.error_code = status, code


class ResourceNotFoundError(HttpResponseError):
    def __init__(self, code="ContainerNotFound"):
        super().__init__(404, code)


class ClientAuthenticationError(HttpResponseError):
    pass


class CredentialUnavailableError(ClientAuthenticationError):
    pass


class ServiceRequestError(Exception):
    pass


class FailingStore:
    def __init__(self, on_list=None, on_read=None, inner=None):
        self.on_list, self.on_read, self.inner = on_list, on_read, inner

    def list(self, prefix=""):
        if self.on_list:
            raise self.on_list
        return self.inner.list(prefix)

    def read_bytes(self, name):
        if self.on_read:
            raise self.on_read
        return self.inner.read_bytes(name)


class ExplainStorage(unittest.TestCase):
    def kind(self, exc, action="list"):
        return explain_storage(
            exc, "https://azeuaipfinopsdev.blob.core.windows.net", "exports", action
        )

    def test_each_failure_gets_its_kind_status_and_hint(self):
        cases = [
            (
                ResourceNotFoundError(),
                "list",
                "storage-not-found",
                500,
                "EXPORTS_CONTAINER",
            ),
            (ResourceNotFoundError("BlobNotFound"), "read", "export-changing", 503, ""),
            (
                HttpResponseError(403, "AuthorizationPermissionMismatch"),
                "list",
                "storage-access",
                500,
                "Storage Blob Data Reader",
            ),
            (
                HttpResponseError(403, "AuthorizationFailure"),
                "list",
                "storage-access",
                500,
                "networking",
            ),
            (CredentialUnavailableError(), "list", "identity", 500, "Identity"),
            (
                ServiceRequestError("Name or service not known"),
                "list",
                "storage-network",
                503,
                "private endpoint",
            ),
            (
                TimeoutError("timed out"),
                "read",
                "storage-network",
                503,
                "private endpoint",
            ),
            (HttpResponseError(500, "InternalError"), "list", "storage", 502, ""),
            (RuntimeError("odd"), "list", "storage", 500, ""),
        ]
        for exc, action, kind, status, hint in cases:
            e = self.kind(exc, action)
            self.assertEqual((e.kind, e.status), (kind, status), type(exc).__name__)
            self.assertIn(hint, e.hint, type(exc).__name__)
            self.assertTrue(e.message.endswith((".", ")")), e.message)

    def test_messages_name_the_container_and_account(self):
        e = self.kind(ResourceNotFoundError())
        self.assertIn("'exports'", e.message)
        self.assertIn("azeuaipfinopsdev", e.message)

    def test_explaining_store_passes_results_and_wraps_failures(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        Path(tmp, "a.csv").write_text("x")
        store = ExplainingStore(LocalStore(tmp), "acct", "exports")
        self.assertEqual([b.name for b in store.list("")], ["a.csv"])
        self.assertEqual(store.read_bytes("a.csv"), b"x")
        bad = ExplainingStore(
            FailingStore(on_list=ServiceRequestError("dns")), "acct", "exports"
        )
        with self.assertRaises(ReportError) as ctx:
            bad.list("")
        self.assertEqual(ctx.exception.kind, "storage-network")
        self.assertIsInstance(
            ctx.exception.__cause__, ServiceRequestError
        )  # the original is kept for logs


class GenerateWithFailures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        factories.write(Path(self.tmp), "2026-11", 30)
        self.settings = Settings(
            exports_account_url="https://acct.blob.core.windows.net",
            exports_prefix="aip",
        )
        self.rules = Rules.load(RULES)

    def generate(self, store):
        from datetime import date

        return service.generate(
            store, self.settings, self.rules, "2026-11", today=date(2026, 12, 9)
        )

    def test_storage_failures_arrive_explained(self):
        for store, kind in (
            (FailingStore(on_list=ResourceNotFoundError()), "storage-not-found"),
            (
                FailingStore(
                    on_list=HttpResponseError(403, "AuthorizationPermissionMismatch")
                ),
                "storage-access",
            ),
            (
                FailingStore(
                    on_read=ServiceRequestError("x"), inner=LocalStore(self.tmp)
                ),
                "storage-network",
            ),
        ):
            with self.assertRaises(ReportError) as ctx:
                self.generate(store)
            self.assertEqual(ctx.exception.kind, kind)

    def test_a_damaged_export_file_is_named_by_period(self):
        part = next(Path(self.tmp).rglob("*.csv.gz"))
        part.write_bytes(b"this is not gzip")
        with self.assertRaises(ReportError) as ctx:
            self.generate(LocalStore(self.tmp))
        self.assertEqual(ctx.exception.kind, "export-file")
        self.assertIn("2026-11", ctx.exception.message)

    def test_no_data_is_still_no_data(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty)
        with self.assertRaises(service.NoData):
            self.generate(LocalStore(empty))

    def test_a_healthy_export_still_builds(self):
        self.assertTrue(self.generate(LocalStore(self.tmp)).report["reconciles"])


class UsageCollectionFailure(unittest.TestCase):
    def test_a_failed_collection_gives_a_short_note_and_logs_details(self):
        from datetime import date

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        factories.write(Path(tmp), "2026-11", 30)

        def broken(settings, period):
            raise ServiceRequestError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] long\nmulti-line {json}"
            )

        with self.assertLogs("aip.finops.report", "WARNING") as logs:
            res = service.generate(
                LocalStore(tmp),
                Settings(exports_prefix="aip"),
                Rules.load(RULES),
                "2026-11",
                today=date(2026, 12, 9),
                usage_collector=broken,
            )
        note = next(w for w in res.report["warnings"] if w.startswith("Measured usage"))
        self.assertEqual(
            note,
            "Measured usage not collected (the company proxy's certificate isn't trusted; add it to api/certs); "
            "the platform keeps the shared costs that need it this month.",
        )
        self.assertTrue(
            any("CERTIFICATE_VERIFY_FAILED" in line for line in logs.output)
        )


class Configuration(unittest.TestCase):
    def test_missing_or_invalid_settings_are_named(self):
        base = {
            "EXPORTS_ACCOUNT_URL": "https://acct.blob.core.windows.net",
            "RULES_PATH": str(RULES),
        }
        for env, words in (
            ({**base, "EXPORTS_ACCOUNT_URL": ""}, "EXPORTS_ACCOUNT_URL is missing"),
            (
                {**base, "EXPORTS_ACCOUNT_URL": "acct.blob.core.windows.net"},
                "must start with https://",
            ),
            ({**base, "MONTHS_TO_BUILD": "two"}, "invalid value"),
            ({**base, "RULES_PATH": "/nowhere/rules.json"}, "couldn't be loaded"),
        ):
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ReportError) as ctx:
                    service.load_config()
            self.assertEqual(ctx.exception.kind, "configuration")
            self.assertIn(words, ctx.exception.message)

    def test_valid_settings_load(self):
        with mock.patch.dict(
            os.environ,
            {
                "EXPORTS_ACCOUNT_URL": "https://acct.blob.core.windows.net",
                "RULES_PATH": str(RULES),
            },
            clear=True,
        ):
            settings, rules = service.load_config()
        self.assertEqual(settings.exports_container, "exports")

    def test_a_store_that_cannot_open_is_explained(self):
        def broken(url, container):
            raise ValueError("bad account URL")

        with self.assertRaises(ReportError) as ctx:
            service._blob_store(broken, Settings(exports_account_url="https://x"))
        self.assertEqual(ctx.exception.kind, "configuration")


class EndpointAnswers(unittest.TestCase):
    def body(self, r):
        return json.loads(r.body)

    def test_report_returns_explained_errors_as_json(self):
        def gen(spec):
            raise ReportError(
                "The export container 'exports' doesn't exist.",
                500,
                "Check EXPORTS_CONTAINER.",
                "storage-not-found",
            )

        with self.assertLogs("aip.finops.report", "ERROR"):
            r = endpoints.report({}, {}, generate=gen)
        self.assertEqual(r.status, 500)
        self.assertEqual(
            self.body(r),
            {
                "error": "The export container 'exports' doesn't exist.",
                "kind": "storage-not-found",
                "hint": "Check EXPORTS_CONTAINER.",
            },
        )

    def test_unexpected_errors_still_get_a_clear_json_answer(self):
        def gen(spec):
            raise KeyError("totals")

        with self.assertLogs("aip.finops.report", "ERROR") as logs:
            r = endpoints.report({}, {}, generate=gen)
        self.assertEqual(r.status, 500)
        self.assertEqual(self.body(r)["kind"], "unexpected")
        self.assertIn("KeyError", self.body(r)["error"])
        self.assertTrue(
            any("Traceback" in line or "KeyError" in line for line in logs.output)
        )

    def test_send_returns_explained_and_unexpected_errors(self):
        def explained(spec, recipients=None):
            raise ReportError("Network.", 503, kind="storage-network")

        def odd(spec, recipients=None):
            raise ZeroDivisionError()

        with self.assertLogs("aip.finops.report", "ERROR"):
            self.assertEqual(
                endpoints.send({}, {}, sender=explained, env={}).status, 503
            )
            r = endpoints.send({}, {}, sender=odd, env={})
        self.assertEqual((r.status, self.body(r)["kind"]), (500, "unexpected"))

    def test_every_error_answer_has_a_kind(self):
        from report.periods import PeriodError

        def gen(spec):
            raise PeriodError("bad period")

        self.assertEqual(
            self.body(endpoints.report({}, {}, generate=gen))["kind"], "period"
        )

    def test_scheduled_logs_the_reason_and_still_fails(self):
        def explained(spec):
            raise ReportError(
                "Access refused.", 500, "Grant the role.", "storage-access"
            )

        with (
            self.assertLogs("aip.finops.report", "ERROR") as logs,
            self.assertRaises(ReportError),
        ):
            endpoints.scheduled(sender=explained, env={})
        self.assertTrue(
            any(
                "storage-access" in line and "Grant the role." in line
                for line in logs.output
            )
        )

        def odd(spec):
            raise RuntimeError("boom")

        with (
            self.assertLogs("aip.finops.report", "ERROR"),
            self.assertRaises(RuntimeError),
        ):
            endpoints.scheduled(sender=odd, env={})


if __name__ == "__main__":
    unittest.main()
