import unittest
from types import SimpleNamespace as NS

import _paths  # noqa: F401
from chargeback.usage import aggregate_metric, aggregate_rows, collect, period_bounds, resource_name


class Aggregation(unittest.TestCase):
    def test_rows(self):
        self.assertEqual(aggregate_rows([("acc-docs", 3), ("acc-docs", 2), ("", 9), ("trc-x", 0)]), {"acc-docs": 5.0})

    def test_metric_result_by_dimension(self):
        series = [NS(metadata_values={"collectionname": "trc-telemetry"}, data=[NS(total=100), NS(total=50)]),
                  NS(metadata_values={"CollectionName": "cae-telemetry"}, data=[NS(total=25), NS(total=None)]),
                  NS(metadata_values={}, data=[NS(total=999)])]
        result = NS(metrics=[NS(timeseries=series)])
        self.assertEqual(aggregate_metric(result, "CollectionName"), {"trc-telemetry": 150, "cae-telemetry": 25})

    def test_period_and_names(self):
        start, end = period_bounds("2026-02")
        self.assertEqual((start.day, start.month), (1, 2))
        self.assertEqual(resource_name("/subscriptions/x/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-a"), "cosmos-a")


class Collect(unittest.TestCase):
    def test_collect_with_fake_clients(self):
        settings = NS(usage_cosmos_account_ids=("/subscriptions/x/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-a",),
                      usage_search_services=("srch-a",), usage_law_workspace_id="ws", usage_law_resource_name="LAW-A")
        metrics = NS(query_resource=lambda *a, **k: NS(metrics=[NS(timeseries=[
            NS(metadata_values={"collectionname": "trc-telemetry"}, data=[NS(total=10)])])]))
        tables = {"search": [NS(rows=[("acc-docs", 7)])], "law": [NS(rows=[("/x/ca-azeu-aip-acc-cae-agt-dev", 1024)])]}
        logs = NS(query_workspace=lambda ws, q, timespan: NS(tables=tables["search" if "MICROSOFT.SEARCH" in q else "law"]))
        usage, notes = collect(settings, "2026-11", metrics, logs)
        self.assertEqual(usage["cosmos-a"]["units"], {"trc-telemetry": 10})
        self.assertEqual(usage["srch-a"]["units"], {"acc-docs": 7.0})
        self.assertEqual(usage["LAW-A"]["units"], {"/x/ca-azeu-aip-acc-cae-agt-dev": 1024.0})
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()


class RealAzureMonitorLibrary(unittest.TestCase):
    """Runs where the real azure-monitor-query is installed (the pipeline's test stage), not on a bare laptop."""

    def test_both_clients_the_report_uses_exist(self):
        try:
            import azure.monitor.query as amq
        except ImportError:
            self.skipTest("azure-monitor-query not installed")
        # version 2.0.0 removed MetricsQueryClient; the report needs it for Cosmos DB request units
        self.assertTrue(hasattr(amq, "LogsQueryClient"), "LogsQueryClient missing from azure-monitor-query")
        self.assertTrue(hasattr(amq, "MetricsQueryClient"),
                        "MetricsQueryClient missing: keep azure-monitor-query below 2.0 in api/requirements.txt")
