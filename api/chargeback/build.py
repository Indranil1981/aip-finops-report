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
    return read_export(store, "", blobs, rules, period, subscription_ids)[0]


def _amount(value) -> tuple[float, bool]:
    """(amount, readable). An empty cost is 0 and readable; text that isn't a number is 0 and unreadable."""
    if value in (None, ""):
        return 0.0, True
    try:
        return float(value), True
    except (TypeError, ValueError):
        return 0.0, False


def _manifest(store, folder: str) -> dict | None:
    """The export run's manifest.json (Cost Management writes one with every run: the files of the run, and the rows
    in each), or None if the run folder has none."""
    if not folder:
        return None
    for blob in store.list(folder.rstrip("/") + "/"):
        if posixpath.basename(blob.name).lower() in ("manifest.json", "_manifest.json"):
            try:
                return json.loads(store.read_bytes(blob.name).decode("utf-8-sig"))
            except (ValueError, UnicodeDecodeError):
                return {"unreadable": True}
    return None


def read_export(
    store, folder: str, blobs, rules: Rules, period: str, subscription_ids: tuple
) -> tuple[list, dict]:
    """The month's cost rows from one export run, and an account of every row and cost in the run's files, so the
    report can show it matches the export: the month's rows (the report), rows of other months, rows of other
    subscriptions (AIP_SUBSCRIPTION_IDS) and rows with no charge period, which add up to the files' total; costs that
    aren't numbers are counted, never dropped silently. The rows read are checked against the run's manifest: every
    file it lists read, and its row count matched (complete: True, False, or None without a manifest)."""
    rows = []
    parts = {
        "otherMonths": [0, 0.0],
        "otherSubscriptions": [0, 0.0],
        "noPeriod": [0, 0.0],
    }
    read_files, rows_read, unreadable = [], 0, []
    file_cost = file_billed = 0.0
    per_file, per_day = (
        [],
        defaultdict(float),
    )  # the evidence: each file's rows and totals, the month's cost per day
    per_sub = {}  # the month's rows by subscription: name, rows, cost, in the report
    for b in sorted(blobs, key=lambda x: x.name):
        read_files.append(posixpath.basename(b.name))
        stats = {
            "file": posixpath.basename(b.name),
            "rows": 0,
            "cost": 0.0,
            "billed": 0.0,
            "written": b.last_modified.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
            if getattr(b, "last_modified", None)
            else "",
        }
        per_file.append(stats)
        for rec in read_records(b.name, store.read_bytes(b.name)):
            rows_read += 1
            cost, ok = _amount(rec.get(rules.cost_column))
            billed, _ = _amount(rec.get("BilledCost"))
            if not ok:
                unreadable.append(str(rec.get(rules.cost_column)))
            file_cost += cost
            file_billed += billed
            stats["rows"] += 1
            stats["cost"] += cost
            stats["billed"] += billed
            row = to_row(rec, rules.cost_column)
            if row is None:
                part = parts["noPeriod"]
            elif row.period != period:
                part = parts["otherMonths"]
            else:
                sub = per_sub.setdefault(
                    row.subscription_id,
                    {
                        "name": "",
                        "rows": 0,
                        "cost": 0.0,
                        "included": not subscription_ids
                        or row.subscription_id in subscription_ids,
                    },
                )
                sub["name"] = sub["name"] or row.subscription_name
                sub["rows"] += 1
                sub["cost"] += cost
                part = None if sub["included"] else parts["otherSubscriptions"]
            if part is None:
                rows.append(row)
                per_day[row.day or row.period] += cost
                continue
            part[0] += 1
            part[1] += cost
    check = {
        "files": read_files,
        "rowsRead": rows_read,
        "costColumn": rules.cost_column,
        "fileTotal": round(file_cost, 2),
        "fileTotalBilled": round(file_billed, 2),
        **{k: {"rows": n, "cost": round(c, 2)} for k, (n, c) in parts.items()},
        "unreadableCosts": {
            "rows": len(unreadable),
            "examples": sorted(set(unreadable))[:3],
        },
        "manifest": None,
        "complete": None,
        # exact amounts: the workbook rounds them to cents that add up exactly to the totals it shows
        "fileDetail": [{**s, "manifestRows": None} for s in per_file],
        "subscriptions": [
            {"id": k, **v}
            for k, v in sorted(
                per_sub.items(), key=lambda kv: (not kv[1]["included"], kv[0])
            )
        ],
        "subscriptionFilter": list(subscription_ids),
        "daily": [{"day": d, "cost": c} for d, c in sorted(per_day.items())],
    }
    manifest = _manifest(store, folder)
    if manifest is not None:
        listed = [
            posixpath.basename(str(x.get("blobName", "")).strip())
            for x in manifest.get("blobs") or []
        ]
        expected = manifest.get("dataRowCount")
        if expected is None and manifest.get("blobs"):
            expected = sum(int(x.get("dataRowCount") or 0) for x in manifest["blobs"])
        missing = sorted(set(listed) - set(read_files))
        listed_rows = {
            posixpath.basename(str(x.get("blobName", "")).strip()): x.get(
                "dataRowCount"
            )
            for x in manifest.get("blobs") or []
        }
        for s in check["fileDetail"]:
            s["manifestRows"] = listed_rows.get(s["file"])
        for name in missing:  # listed but not found: shown, with nothing read
            check["fileDetail"].append(
                {
                    "file": name,
                    "rows": 0,
                    "cost": 0.0,
                    "billed": 0.0,
                    "written": "not found",
                    "manifestRows": listed_rows.get(name),
                }
            )
        check["manifest"] = {
            "files": len(listed),
            "rows": expected,
            "missingFiles": missing,
            "unreadable": bool(manifest.get("unreadable")),
        }
        if manifest.get("unreadable"):
            check["complete"] = False
        elif (
            expected is not None or listed
        ):  # a manifest that says what the run holds: check against it
            check["complete"] = (
                not missing and expected is not None and int(expected) == rows_read
            )
    return rows, check


def run(
    exports_store,
    results_store,
    settings: Settings,
    rules: Rules,
    all_months: bool = False,
    usage: dict | None = None,
) -> list[str]:
    """Builds reports for the most recent months (or all months) and returns the months built. usage: measured usage
    and the Foundry projects' tags, as the usage collector returns them (without them, project cost awaits mapping)."""
    runs = latest_run_per_period(exports_store, settings.exports_prefix)
    periods = sorted(runs)
    to_build = periods if all_months else periods[-settings.months_to_build :]
    built = []
    for period in to_build:
        folder, blobs = runs[period]
        rows = load_rows(exports_store, blobs, rules, period, settings.subscription_ids)
        report = build_report(rows, rules, period, usage)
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
