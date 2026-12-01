"""Generates the report for a period: finds the export data, runs the chargeback engine, builds the workbook."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, timezone

from chargeback.build import latest_run_per_period, load_rows
from chargeback.config import Rules, Settings
from chargeback.engine import build_report

from . import periods, workbook

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class NoData(LookupError):
    pass


@dataclass
class ReportResult:
    period: str
    period_label: str
    partial: bool
    file_name: str
    content: bytes
    report: dict


def generate(exports_store, settings: Settings, rules: Rules, spec: str | None, today: date | None = None,
             usage: dict | None = None, usage_collector=None) -> ReportResult:
    today = today or datetime.now(timezone.utc).date()
    period = periods.resolve(spec, today)
    runs = latest_run_per_period(exports_store, settings.exports_prefix)
    if period not in runs:
        raise NoData(f"No Cost Management export data for {period}.")
    folder, blobs = runs[period]
    rows = load_rows(exports_store, blobs, rules, period, settings.subscription_ids)
    notes = []
    if usage is None and usage_collector is not None:
        try:
            usage, notes = usage_collector(settings, period)
        except Exception as exc:  # the report still runs, with the agreed rule
            usage, notes = {}, [f"Measured usage not collected ({exc}); shared costs split by the agreed rule."]
    rep = build_report(rows, rules, period, usage or {})
    rep["warnings"].extend(notes)
    rep["source"] = {"run": folder, "files": len(blobs), "rows": len(rows)}
    partial = periods.is_partial(period, today)
    label = periods.label(period)
    content = workbook.build(rep, label, partial)
    name = f"aip-chargeback-{period}{'-month-to-date' if partial else ''}.xlsx"
    return ReportResult(period, label, partial, name, content, rep)


def to_payload(result: ReportResult) -> dict:
    """What the Logic App receives: the workbook in base64 (for the email attachment) and key figures (for the body)."""
    t = result.report["totals"]
    return {
        "period": result.period,
        "periodLabel": result.period_label,
        "partial": result.partial,
        "fileName": result.file_name,
        "contentType": XLSX,
        "contentBase64": base64.b64encode(result.content).decode("ascii"),
        "currency": result.report.get("currency", ""),
        "totals": {k: t[k] for k in ("total", "chargedToUseCases", "sharedPool", "platformBaseline", "unattributed")},
        "reconciles": result.report["reconciles"],
        "warnings": result.report["warnings"],
    }


def generate_from_env(spec: str | None) -> ReportResult:  # pragma: no cover - needs Azure
    from chargeback.store import BlobStore
    from chargeback.usage import collect_from_env

    settings = Settings.from_env()
    rules = Rules.load(settings.rules_path)
    return generate(BlobStore(settings.exports_account_url, settings.exports_container), settings, rules, spec,
                    usage_collector=collect_from_env)
