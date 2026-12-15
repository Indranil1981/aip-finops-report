import gzip
import unittest

import _paths  # noqa: F401
from chargeback.focus import is_data_file, parse_tags, read_records, to_row


class ParseTags(unittest.TestCase):
    def test_json_object(self):
        self.assertEqual(
            parse_tags('{"WorkloadId": "acc", "agentid": " cae "}'),
            {"workloadid": "acc", "agentid": "cae"},
        )

    def test_missing_braces(self):
        self.assertEqual(parse_tags('"workloadid": "acc"'), {"workloadid": "acc"})

    def test_empty_and_invalid(self):
        for raw in (None, "", "{}", "null", "not json"):
            self.assertEqual(parse_tags(raw), {})

    def test_dict_input(self):
        self.assertEqual(parse_tags({"CostCenter": "dna"}), {"costcenter": "dna"})


class ToRow(unittest.TestCase):
    REC = {
        "ChargePeriodStart": "2026-11-05T00:00:00Z",
        "EffectiveCost": "1.25",
        "BilledCost": "2.50",
        "BillingCurrency": "GBP",
        "SubAccountId": "/subscriptions/ABCDEF01-2345-6789-ABCD-EF0123456789",
        "Tags": '{"workloadid":"acc"}',
    }

    def test_period_cost_subscription(self):
        r = to_row(self.REC, "EffectiveCost")
        self.assertEqual(
            (r.period, r.cost, r.subscription_id),
            ("2026-11", 1.25, "abcdef01-2345-6789-abcd-ef0123456789"),
        )

    def test_billed_cost_column(self):
        self.assertEqual(to_row(self.REC, "BilledCost").cost, 2.5)

    def test_row_without_date_is_skipped(self):
        self.assertIsNone(to_row({"EffectiveCost": "1"}, "EffectiveCost"))


class Files(unittest.TestCase):
    def test_csv_and_gzip(self):
        data = b"ChargePeriodStart,EffectiveCost\n2026-11-01,1.5\n"
        self.assertEqual(list(read_records("a.csv", data))[0]["EffectiveCost"], "1.5")
        self.assertEqual(
            list(read_records("a.csv.gz", gzip.compress(data)))[0]["EffectiveCost"],
            "1.5",
        )

    def test_data_file_detection(self):
        self.assertTrue(is_data_file("x/part_0_0001.csv.gz"))
        self.assertTrue(is_data_file("x/part_0_0001.snappy.parquet"))
        self.assertFalse(is_data_file("x/manifest.json"))


if __name__ == "__main__":
    unittest.main()
