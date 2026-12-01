import unittest
from datetime import date

import _paths  # noqa: F401
from report.periods import PeriodError, is_partial, label, resolve


class Periods(unittest.TestCase):
    def test_previous_month_including_year_boundary(self):
        self.assertEqual(resolve("previous-month", date(2026, 12, 2)), "2026-11")
        self.assertEqual(resolve("previous-month", date(2027, 1, 1)), "2026-12")
        self.assertEqual(resolve(None, date(2026, 3, 31)), "2026-02")       # default

    def test_month_to_date_and_explicit(self):
        self.assertEqual(resolve("month-to-date", date(2026, 12, 15)), "2026-12")
        self.assertEqual(resolve(" 2026-07 ", date(2026, 12, 15)), "2026-07")

    def test_invalid(self):
        for bad in ("last-week", "2026-13", "26-11", "2026/11"):
            with self.assertRaises(PeriodError):
                resolve(bad, date(2026, 12, 1))

    def test_label_and_partial(self):
        self.assertEqual(label("2026-11"), "November 2026")
        self.assertTrue(is_partial("2026-12", date(2026, 12, 15)))
        self.assertFalse(is_partial("2026-11", date(2026, 12, 15)))


if __name__ == "__main__":
    unittest.main()
