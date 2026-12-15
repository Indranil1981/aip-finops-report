import unittest
from types import SimpleNamespace as NS
from unittest import mock

import _paths  # noqa: F401
from chargeback.usage import (
    aggregate_metric,
    aggregate_rows,
    collect,
    period_bounds,
    resource_name,
)


class Aggregation(unittest.TestCase):
    def test_rows(self):
        self.assertEqual(
            aggregate_rows([("acc-docs", 3), ("acc-docs", 2), ("", 9), ("trc-x", 0)]),
            {"acc-docs": 5.0},
        )

    def test_metric_result_by_dimension(self):
        series = [
            NS(
                metadata_values={"collectionname": "trc-telemetry"},
                data=[NS(total=100), NS(total=50)],
            ),
            NS(
                metadata_values={"CollectionName": "cae-telemetry"},
                data=[NS(total=25), NS(total=None)],
            ),
            NS(metadata_values={}, data=[NS(total=999)]),
        ]
        result = NS(metrics=[NS(timeseries=series)])
        self.assertEqual(
            aggregate_metric(result, "CollectionName"),
            {"trc-telemetry": 150, "cae-telemetry": 25},
        )

    def test_period_and_names(self):
        start, end = period_bounds("2026-02")
        self.assertEqual((start.day, start.month), (1, 2))
        self.assertEqual(
            resource_name(
                "/subscriptions/x/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-a"
            ),
            "cosmos-a",
        )


class Collect(unittest.TestCase):
    def test_collect_with_fake_clients(self):
        settings = NS(
            usage_cosmos_account_ids=(
                "/subscriptions/x/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-a",
            ),
            usage_search_services=("srch-a",),
            usage_law_workspace_id="ws",
            usage_law_resource_name="LAW-A",
        )
        metrics = NS(
            query_resource=lambda *a, **k: NS(
                metrics=[
                    NS(
                        timeseries=[
                            NS(
                                metadata_values={"collectionname": "trc-telemetry"},
                                data=[NS(total=10)],
                            )
                        ]
                    )
                ]
            )
        )
        tables = {
            "search": [NS(rows=[("acc-docs", 7)])],
            "law": [NS(rows=[("/x/ca-azeu-aip-acc-cae-agt-dev", 1024)])],
        }
        logs = NS(
            query_workspace=lambda ws, q, timespan: NS(
                tables=tables["search" if "MICROSOFT.SEARCH" in q else "law"]
            )
        )
        usage, notes = collect(settings, "2026-11", metrics, logs)
        self.assertEqual(usage["cosmos-a"]["units"], {"trc-telemetry": 10})
        self.assertEqual(usage["srch-a"]["units"], {"acc-docs": 7.0})
        self.assertEqual(
            usage["LAW-A"]["units"], {"/x/ca-azeu-aip-acc-cae-agt-dev": 1024.0}
        )
        self.assertEqual(notes, [])


class Queries(unittest.TestCase):
    def test_log_analytics_query_cannot_clash_with_table_columns(self):
        from chargeback.usage import LAW_QUERY

        self.assertTrue(
            LAW_QUERY.startswith(
                "find where _IsBillable == true project _ResourceId, _BilledSize"
            )
        )
        self.assertNotIn(
            "withsource", LAW_QUERY
        )  # union withsource clashed with SourceTable
        self.assertNotIn("union", LAW_QUERY)
        self.assertIn(
            "by Key = tostring(_ResourceId)", LAW_QUERY
        )  # the shape aggregate_rows expects


class ServiceRequestError(Exception):
    pass


class HttpResponseError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status_code = status


class CollectNotes(unittest.TestCase):
    """Notes in the report are one plain line; the full error goes to the log."""

    SCREENSHOT_ERROR = (
        "(BadArgumentError) The request had some invalid properties\nCode: BadArgumentError\n"
        'Message: The request had some invalid properties\nInner error: {\n    "code": "SemanticError",\n'
        '    "innererror": {"code": "SEM0001", "message": "union: column named \'SourceTable\' already exists"}\n}'
    )

    def settings(self):
        return NS(
            usage_cosmos_account_ids=[
                "/subscriptions/s/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-x"
            ],
            usage_law_workspace_id="ws",
            usage_search_services=["srch-x"],
            usage_law_resource_name="LAW-X",
        )

    def run_collect(self, metrics_error=None, logs_error=None, logs_result=None):
        class Metrics:
            def query_resource(self, *a, **k):
                if metrics_error:
                    raise metrics_error
                return NS(metrics=[])

        class Logs:
            def query_workspace(self, *a, **k):
                if logs_error:
                    raise logs_error
                return logs_result

        with (
            self.assertLogs("aip.finops.report", "WARNING") as logs,
            mock.patch("chargeback.tls.issuer_of", return_value=self.issuer),
        ):
            usage, notes = collect(self.settings(), "2026-12", Metrics(), Logs())
        return usage, notes, logs.output

    issuer = None

    def test_the_screenshot_error_becomes_one_plain_line(self):
        _, notes, logs = self.run_collect(
            logs_error=HttpResponseError(self.SCREENSHOT_ERROR, 400)
        )
        law = next(n for n in notes if n.startswith("Log Analytics"))
        self.assertEqual(
            law,
            "Log Analytics usage not collected (Log Analytics rejected the query); "
            "its cost was split by the agreed rule.",
        )
        for n in notes:
            self.assertNotIn("\n", n)
            self.assertNotIn("{", n)
        self.assertTrue(
            any("SourceTable" in line and "Traceback" in line for line in logs)
        )  # details in the log

    def test_each_usual_cause_gets_a_plain_reason(self):
        cases = [
            (
                ServiceRequestError(
                    "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
                ),
                "company proxy's certificate",
            ),
            (
                HttpResponseError(
                    "(AuthorizationFailed) The client does not have authorization", 403
                ),
                "access refused: the app's identity needs Log Analytics Reader on the workspace",
            ),
            (ServiceRequestError("Name or service not known"), "couldn't be reached"),
            (
                HttpResponseError("(WorkspaceNotFound) not found", 404),
                "check the USAGE_* settings",
            ),
            (KeyError("x"), "(KeyError)"),
        ]
        for exc, words in cases:
            # as without a certificate in api/certs (another test may have loaded the branch's one)
            from chargeback import tls

            with mock.patch.dict(tls.STATUS, {"extraCertificates": 0}):
                _, notes, _ = self.run_collect(logs_error=exc)
            self.assertIn(
                words,
                next(n for n in notes if n.startswith("Log Analytics")),
                type(exc).__name__,
            )

    def test_a_certificate_failure_says_whether_the_certificate_was_loaded_and_who_issued(
        self,
    ):
        from chargeback import tls

        self.issuer = "CN=Some Firewall CA,O=Infineum"
        ssl_error = ServiceRequestError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
        )
        with mock.patch.dict(tls.STATUS, {"extraCertificates": 0}):
            _, notes, _ = self.run_collect(logs_error=ssl_error)
        self.assertIn(
            "Log Analytics usage not collected (the company proxy's certificate isn't trusted; add it to api/certs "
            "(the certificate received from api.loganalytics.io was issued by 'CN=Some Firewall CA,O=Infineum'))",
            notes[-1],
        )
        with mock.patch.dict(tls.STATUS, {"extraCertificates": 1}):
            _, notes, _ = self.run_collect(logs_error=ssl_error)
        self.assertIn(
            "certificate check failed although the company certificate is loaded (the certificate received "
            "from api.loganalytics.io was issued by 'CN=Some Firewall CA,O=Infineum')",
            notes[-1],
        )
        self.assertNotIn("\n", notes[-1])

    def test_cosmos_access_names_the_role(self):
        _, notes, _ = self.run_collect(
            metrics_error=HttpResponseError("(AuthorizationFailed) denied", 403),
            logs_error=KeyError("x"),
        )
        self.assertIn(
            "Cosmos DB (cosmos-x) usage not collected (access refused: the app's identity needs "
            "Monitoring Reader on the Cosmos DB account)",
            notes[0],
        )

    def test_a_partial_result_keeps_its_data(self):
        partial = NS(
            partial_data=[NS(rows=[("/r/aca", 300), ("/r/func", 100)])],
            partial_error="query limit",
        )
        usage, notes, logs = self.run_collect(logs_result=partial)
        self.assertEqual(usage["LAW-X"]["units"], {"/r/aca": 300, "/r/func": 100})
        self.assertIn(
            "Log Analytics usage partially collected; the rest of its cost was split by the agreed rule.",
            notes,
        )
        self.assertTrue(any("query limit" in line for line in logs))


class RealAzureMonitorLibrary(unittest.TestCase):
    """Runs where the real azure-monitor-query is installed (the pipeline's test stage), not on a bare laptop."""

    def test_both_clients_the_report_uses_exist(self):
        try:
            import azure.monitor.query as amq
        except ImportError:
            self.skipTest("azure-monitor-query not installed")
        # version 2.0.0 removed MetricsQueryClient; the report needs it for Cosmos DB request units
        self.assertTrue(
            hasattr(amq, "LogsQueryClient"),
            "LogsQueryClient missing from azure-monitor-query",
        )
        self.assertTrue(
            hasattr(amq, "MetricsQueryClient"),
            "MetricsQueryClient missing: keep azure-monitor-query below 2.0 in api/requirements.txt",
        )


if __name__ == "__main__":
    unittest.main()
