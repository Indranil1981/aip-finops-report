"""The daily build: reads the Cost Management export, builds each month's report and writes the results.

Cost Management writes each export run into its own folder (file partitioning is always on), and daily exports
of month-to-date cost overwrite or repeat the same month. The build therefore treats every folder that holds
data files as one run, and for each month uses only the most recent run. Older runs are ignored, so cost is
never counted twice.

Results written to the results store:
  periods.json                      list of months with their generation time
  <YYYY-MM>/report.json             the full report (statement, breakdowns, compliance, warnings)
  <YYYY-MM>/statement.csv           the statement for finance

Run locally:  python -m chargeback.build --exports ./sample-export --results ./out
"""

from __future__ import annotations

import argparse
import json
import logging
import posixpath
import re
from collections import defaultdict
from datetime import UTC, datetime

from .config import Rules, Settings
from .engine import build_report, statement_csv
from .focus import is_data_file, read_records, to_row

log = logging.getLogger("chargeback.build")
DATE_RANGE = re.compile(r"(20\d{2})(\d{2})\d{2}-20\d{6}")


def _runs(store, prefix: str) -> dict:
    """Groups data files by their folder (one export run). Returns {folder: [BlobInfo, ...]}."""
    runs = defaultdict(list)
    for blob in store.list(prefix):
        if is_data_file(blob.name):
            runs[posixpath.dirname(blob.name)].append(blob)
    return runs


def _period_from_path(path: str) -> str | None:
    m = DATE_RANGE.search(path)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def latest_run_per_period(store, prefix: str) -> dict:
    """Returns {period: (folder, [BlobInfo])} using the newest run for each month.

    The month comes from the export's date-range folder name (for example 20261101-20261130). If a run folder
    has no date range in its path, the months are read from the rows themselves.
    """
    candidates = defaultdict(list)  # period -> [(last_modified, folder, blobs)]
    for folder, blobs in _runs(store, prefix).items():
        newest = max(b.last_modified for b in blobs)
        period = _period_from_path(folder)
        if period:
            candidates[period].append((newest, folder, blobs))
        else:
            months = set()
            for b in blobs:
                for rec in read_records(b.name, store.read_bytes(b.name)):
                    start = str(rec.get("ChargePeriodStart") or "")
                    if len(start) >= 7:
                        months.add(start[:7])
            for p in months:
                candidates[p].append((newest, folder, blobs))
    return {p: max(c, key=lambda x: x[0])[1:] for p, c in candidates.items()}


def load_rows(store, blobs, rules: Rules, period: str, subscription_ids: tuple) -> list:
    rows = []
    for b in sorted(blobs, key=lambda x: x.name):
        for rec in read_records(b.name, store.read_bytes(b.name)):
            row = to_row(rec, rules.cost_column)
            if row is None or row.period != period:
                continue
            if subscription_ids and row.subscription_id not in subscription_ids:
                continue
            rows.append(row)
    return rows


def run(
    exports_store,
    results_store,
    settings: Settings,
    rules: Rules,
    all_months: bool = False,
) -> list[str]:
    """Builds reports for the most recent months (or all months) and returns the months built."""
    runs = latest_run_per_period(exports_store, settings.exports_prefix)
    periods = sorted(runs)
    to_build = periods if all_months else periods[-settings.months_to_build :]
    built = []
    for period in to_build:
        folder, blobs = runs[period]
        rows = load_rows(exports_store, blobs, rules, period, settings.subscription_ids)
        report = build_report(rows, rules, period)
        report["source"] = {"run": folder, "files": len(blobs), "rows": len(rows)}
        results_store.write_text(f"{period}/report.json", json.dumps(report, indent=2))
        results_store.write_text(
            f"{period}/statement.csv", statement_csv(report), "text/csv"
        )
        built.append(period)
        log.info(
            "built %s from %s (%d rows, %d warnings)",
            period,
            folder,
            len(rows),
            len(report["warnings"]),
        )

    index = {
        "generatedAt": datetime.now(UTC).isoformat(timespec="seconds"),
        "periods": sorted(
            set(_existing_periods(results_store)) | set(built), reverse=True
        ),
    }
    results_store.write_text("periods.json", json.dumps(index, indent=2))
    return built


def _existing_periods(results_store) -> list[str]:
    return sorted(
        {
            b.name.split("/")[0]
            for b in results_store.list("")
            if b.name.endswith("/report.json")
        }
    )


def run_from_env(
    all_months: bool = False,
) -> list[str]:  # pragma: no cover - needs Azure
    from .store import BlobStore

    settings = Settings.from_env()
    rules = Rules.load(settings.rules_path)
    exports = BlobStore(settings.exports_account_url, settings.exports_container)
    results = BlobStore(settings.exports_account_url, settings.results_container)
    return run(exports, results, settings, rules, all_months)


def main(argv=None) -> None:
    from .store import LocalStore

    p = argparse.ArgumentParser(
        description="Build chargeback reports from a local copy of a FOCUS export."
    )
    p.add_argument(
        "--exports",
        required=True,
        help="folder holding the export (as downloaded from storage)",
    )
    p.add_argument("--results", required=True, help="folder to write the results to")
    p.add_argument("--rules", default=Settings.rules_path)
    p.add_argument(
        "--all", action="store_true", help="build every month, not just the most recent"
    )
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings(months_to_build=2, rules_path=a.rules)
    built = run(
        LocalStore(a.exports),
        LocalStore(a.results),
        settings,
        Rules.load(a.rules),
        a.all,
    )
    print("built:", ", ".join(built) or "nothing (no export files found)")


if __name__ == "__main__":
    main()
