"""Generates the report for a period: finds the export data, runs the chargeback engine, builds the workbook."""

from __future__ import annotations

import base64
import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime

from chargeback import environments
from chargeback.build import latest_run_per_period, read_export
from chargeback.config import Rules, Settings
from chargeback.engine import build_report, finding, platform_environment_fix

from . import mailer, periods, workbook
from .errors import ExplainingStore, ReportError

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


def with_discovered(settings: Settings, rows, project_tag: str = "project") -> Settings:
    """The settings with the shared resources to measure found from the cost data (tagged platform-shared and
    shared-consumption, in this environment), wherever a USAGE_* list isn't set: a set list is an explicit override."""
    from dataclasses import replace

    from chargeback.usage import discover_shared

    found, changes = discover_shared(rows, project_tag), {}
    if not settings.usage_cosmos_account_ids:
        changes["usage_cosmos_account_ids"] = tuple(found["cosmos"])
    if not settings.usage_search_services:
        changes["usage_search_services"] = tuple(found["search"])
    if not getattr(settings, "usage_foundry_account_ids", ()):
        changes["usage_foundry_account_ids"] = tuple(found["foundry"])
    return replace(settings, **changes) if changes else settings


def _service_attention(notes: list, env_summary: dict | None) -> list:
    """Attention items only the service sees: usage that couldn't be read (one line, however many sources), and cost with
    no environment when it's a noticeable part of the export."""
    out = []
    unread = [n for n in notes if " not collected" in n or " not read" in n]
    if unread:
        out.append(
            {
                "severity": "critical",
                "amount": 0.0,
                "text": "Some usage couldn't be measured this month, so the platform holds that cost for now.",
            }
        )
    if env_summary and env_summary.get("exportTotal"):
        amount, whole = env_summary["noEnvironment"], env_summary["exportTotal"]
        if amount >= 0.02 * abs(whole):
            out.append(
                {
                    "severity": "high",
                    "amount": amount,
                    "text": f"{amount:,.2f} ({100 * amount / whole:.0f}% of the subscription's cost) has no environment, "
                    "so it isn't charged to anyone.",
                }
            )
    return out


def _environment_findings(env: str, summary: dict, rules) -> list:
    """Environment call-outs against the tagging standard: environment values the standard doesn't list (this report's
    and the ones left out), and resources with no environment whose parent or resource group points to this one.
    env may come in any case ("DEV" for display); the standard's values are lower case."""
    std = rules.tag_standard
    key, label = env.lower(), env.upper()
    allowed = std.get("allowedValues", {}).get("environment", [])
    where = f"tagging standard {std.get('version', '')}, section {std.get('sections', {}).get('environment', '4.4')}"
    out = []
    if allowed and key not in allowed:
        out.append(
            f"This report's environment '{key}' isn't one of the standard's environments ({where}: "
            f"{', '.join(allowed)})."
        )
    for other, cost in sorted(summary["otherEnvironments"].items()):
        if (
            allowed
            and other.lower() not in allowed
            and other.lower() not in environments.NAMES
        ):  # in no report
            out.append(
                f"Environment '{other}' ({cost:.2f} left out of this report) isn't one of the standard's "
                f"environments ({where}: {', '.join(allowed)})."
            )
    likely = [
        x for x in summary.get("noEnvironmentLikely", []) if x["environment"] == key
    ]
    for x in likely[:10]:
        out.append(
            f"{x['resource']} has no environment tag, but its {x['where']} ends in -{key}: its {x['cost']:.2f} "
            f"was left out of this {label} report ({where})."
        )
    if len(likely) > 10:
        out.append(
            f"{len(likely) - 10} more resource(s) without an environment tag look like {label} in the same way."
        )
    return out


def _export_warnings(check: dict) -> list:
    """The export check's problems, in full, for the Notes sheet's Warnings."""
    out = []
    manifest = check.get("manifest")
    if manifest and manifest.get("unreadable"):
        out.append(
            "Export check: the export run's manifest couldn't be read, so the report can't confirm it read the "
            "whole export."
        )
    elif check.get("complete") is False:
        missing = manifest.get("missingFiles") or []
        out.append(
            f"Export check: {check['rowsRead']:,} rows were read, but the export run's manifest lists "
            f"{manifest.get('rows') or 0:,}"
            + (f"; file(s) not found: {', '.join(missing)}" if missing else "")
            + ". The figures may be incomplete."
        )
    bad = check.get("unreadableCosts") or {}
    if bad.get("rows"):
        out.append(
            f"Export check: {bad['rows']} cost value(s) in the export aren't numbers (for example "
            f"{', '.join(repr(x) for x in bad.get('examples', []))}) and were counted as 0."
        )
    subs = check.get("subscriptions") or []
    if len(subs) > 1 and not check.get("subscriptionFilter"):
        out.append(
            f"Export check: the export holds cost from {len(subs)} subscriptions "
            f"({', '.join(s['name'] or s['id'] for s in subs)}) and AIP_SUBSCRIPTION_IDS isn't set, so all of "
            "them are in this report. Set it to the AI Platform's subscription to report that one only."
        )
    none = check.get("noPeriod") or {}
    if none.get("rows"):
        out.append(
            f"Export check: {none['rows']} row(s) have no charge period ({none['cost']:,.2f}), so they belong to no "
            "month and aren't in this report."
        )
    return out


def _export_attention(check: dict) -> list:
    """The export check's problems in plain words, for the email's points to note."""
    out = []
    if check.get("complete") is False or (check.get("manifest") or {}).get(
        "unreadable"
    ):
        out.append(
            {
                "severity": "critical",
                "amount": 0.0,
                "text": "The cost data wasn't read completely, so these figures may not match the Azure bill.",
            }
        )
    if (check.get("unreadableCosts") or {}).get("rows"):
        out.append(
            {
                "severity": "critical",
                "amount": 0.0,
                "text": "Some cost lines couldn't be read, so these figures may be too low.",
            }
        )
    if len(check.get("subscriptions") or []) > 1 and not check.get(
        "subscriptionFilter"
    ):
        out.append(
            {
                "severity": "critical",
                "amount": 0.0,
                "text": "The cost data covers more than one subscription, so these figures may include cost from "
                "outside the AI Platform.",
            }
        )
    if (check.get("noPeriod") or {}).get("rows"):
        out.append(
            {
                "severity": "high",
                "amount": check["noPeriod"]["cost"],
                "text": "Some cost lines have no date, so they aren't counted in any month.",
            }
        )
    return out


def _environment_finding_rows(env: str, summary: dict, rules) -> list:
    """The environment call-outs of _environment_findings as table rows (finding, tag, found, expected, fix, section,
    resources), for the Tag compliance and Tag findings sheets. Every likely resource is listed, not only ten."""
    std = rules.tag_standard
    key = env.lower()
    allowed = std.get("allowedValues", {}).get("environment", [])
    section = std.get("sections", {}).get("environment", "4.4")
    rows = []
    if allowed and key not in allowed:
        rows.append(
            finding(
                "Value not in the standard (this report's environment)",
                "environment",
                key,
                ", ".join(allowed),
                platform_environment_fix(key),
                section,
                [],
                cost=summary.get("included", 0.0),
            )
        )
    for other, cost in sorted(summary["otherEnvironments"].items()):
        # dev, qa and prod each have their own report, which calls out its own environment; a value that is none of
        # them belongs to no report, so this one names its resources
        if (
            allowed
            and other.lower() not in allowed
            and other.lower() not in environments.NAMES
        ):
            listed = summary.get("otherEnvironmentResources", {}).get(other, [])
            rows.append(
                finding(
                    "Environment value in no report (not in the standard, not DEV, QA or PROD)",
                    "environment",
                    other,
                    ", ".join(allowed),
                    "Use one of the standard's values",
                    section,
                    listed,
                    cost=cost if not listed else None,
                )
            )
    likely = [
        x for x in summary.get("noEnvironmentLikely", []) if x["environment"] == key
    ]
    if likely:

        def group(where):
            return (
                where[len("resource group ") :]
                if where.startswith("resource group ")
                else ""
            )

        rows.append(
            finding(
                "No environment tag",
                "environment",
                "None",
                f"{key} (from its parent or resource group)",
                f"Add environment = {key}",
                section,
                [
                    {
                        "resource": x["resource"],
                        "resourceGroup": group(x["where"]),
                        "cost": x["cost"],
                        "expected": f"{key} (its {x['where']} ends in -{key})",
                    }
                    for x in likely
                ],
            )
        )
    return rows


def _calendar_days(period: str, found: dict, partial: bool) -> list:
    """Every day of the report: the whole month (28 to 31 days) for a closed month; for month to date, from the 1st to
    the last day the export holds."""
    year, month = map(int, period.split("-"))
    last = calendar.monthrange(year, month)[1]
    if partial:
        days = [int(d[8:10]) for d in found if len(d) >= 10 and d[:7] == period]
        last = max(days) if days else 0
    return [f"{period}-{d:02d}" for d in range(1, last + 1)]


def generate(
    exports_store,
    settings: Settings,
    rules: Rules,
    spec: str | None,
    today: date | None = None,
    usage: dict | None = None,
    usage_collector=None,
) -> ReportResult:
    today = today or datetime.now(UTC).date()
    period = periods.resolve(spec, today)
    store = ExplainingStore(
        exports_store, settings.exports_account_url, settings.exports_container
    )
    with _export_files(period):
        runs = latest_run_per_period(store, settings.exports_prefix)
    if period not in runs:
        raise NoData(f"No Cost Management export data for {period}.")
    folder, blobs = runs[period]
    with _export_files(period):
        rows, export_check = read_export(
            store, folder, blobs, rules, period, settings.subscription_ids
        )
    by_day = defaultdict(
        lambda: defaultdict(float)
    )  # the evidence: each day by environment (the report's own rule)
    for r in rows:
        by_day[r.day or r.period][environments.environment_of(r) or ""] += r.cost
    for day in _calendar_days(period, by_day, periods.is_partial(period, today)):
        by_day.setdefault(
            day, defaultdict(float)
        )  # every calendar day listed: a day without cost shows 0.00
    export_check["dailyByEnvironment"] = [
        {"day": d, "environments": dict(e)} for d, e in sorted(by_day.items())
    ]
    env_summary, env_notes, env_findings, env_policy, env_rows = None, [], [], [], []
    if (
        settings.report_environment
    ):  # one subscription, three environments: keep this one's resources
        rows, env_summary = environments.split(rows, settings.report_environment)
        env = settings.report_environment.upper()
        if not rows:
            raise NoData(
                f"No {env} cost in the Cost Management export for {period} (the export's rows belong to other "
                f"environments, or have no environment tag)."
            )
        if env_summary["noEnvironment"]:
            largest = ", ".join(
                f"{x['resource']} ({x['service'] + ', ' if x.get('service') else ''}{x['cost']:.2f})"
                for x in env_summary["noEnvironmentLargest"]
            )
            env_policy.append(
                f"{env_summary['noEnvironment']:.2f} of cost has no environment (its resource group names "
                f"none, and no environment tag or -dev/-qa/-prod name suffix) and was left out of this "
                f"{env} report. Largest: {largest}. "
                "It appears in no environment's report, so it is charged to no one."
            )
        env_findings.extend(_environment_findings(env, env_summary, rules))
        env_rows.extend(_environment_finding_rows(env, env_summary, rules))
    notes = []
    if usage is None and usage_collector is not None:
        try:
            usage, notes = usage_collector(
                with_discovered(settings, rows, rules.foundry_project_tag), period
            )
        except Exception as exc:  # the report still runs; the platform keeps what needs usage; details go to the log
            from chargeback.usage import short_reason

            usage, notes = (
                {},
                [
                    f"Measured usage not collected ({short_reason(exc)}); the platform keeps the shared costs "
                    "that need it this month."
                ],
            )
            import logging

            logging.getLogger("aip.finops.report").warning(
                "measured usage not collected (%s): %s",
                type(exc).__name__,
                exc,
                exc_info=exc,
            )
    rep = build_report(rows, rules, period, usage or {})
    rep["warnings"].extend(env_notes + notes)
    rep["tagFindings"] = env_findings + rep.get("tagFindings", [])
    rep["tagFindingTable"] = sorted(
        env_rows + rep.get("tagFindingTable", []),
        key=lambda f: (-abs(f["cost"]), f["finding"], f["tag"], f["found"]),
    )
    rep["policy"] = env_policy + rep.get("policy", [])
    rep["attention"] = rep.get("attention", []) + _service_attention(notes, env_summary)
    rep["environment"] = env_summary
    rep["source"] = {"run": folder, "files": len(blobs), "rows": len(rows)}
    rep["exportCheck"] = export_check
    rep["exportComplete"] = export_check["complete"]
    rep["warnings"].extend(_export_warnings(export_check))
    rep["attention"] = rep.get("attention", []) + _export_attention(export_check)
    partial = periods.is_partial(period, today)
    label = periods.label(period)
    content = workbook.build(rep, label, partial)
    env_part = f"{settings.report_environment}-" if settings.report_environment else ""
    name = (
        f"aip-chargeback-{env_part}{period}{'-month-to-date' if partial else ''}.xlsx"
    )
    return ReportResult(period, label, partial, name, content, rep)


class _export_files:
    """Turns a failure while parsing export files (not a storage failure: those are explained already) into a clear
    error naming the period."""

    def __init__(self, period: str):
        self.period = period

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if exc is None or isinstance(exc, (ReportError, NoData)):
            return False
        raise ReportError(
            f"The export files for {self.period} couldn't be read ({type(exc).__name__}: {exc}).",
            500,
            kind="export-file",
            hint="The export may be incomplete or in an unexpected format: check its format (CSV or Parquet, "
            "FOCUS dataset), run it again, then retry.",
        ) from exc


def load_config():
    """Reads and checks the settings (from the environment) and the rules before anything touches Azure.
    Returns (settings, rules)."""
    import os

    url = (os.environ.get("EXPORTS_ACCOUNT_URL") or "").strip()
    if not url:
        raise ReportError(
            "The setting EXPORTS_ACCOUNT_URL is missing.",
            500,
            kind="configuration",
            hint="Add it under Settings > Environment variables (https://<storage account>"
            ".blob.core.windows.net), then retry.",
        )
    if not url.lower().startswith("https://"):
        raise ReportError(
            f"The setting EXPORTS_ACCOUNT_URL must start with https:// (it is {url!r}).",
            500,
            kind="configuration",
        )
    try:
        settings = Settings.from_env()
    except (ValueError, TypeError) as exc:
        raise ReportError(
            f"A setting has an invalid value ({exc}).",
            500,
            kind="configuration",
            hint="Check the numbers and lists under Settings > Environment variables.",
        ) from exc
    try:
        rules = Rules.load(settings.rules_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReportError(
            f"The allocation rules ({settings.rules_path}) couldn't be loaded "
            f"({type(exc).__name__}: {exc}).",
            500,
            kind="configuration",
            hint="The rules file is part of the code package: check the last release.",
        ) from exc
    return settings, rules


def load_mail_settings(env: dict | None = None) -> mailer.MailSettings:
    try:
        return (
            mailer.MailSettings.from_env(env)
            if env is not None
            else mailer.MailSettings.from_env()
        )
    except (ValueError, TypeError) as exc:
        raise ReportError(
            f"An email setting has an invalid value ({exc}).",
            500,
            kind="configuration",
            hint="Check the SMTP_* and REPORT_* settings under Settings > Environment variables.",
        ) from exc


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
        "totals": {
            k: t[k]
            for k in (
                "total",
                "chargedToUseCases",
                "sharedPool",
                "platformBaseline",
                "unattributed",
            )
        },
        "reconciles": result.report["reconciles"],
        "warnings": result.report["warnings"],
        "tagFindings": result.report.get("tagFindings", []),
        "policy": result.report.get("policy", []),
    }


class NotReconciled(RuntimeError):
    """The statement doesn't reconcile, and REPORT_SEND_WHEN_NOT_RECONCILED is false: nothing is sent."""


def send(
    exports_store,
    settings: Settings,
    rules: Rules,
    mail: mailer.MailSettings,
    spec: str | None,
    today: date | None = None,
    usage_collector=None,
    smtp_cls=None,
    smtp_ssl_cls=None,
    sleep=None,
    recipients=None,
) -> dict:
    """Builds the report for the period and emails it. Checks the email settings and recipients first, so a
    misconfiguration fails before any work is done. `recipients` overrides REPORT_RECIPIENTS for a test send (still
    filtered to the allowed domains; copies are then not sent). Returns counts only: no addresses, no costs."""
    mail.check()
    domains = mail.allowed_domains
    to, dropped = mailer.filter_recipients(
        mailer.split_addresses(recipients) if recipients else mail.recipients, domains
    )
    if not to:
        raise mailer.NoAllowedRecipients(
            f"No recipient is in the allowed domains ({', '.join(domains)}); nothing was sent."
        )
    cc, bcc = [], []
    if not recipients:  # a test send goes only to the given addresses
        taken = {a.lower() for a in to}
        cc, dropped_cc = mailer.filter_recipients(
            [a for a in mail.cc if a.lower() not in taken], domains
        )
        taken |= {a.lower() for a in cc}
        bcc, dropped_bcc = mailer.filter_recipients(
            [a for a in mail.bcc if a.lower() not in taken], domains
        )
        dropped += dropped_cc + dropped_bcc
    result = generate(
        exports_store, settings, rules, spec, today, usage_collector=usage_collector
    )
    if not mailer.matches_bill(result.report) and not mail.send_when_not_reconciled:
        raise NotReconciled(
            f"The {result.period_label} statement does not reconcile with the Azure bill; "
            "nothing was sent (REPORT_SEND_WHEN_NOT_RECONCILED is false)."
        )
    attach, reason = mail.attach_workbook, ""
    if not attach:
        reason = "attachments are switched off"
    elif len(result.content) > mail.max_attachment_mb * 1024 * 1024:
        attach, reason = (
            False,
            f"it is larger than the {mail.max_attachment_mb:g} MB limit",
        )
    message = mailer.build_message(result, mail, to, cc, bcc, attach, reason)
    kwargs = {
        k: v
        for k, v in (
            ("smtp_cls", smtp_cls),
            ("smtp_ssl_cls", smtp_ssl_cls),
            ("sleep", sleep),
        )
        if v is not None
    }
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
        "tagFindings": len(result.report.get("tagFindings", [])),
        "policy": len(result.report.get("policy", [])),
    }


def send_from_env(
    spec: str | None, recipients=None
) -> dict:  # pragma: no cover - needs Azure
    from chargeback.store import BlobStore
    from chargeback.usage import collect_from_env

    settings, rules = load_config()
    mail = load_mail_settings()
    return send(
        _blob_store(BlobStore, settings),
        settings,
        rules,
        mail,
        spec,
        usage_collector=collect_from_env,
        recipients=recipients,
    )


def generate_from_env(
    spec: str | None,
) -> ReportResult:  # pragma: no cover - needs Azure
    from chargeback.store import BlobStore
    from chargeback.usage import collect_from_env

    settings, rules = load_config()
    return generate(
        _blob_store(BlobStore, settings),
        settings,
        rules,
        spec,
        usage_collector=collect_from_env,
    )


def _blob_store(cls, settings: Settings):
    """Creates the Azure store; a failure here (for example an invalid address) is explained like any other."""
    try:
        return cls(settings.exports_account_url, settings.exports_container)
    except Exception as exc:
        raise ReportError(
            f"The export storage couldn't be opened ({type(exc).__name__}: {exc}).",
            500,
            kind="configuration",
            hint="Check EXPORTS_ACCOUNT_URL and EXPORTS_CONTAINER.",
        ) from exc
