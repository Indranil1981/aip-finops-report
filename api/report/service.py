"""Generates the report for a period: finds the export data, runs the chargeback engine, builds the workbook."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, timezone

from chargeback.build import latest_run_per_period, load_rows
from chargeback.config import Rules, Settings
from chargeback.engine import build_report

from . import mailer, periods, workbook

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
    """The JSON summary returned by /api/report: the workbook in base64, and key figures."""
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


class NotReconciled(RuntimeError):
    """The statement doesn't reconcile, and REPORT_SEND_WHEN_NOT_RECONCILED is false: nothing is sent."""


def send(exports_store, settings: Settings, rules: Rules, mail: "mailer.MailSettings", spec: str | None,
         today: date | None = None, usage_collector=None, smtp_cls=None, smtp_ssl_cls=None, sleep=None,
         recipients=None) -> dict:
    """Builds the report for the period and emails it. Checks the email settings and recipients first, so a
    misconfiguration fails before any work is done. `recipients` overrides REPORT_RECIPIENTS for a test send (still
    filtered to the allowed domains; copies are then not sent). Returns counts only: no addresses, no costs."""
    mail.check()
    domains = mail.allowed_domains
    to, dropped = mailer.filter_recipients(mailer.split_addresses(recipients) if recipients else mail.recipients, domains)
    if not to:
        raise mailer.NoAllowedRecipients(
            f"No recipient is in the allowed domains ({', '.join(domains)}); nothing was sent.")
    cc, bcc = [], []
    if not recipients:                                 # a test send goes only to the given addresses
        taken = {a.lower() for a in to}
        cc, dropped_cc = mailer.filter_recipients([a for a in mail.cc if a.lower() not in taken], domains)
        taken |= {a.lower() for a in cc}
        bcc, dropped_bcc = mailer.filter_recipients([a for a in mail.bcc if a.lower() not in taken], domains)
        dropped += dropped_cc + dropped_bcc
    result = generate(exports_store, settings, rules, spec, today, usage_collector=usage_collector)
    if not result.report["reconciles"] and not mail.send_when_not_reconciled:
        raise NotReconciled(f"The {result.period_label} statement does not reconcile with the Azure bill; "
                            "nothing was sent (REPORT_SEND_WHEN_NOT_RECONCILED is false).")
    attach, reason = mail.attach_workbook, ""
    if not attach:
        reason = "attachments are switched off"
    elif len(result.content) > mail.max_attachment_mb * 1024 * 1024:
        attach, reason = False, f"it is larger than the {mail.max_attachment_mb:g} MB limit"
    message = mailer.build_message(result, mail, to, cc, bcc, attach, reason)
    kwargs = {k: v for k, v in (("smtp_cls", smtp_cls), ("smtp_ssl_cls", smtp_ssl_cls), ("sleep", sleep)) if v is not None}
    refused = mailer.send(message, mail, **kwargs)
    total = len(to) + len(cc) + len(bcc)
    return {
        "period": result.period,
        "periodLabel": result.period_label,
        "partial": result.partial,
        "fileName": result.file_name,
        "attached": attach,
        "testSend": bool(recipients),
        "recipientsSent": total - len(refused),
        "recipientsDropped": len(dropped),
        "recipientsRefused": len(refused),
        "reconciles": result.report["reconciles"],
        "warnings": len(result.report["warnings"]),
    }


def send_from_env(spec: str | None, recipients=None) -> dict:  # pragma: no cover - needs Azure
    from chargeback.store import BlobStore
    from chargeback.usage import collect_from_env

    settings = Settings.from_env()
    rules = Rules.load(settings.rules_path)
    return send(BlobStore(settings.exports_account_url, settings.exports_container), settings, rules,
                mailer.MailSettings.from_env(), spec, usage_collector=collect_from_env, recipients=recipients)


def generate_from_env(spec: str | None) -> ReportResult:  # pragma: no cover - needs Azure
    from chargeback.store import BlobStore
    from chargeback.usage import collect_from_env

    settings = Settings.from_env()
    rules = Rules.load(settings.rules_path)
    return generate(BlobStore(settings.exports_account_url, settings.exports_container), settings, rules, spec,
                    usage_collector=collect_from_env)
