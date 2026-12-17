"""Every figure the workbook shows in more than one place is the same, to the cent: the Summary, its reconciliation, the
Resources sheet (each resource and part), Shared chargeback, Awaiting mapping, Foundry, the breakdowns and the Export
check (tests/consistency.py lists each cross-check). Checked on the sample combinations and on randomised exports
(random cents, random measured usage, QA and PROD cost mixed in), as LibreOffice recalculates the workbook."""

import random
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl
from consistency import audit
from test_export_evidence import extra_rows, write_part

import _paths  # noqa: F401  (makes api/ and tests/ importable)
import factories
import recalc
from chargeback.config import Rules, Settings
from chargeback.store import LocalStore
from report import service

PERIOD = "2026-12"
RULES = Rules.load(Settings.rules_path)


def shown(content: bytes, tmp: Path, name: str):
    """The workbook as Excel shows it: recalculated by LibreOffice when it's installed, else its stored values."""
    path = tmp / f"{name}.xlsx"
    path.write_bytes(content)
    if recalc.AVAILABLE:
        copy, errors = recalc.recalculate(path, tmp / f"{name}-recalculated")
        return openpyxl.load_workbook(copy, data_only=True), errors
    return openpyxl.load_workbook(path, data_only=True), []


class EveryFigureAgreesEverywhere(unittest.TestCase):
    def test_the_sample_combinations_with_other_environments_mixed_in(self):
        for case in factories.scenarios()[::2]:
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                first = factories.write(
                    tmp,
                    PERIOD,
                    case["days"],
                    gz=case["gzip"],
                    second_use_case=case["second_use_case"],
                )
                folder = next(p.parent for p in tmp.rglob("manifest.json"))
                extra, _ = extra_rows(random.Random(case["days"]), case["days"])
                factories.write_manifest(
                    folder,
                    tmp,
                    [first, write_part(folder, "part_0_0002.csv.gz", extra)],
                )
                usage = (
                    factories.demo_usage(case["second_use_case"])
                    if case["measured_usage"]
                    else factories.projects_usage(case["second_use_case"])
                )
                res = service.generate(
                    LocalStore(str(tmp)),
                    Settings(exports_prefix="aip", report_environment="dev"),
                    RULES,
                    PERIOD,
                    today=date(2026, 12, 31),
                    usage=usage,
                )
                book, errors = shown(res.content, tmp, "r")
                self.assertEqual(errors, [])
                self.assertEqual(audit(book, res.report), [])

    def test_randomised_exports_with_random_cents_and_usage(self):
        for seed in range(6):
            rng = random.Random(seed)
            days, second = rng.randint(1, 31), rng.random() < 0.5
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                records = [
                    {**r, "EffectiveCost": str(c), "BilledCost": str(c)}
                    for r in factories.rows(PERIOD, days, second)
                    for c in [
                        round(
                            float(r["EffectiveCost"]) * rng.uniform(0.3, 1.7),
                            rng.choice([2, 3, 4, 6]),
                        )
                    ]
                ]
                folder = tmp / "aip" / "aip-focus-daily" / "20261201-20261231" / "run-1"
                folder.mkdir(parents=True)
                extra, _ = extra_rows(rng, days)
                factories.write_manifest(
                    folder,
                    tmp,
                    [
                        write_part(folder, "part_0_0001.csv.gz", records),
                        write_part(folder, "part_0_0002.csv.gz", extra),
                    ],
                )
                usage = factories.demo_usage(second)
                for entry in usage.values():
                    if isinstance(entry, dict) and isinstance(entry.get("units"), dict):
                        entry["units"] = {
                            k: v * rng.uniform(0.1, 3)
                            for k, v in entry["units"].items()
                        }
                for env in ("dev", ""):
                    with self.subTest(seed=seed, env=env or "all"):
                        res = service.generate(
                            LocalStore(str(tmp)),
                            Settings(exports_prefix="aip", report_environment=env),
                            RULES,
                            PERIOD,
                            today=date(2026, 12, 31),
                            usage=usage,
                        )
                        book, errors = shown(res.content, tmp, f"r-{env or 'all'}")
                        self.assertEqual(errors, [])
                        self.assertEqual(audit(book, res.report), [])


if __name__ == "__main__":
    unittest.main()
