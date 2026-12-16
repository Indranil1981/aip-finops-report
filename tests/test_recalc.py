"""The LibreOffice helper (tests/recalc.py) really recalculates: a wrong stored value is replaced by the formula's
result, and a formula that gives an error is reported. The values are generated, not typed in."""

import random
import tempfile
import unittest
import zipfile
from pathlib import Path

import openpyxl

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import recalc
from report import workbook


def book_with_stored_values(path: Path, a: float, b: float, stored_sum: float) -> None:
    """A1 and A2 hold a and b; A3 = A1+A2 with `stored_sum` stored as its value; A4 = A1/0, stored as 0.
    Saved without asking for recalculation on load, so only the helper's setting can make LibreOffice recalculate."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Check"
    ws["A1"], ws["A2"], ws["A3"], ws["A4"] = a, b, "=A1+A2", "=A1/0"
    wb.save(path)
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    sheet = "xl/worksheets/sheet1.xml"
    parts[sheet] = workbook._store_results(
        parts[sheet].decode("utf-8"), {"A3": stored_sum, "A4": 0.0}
    ).encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)


@unittest.skipUnless(recalc.AVAILABLE, "LibreOffice not installed")
class Recalculation(unittest.TestCase):
    def test_stored_values_are_replaced_by_libreoffice_results(self):
        rng = random.Random(20261216)
        a, b = round(rng.uniform(1, 1000), 2), round(rng.uniform(1, 1000), 2)
        wrong = a + b + rng.uniform(1, 100)  # deliberately not the sum
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp, "check.xlsx")
            book_with_stored_values(src, a, b, wrong)
            stored = openpyxl.load_workbook(src, data_only=True)["Check"]["A3"].value
            self.assertAlmostEqual(
                stored, wrong, places=6
            )  # the file holds the wrong value before
            copy, errors = recalc.recalculate(src, Path(tmp, "out"))
            result = openpyxl.load_workbook(copy, data_only=True)["Check"]["A3"].value
        self.assertAlmostEqual(result, a + b, places=6)
        self.assertEqual(errors, ["Check!A4: #DIV/0!"])

    def test_the_copy_never_overwrites_the_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                recalc.recalculate(Path(tmp, "check.xlsx"), Path(tmp))
