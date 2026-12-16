"""Emails the report through an SMTP server (for example Amazon SES or a company mail relay).

Standard library only. Every behaviour comes from app settings, so a change to the email is a settings change,
never a code release (docs/email.md lists them all):

  Mail server   SMTP_HOST, SMTP_PORT (587), SMTP_SECURITY (starttls | ssl | none), SMTP_USERNAME, SMTP_PASSWORD
                (Key Vault references; both empty for a server that allows the sender by IP address),
                SMTP_TIMEOUT_SECONDS (30), SMTP_RETRIES (2), SMTP_RETRY_DELAY_SECONDS (5), SMTP_EHLO_NAME
  Who           REPORT_SENDER, REPORT_SENDER_NAME, REPORT_RECIPIENTS, REPORT_CC, REPORT_BCC, REPORT_REPLY_TO,
                REPORT_ALLOWED_DOMAINS (or REPORT_ALLOWED_DOMAIN): every address outside them is dropped
  What          REPORT_SUBJECT_PREFIX, REPORT_SUBJECT_TEMPLATE, REPORT_INTRO, REPORT_FOOTER, REPORT_MAX_NOTES (10),
                REPORT_ATTACH_WORKBOOK (true), REPORT_MAX_ATTACHMENT_MB (10), REPORT_SEND_WHEN_NOT_RECONCILED (true)

Certificate checks on encrypted connections are always on, deliberately not configurable.
"""

from __future__ import annotations

import html
import os
import re
import smtplib
import socket
import ssl
import string
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

XLSX_TYPE = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
SECURITY_MODES = ("starttls", "ssl", "none")
DEFAULT_SUBJECT = "{prefix}{environment}: {period_label}{month_to_date}"  # environment: " (DEV)", or empty
DEFAULT_FOOTER = "This email was sent automatically by the AI Platform FinOps report."
DEFAULT_GREETING = "Dear all,"
DEFAULT_SIGN_OFF = "Thanks and Regards,\nDT AI Platform Team"  # "\n" starts a new line
SUBJECT_FIELDS = (
    "prefix",
    "environment",
    "period",
    "period_label",
    "month_to_date",
    "total",
    "currency",
)


class EmailNotConfigured(RuntimeError):
    """A required email setting is missing, or a setting has an invalid value."""


class NoAllowedRecipients(RuntimeError):
    """No recipient is in the allowed domains, so nothing is sent."""


def split_addresses(text) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(a).strip() for a in text if str(a).strip()]
    return [a.strip() for a in re.split(r"[;,\s]+", text or "") if a.strip()]


def _domains(*texts) -> tuple:
    out = []
    for t in texts:
        for d in re.split(r"[;,\s]+", t or ""):
            d = d.strip().lstrip("@").lower()
            if d and d not in out:
                out.append(d)
    return tuple(out)


@dataclass
class MailSettings:
    host: str = ""
    port: int = 587
    security: str = "starttls"
    username: str = ""
    password: str = ""
    sender: str = ""
    sender_name: str = ""
    recipients: tuple = ()
    cc: tuple = ()
    bcc: tuple = ()
    reply_to: str = ""
    allowed_domains: tuple = ()
    subject_prefix: str = "AI Platform chargeback"
    subject_template: str = DEFAULT_SUBJECT
    intro: str = ""
    footer: str = DEFAULT_FOOTER
    greeting: str = DEFAULT_GREETING
    sign_off: str = DEFAULT_SIGN_OFF
    max_notes: int = 10
    attach_workbook: bool = True
    max_attachment_mb: float = 10.0
    send_when_not_reconciled: bool = True
    timeout: int = 30
    retries: int = 2
    retry_delay: float = 5.0
    ehlo_name: str = ""
    parse_errors: tuple = field(default=(), repr=False)

    # Kept for older settings and callers: one allowed domain.
    @property
    def allowed_domain(self) -> str:
        return self.allowed_domains[0] if self.allowed_domains else ""

    @classmethod
    def from_env(cls, env: dict | None = None) -> MailSettings:
        e = os.environ if env is None else env
        errors = []

        def text(name, default=""):
            v = e.get(name)
            return default if v is None or not str(v).strip() else str(v).strip()

        def number(name, default, kind=int):
            raw = text(name)
            if not raw:
                return default
            try:
                return kind(raw)
            except ValueError:
                errors.append(f"{name} must be a number, not {raw!r}")
                return default

        def flag(name, default):
            raw = text(name).lower()
            if not raw:
                return default
            if raw in ("true", "yes", "1", "on"):
                return True
            if raw in ("false", "no", "0", "off"):
                return False
            errors.append(f"{name} must be true or false, not {raw!r}")
            return default

        return cls(
            host=text("SMTP_HOST"),
            port=number("SMTP_PORT", 587),
            security=text("SMTP_SECURITY", "starttls").lower(),
            username=text("SMTP_USERNAME"),
            password=e.get("SMTP_PASSWORD") or "",
            sender=text("REPORT_SENDER"),
            sender_name=text("REPORT_SENDER_NAME"),
            recipients=tuple(split_addresses(e.get("REPORT_RECIPIENTS"))),
            cc=tuple(split_addresses(e.get("REPORT_CC"))),
            bcc=tuple(split_addresses(e.get("REPORT_BCC"))),
            reply_to=text("REPORT_REPLY_TO"),
            allowed_domains=_domains(
                e.get("REPORT_ALLOWED_DOMAINS"), e.get("REPORT_ALLOWED_DOMAIN")
            ),
            subject_prefix=text("REPORT_SUBJECT_PREFIX", "AI Platform chargeback"),
            subject_template=text("REPORT_SUBJECT_TEMPLATE", DEFAULT_SUBJECT),
            intro=text("REPORT_INTRO"),
            footer=text("REPORT_FOOTER", DEFAULT_FOOTER),
            greeting=text("REPORT_GREETING", DEFAULT_GREETING),
            sign_off=text("REPORT_SIGN_OFF", DEFAULT_SIGN_OFF).replace(
                "\\n", "\n"
            ),  # "\n" in the setting: a new line
            max_notes=number("REPORT_MAX_NOTES", 10),
            attach_workbook=flag("REPORT_ATTACH_WORKBOOK", True),
            max_attachment_mb=number("REPORT_MAX_ATTACHMENT_MB", 10.0, float),
            send_when_not_reconciled=flag("REPORT_SEND_WHEN_NOT_RECONCILED", True),
            timeout=number("SMTP_TIMEOUT_SECONDS", 30),
            retries=number("SMTP_RETRIES", 2),
            retry_delay=number("SMTP_RETRY_DELAY_SECONDS", 5.0, float),
            ehlo_name=text("SMTP_EHLO_NAME"),
            parse_errors=tuple(errors),
        )

    def check(self) -> None:
        """Raises EmailNotConfigured naming every missing or invalid setting, before any work is done."""
        problems = list(self.parse_errors)
        for name, value in (
            ("SMTP_HOST", self.host),
            ("REPORT_SENDER", self.sender),
            ("REPORT_RECIPIENTS", self.recipients),
            ("REPORT_ALLOWED_DOMAINS (or REPORT_ALLOWED_DOMAIN)", self.allowed_domains),
        ):
            if not value:
                problems.append(f"{name} is not set")
        if self.security not in SECURITY_MODES:
            problems.append(
                f"SMTP_SECURITY must be one of {', '.join(SECURITY_MODES)}, not {self.security!r}"
            )
        if not 0 < self.port < 65536:
            problems.append("SMTP_PORT must be a port number")
        if bool(self.username) != bool(self.password):
            problems.append(
                "SMTP_USERNAME and SMTP_PASSWORD must both be set, or both left empty"
            )
        for name, value, low, high in (
            ("SMTP_TIMEOUT_SECONDS", self.timeout, 5, 300),
            ("SMTP_RETRIES", self.retries, 0, 5),
            ("SMTP_RETRY_DELAY_SECONDS", self.retry_delay, 0, 300),
            ("REPORT_MAX_NOTES", self.max_notes, 0, 100),
            ("REPORT_MAX_ATTACHMENT_MB", self.max_attachment_mb, 0.1, 100),
        ):
            if not low <= value <= high:
                problems.append(f"{name} must be between {low} and {high}")
        try:
            used = {
                f for _, f, _, _ in string.Formatter().parse(self.subject_template) if f
            }
        except ValueError as exc:
            used = set()
            problems.append(f"REPORT_SUBJECT_TEMPLATE is not valid ({exc})")
        unknown = used - set(SUBJECT_FIELDS)
        if unknown:
            problems.append(
                f"REPORT_SUBJECT_TEMPLATE uses unknown placeholder(s) {sorted(unknown)}; "
                f"allowed: {', '.join('{' + f + '}' for f in SUBJECT_FIELDS)}"
            )
        if (
            self.reply_to
            and not filter_recipients([self.reply_to], self.allowed_domains)[0]
        ):
            problems.append("REPORT_REPLY_TO must be in the allowed domains")
        if problems:
            raise EmailNotConfigured(
                "Email is not configured: " + "; ".join(problems) + "."
            )


def filter_recipients(addresses, allowed_domains) -> tuple[list[str], list[str]]:
    """Keeps addresses in the allowed domains (case-insensitive, exact domain), without duplicates."""
    domains = (
        _domains(allowed_domains)
        if isinstance(allowed_domains, str)
        else tuple(
            d.strip().lstrip("@").lower()
            for d in (allowed_domains or ())
            if d and d.strip()
        )
    )
    allowed, dropped, seen = [], [], set()
    for a in addresses:
        key = a.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        local, _, dom = key.rpartition("@")
        (allowed if local and dom in domains else dropped).append(a.strip())
    return allowed, dropped


def _money(value, currency: str) -> str:
    return f"{value:,.2f} {currency}".strip()


def environment_name(rep: dict) -> str:
    """The report's environment in capitals (DEV, QA, PROD), or "" for a report over every environment.
    rep["environment"] is the environment summary (a dict, set when REPORT_ENVIRONMENT is set), not a name."""
    summary = rep.get("environment") or {}
    return (summary.get("environment") or "").upper()


def subject(result, settings: MailSettings) -> str:
    rep = result.report
    env = environment_name(rep)
    return settings.subject_template.format(
        prefix=settings.subject_prefix,
        period=result.period,
        period_label=result.period_label,
        environment=f" ({env})" if env else "",
        month_to_date=" (month to date)" if result.partial else "",
        total=f"{rep['totals']['total']:,.2f}",
        currency=rep.get("currency", ""),
    )


COLOURS = {
    "Charged to use cases": "#2E75B6",
    "Kept by the platform": "#9DC3E6",
    "Awaiting mapping": "#F4B183",
    "Unattributed": "#BFBFBF",
}
ATTENTION_LIMIT = (
    3  # stakeholders see at most three lines; everything else is in the workbook
)
WIDTH = 600  # the dashboard's width in pixels (a common width for email)
COLUMN_PX, GAP_PX = 290, 20  # two columns side by side, so everything fits on one page
BAR_PX = 110  # the longest bar in a column, in pixels
NAME_PX = 95  # the name beside each bar
HEADER_BG, TILE_BG = "#1F3864", "#EEF3F9"
SERVICE_COLOUR, DAILY_COLOUR = "#5B9BD5", "#2E75B6"
DAILY_LEVELS, DAILY_CELL_PX = 4, 8  # the daily chart: 4 levels of 8 pixels
TOP_N = 3  # the top services and shared resources shown


def cost_split(rep: dict) -> list:
    """Where the cost went: the parts that add up to the total, largest meaning first. Zero parts are left out."""
    t = rep["totals"]
    parts = [
        ("Charged to use cases", t["chargedToUseCases"]),
        (
            "Kept by the platform",
            round(t["platformBaseline"] + t.get("keptByPlatform", 0.0), 2),
        ),
        ("Awaiting mapping", t.get("awaitingMapping", 0.0)),
        ("Unattributed", t["unattributed"]),
    ]
    return [(label, amount) for label, amount in parts if amount]


def share_text(amount: float, total: float) -> str:
    """A part's share of the total for people: "57%", or "<1%" for a real amount that would round to 0%."""
    if not total:
        return ""
    pct = 100 * amount / total
    return "<1%" if 0 < abs(pct) < 0.5 else f"{pct:.0f}%"


def matches_bill(rep: dict) -> bool:
    """Whether the figures match the Azure bill: the statement reconciles with the export read, the whole export run was
    read (checked against its manifest, when it has one), and every cost in it could be read."""
    check = rep.get("exportCheck") or {}
    return (
        bool(rep.get("reconciles"))
        and rep.get("exportComplete") is not False
        and not (check.get("unreadableCosts") or {}).get("rows")
    )


def attention(rep: dict, limit: int) -> list:
    """At most `limit` lines that matter, critical first, then the largest amounts."""
    order = {"critical": 0, "high": 1}
    items = sorted(
        rep.get("attention", []),
        key=lambda a: (order.get(a.get("severity"), 9), -abs(a.get("amount") or 0)),
    )
    return [a["text"] for a in items[:limit]]


SERVICE_NAMES = {  # the tagging standard's service values, in plain words for business readers
    "app-runtime": "Applications",
    "ai-gateway": "AI gateway",
    "model-hosting": "AI models",
    "knowledge-retrieval": "Search",
    "document-store": "Document storage",
    "data-platform": "Databases",
    "integration": "Integration",
    "secrets": "Security keys",
    "observability": "Monitoring",
    "container-registry": "Container images",
    "network": "Networking",
    "security": "Security",
}


def kpis(rep: dict) -> list:
    """The four headline figures: (label, amount). Not yet assigned = awaiting mapping + unattributed."""
    t = rep["totals"]
    return [
        ("Total cost", t["total"]),
        ("Charged to use cases", t["chargedToUseCases"]),
        (
            "Held by the platform",
            round(t["platformBaseline"] + t.get("keptByPlatform", 0.0), 2),
        ),
        (
            "Not yet assigned",
            round(t.get("awaitingMapping", 0.0) + t["unattributed"], 2),
        ),
    ]


def top_services(rep: dict, n: int = TOP_N) -> list:
    """What the money is spent on: the whole platform's cost by service, in plain words, largest first."""
    totals = {}
    b = rep.get("breakdowns", {})
    for x in b.get("byService", []) + b.get("sharedByService", []):
        name = SERVICE_NAMES.get(
            x["service"], (x["service"] or "Other").replace("-", " ").capitalize()
        )
        totals[name] = totals.get(name, 0.0) + x["cost"]
    return sorted(
        ((k, round(v, 2)) for k, v in totals.items() if v),
        key=lambda kv: (-kv[1], kv[0]),
    )[:n]


def _day_label(day: str) -> str:
    months = (
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    )
    return f"{int(day[8:10])} {months[int(day[5:7]) - 1]}" if len(day) >= 10 else day


def _bars(items: list, cur: str, total: float, colour: str) -> str:
    """Rows of name, bar and amount inside one panel column: [(name, amount)], the longest bar BAR_PX pixels."""
    largest = max((a for _, a in items), default=0.0) or 1.0
    rows = ""
    for name, amount in items:
        w = max(1, round(BAR_PX * max(amount, 0.0) / largest))
        rows += (
            f"<tr><td width='{NAME_PX}' style='padding:3px 6px 3px 0;font-size:12px'>{html.escape(name)}</td>"
            f"<td width='{BAR_PX}' style='padding:3px 0'><table cellpadding='0' cellspacing='0'><tr>"
            f"<td width='{w}' height='12' bgcolor='{colour}' style='font-size:1px;line-height:1px'>&nbsp;</td>"
            f"</tr></table></td>"
            f"<td style='padding:3px 0 3px 6px;font-size:12px;white-space:nowrap'><b>{html.escape(_money(amount, cur))}</b> "
            f"<span style='color:#666'>{share_text(amount, total)}</span></td></tr>"
        )
    return f"<table width='{COLUMN_PX}' cellpadding='0' cellspacing='0'>{rows}</table>"


def _daily_chart(daily: list) -> str:
    """Daily cost as a column chart: a grid of table cells, each column filled from the bottom to its level."""
    if not daily:
        return ""
    top = max(d["cost"] for d in daily) or 1.0
    width = max(3, min(9, (COLUMN_PX - 10) // len(daily)))
    levels = [round(DAILY_LEVELS * max(d["cost"], 0.0) / top) for d in daily]
    grid = "".join(
        "<tr>"
        + "".join(
            f"<td width='{width}' height='{DAILY_CELL_PX}'"
            + (f" bgcolor='{DAILY_COLOUR}'" if lvl >= DAILY_LEVELS - r else "")
            + f" style='height:{DAILY_CELL_PX}px;font-size:1px;line-height:1px;mso-line-height-rule:exactly;"
            "border-right:1px solid #FFFFFF'>&nbsp;</td>"
            for lvl in levels
        )
        + "</tr>"
        for r in range(DAILY_LEVELS)
    )
    return f"<table class='daily' cellpadding='0' cellspacing='0' style='border-collapse:collapse'>{grid}</table>"


def _panel(title: str, body: str) -> str:
    return f"<p style='margin:0 0 6px;font-size:13px;color:#1F3864'><b>{html.escape(title)}</b></p>{body}"


def build_message(
    result,
    settings: MailSettings,
    to: list[str],
    cc=(),
    bcc=(),
    attach: bool = True,
    no_attachment_reason: str = "",
) -> EmailMessage:
    """The email for business stakeholders, on one page, each figure once: the month and whether the figures match the
    Azure bill; four headline figures; then two columns: cost by use case beside daily cost, and what the money is
    spent on beside the points to note. Plain words throughout; every detail is in the attached workbook."""
    rep, t = result.report, result.report["totals"]
    cur = rep.get("currency", "")
    when = " (month to date)" if result.partial else ""
    total = t["total"] or 0.0
    ok = matches_bill(rep)  # the statement reconciles and the whole export was read
    matches = "Matches the Azure bill" if ok else "Doesn't match the Azure bill"
    notes = attention(rep, min(ATTENTION_LIMIT, settings.max_notes))
    use_cases = [
        (s["workloadid"].upper(), s["total"]) for s in rep.get("statement", [])
    ]
    daily = rep.get("daily", [])
    services = top_services(rep)
    env = environment_name(rep)
    month = f"{result.period_label}{when}" + (f" · {env}" if env else "")
    attachment_line = (
        "The full workbook, with every detail, is attached."
        if attach
        else f"The workbook is not attached ({no_attachment_reason}). Ask the FinOps team for a copy, or download it from the report."
    )
    opening = (
        f"Please find below the latest AI Platform cost summary. {attachment_line}"
    )
    sign_off = [line.strip() for line in settings.sign_off.split("\n") if line.strip()]
    average = sum(d["cost"] for d in daily) / len(daily) if daily else 0.0
    daily_caption = (
        f"{_day_label(daily[0]['day'])} to {_day_label(daily[-1]['day'])}, average {_money(average, cur)} a day"
        if daily
        else ""
    )

    # ---------------------------------------------------------------- plain text: the same content
    text = ([settings.greeting, ""] if settings.greeting else []) + [opening, ""]
    text += [settings.intro, ""] if settings.intro else []
    text += [
        f"{month}: the figures {'match' if ok else 'do NOT match'} the Azure bill."
    ]
    text += [
        f"  {label:<22}{_money(a, cur):>14}  {share_text(a, total) if label != 'Total cost' else ''}".rstrip()
        for label, a in kpis(rep)
    ]
    if use_cases:
        text += ["", "Cost by use case:"] + [
            f"  {n:<22}{_money(a, cur):>14}  {share_text(a, total)}"
            for n, a in use_cases
        ]
    if daily:
        text += ["", f"Daily cost: {daily_caption}."]
    if services:
        text += ["", "What the money is spent on:"] + [
            f"  {n:<22}{_money(a, cur):>14}  {share_text(a, total)}"
            for n, a in services
        ]
    text += ["", "Points to note:"] + (
        [f"- {a}" for a in notes] or ["- Nothing needs attention this month."]
    )
    if sign_off:
        text += [""] + sign_off
    if settings.footer:
        text += ["", settings.footer]

    # ---------------------------------------------------------------- HTML: one page, two columns
    header = (
        f"<table width='{WIDTH}' cellpadding='0' cellspacing='0'><tr>"
        f"<td bgcolor='{HEADER_BG}' style='padding:10px 14px;color:#FFFFFF;font-size:15px'><b>AI Platform cost summary</b>"
        f"<br><span style='font-size:12px'>{html.escape(month)}</span></td>"
        f"<td width='170' bgcolor='{'#1E7B34' if ok else '#C00000'}' align='center' style='color:#FFFFFF;font-size:12px'>"
        f"<b>{matches}</b></td></tr></table>"
    )
    tiles = "".join(
        ("<td width='8' style='font-size:1px'>&nbsp;</td>" if i else "")
        + f"<td width='{(WIDTH - 24) // 4}' bgcolor='{TILE_BG}' valign='top' style='padding:8px 10px'>"
        f"<span style='color:#555;font-size:11px'>{html.escape(label)}</span><br>"
        f"<span style='font-size:16px;color:#1F3864'><b>{html.escape(_money(amount, cur))}</b></span><br>"
        f"<span style='color:#666;font-size:11px'>{share_text(amount, total) + ' of the total' if label != 'Total cost' else '&nbsp;'}</span></td>"
        for i, (label, amount) in enumerate(kpis(rep))
    )
    tiles = f"<table width='{WIDTH}' cellpadding='0' cellspacing='0' style='margin-top:10px'><tr>{tiles}</tr></table>"
    left_top = (
        _panel("Cost by use case", _bars(use_cases, cur, total, "#2E75B6"))
        if use_cases
        else ""
    )
    right_top = (
        _panel(
            "Daily cost",
            _daily_chart(daily)
            + f"<p style='margin:4px 0 0;color:#666;font-size:11px'>"
            f"{html.escape(daily_caption)}</p>",
        )
        if daily
        else ""
    )
    left_bottom = (
        _panel(
            "What the money is spent on", _bars(services, cur, total, SERVICE_COLOUR)
        )
        if services
        else ""
    )
    right_bottom = _panel(
        "Points to note",
        "<ul style='margin:0;padding-left:16px'>"
        + "".join(
            f"<li style='font-size:12px;margin-bottom:4px'>{html.escape(a)}</li>"
            for a in notes
        )
        + "</ul>"
        if notes
        else "<p style='margin:0;font-size:12px'>Nothing needs attention this month.</p>",
    )
    columns = (
        f"<table width='{WIDTH}' cellpadding='0' cellspacing='0' style='margin-top:16px'>"
        f"<tr><td width='{COLUMN_PX}' valign='top'>{left_top}</td><td width='{GAP_PX}'>&nbsp;</td>"
        f"<td width='{COLUMN_PX}' valign='top'>{right_top}</td></tr>"
        f"<tr><td colspan='3' height='16' style='font-size:1px'>&nbsp;</td></tr>"
        f"<tr><td width='{COLUMN_PX}' valign='top'>{left_bottom}</td><td width='{GAP_PX}'>&nbsp;</td>"
        f"<td width='{COLUMN_PX}' valign='top'>{right_bottom}</td></tr></table>"
    )
    greeting_html = (
        f"<p>{html.escape(settings.greeting)}</p>" if settings.greeting else ""
    )
    intro_html = f"<p>{html.escape(settings.intro)}</p>" if settings.intro else ""
    sign_off_html = (
        f"<p style='margin-top:18px'>{'<br>'.join(html.escape(line) for line in sign_off)}</p>"
        if sign_off
        else ""
    )
    footer_html = (
        f"<p style='color:#888;font-size:11px'>{html.escape(settings.footer)}</p>"
        if settings.footer
        else ""
    )
    body_html = (
        f"<html><head><meta http-equiv='Content-Type' content='text/html; charset=utf-8'></head>"
        f"<body style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#222'>{greeting_html}"
        f"<p>{html.escape(opening)}</p>{intro_html}{header}{tiles}{columns}{sign_off_html}{footer_html}</body></html>"
    )

    msg = EmailMessage()
    msg["Subject"] = subject(result, settings)
    msg["From"] = (
        formataddr((settings.sender_name, settings.sender))
        if settings.sender_name
        else settings.sender
    )
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(
            bcc
        )  # smtplib uses it for delivery and never transmits the header
    if settings.reply_to:
        msg["Reply-To"] = settings.reply_to
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=settings.sender.rpartition("@")[2] or None)
    msg.set_content("\n".join(text))
    msg.add_alternative(body_html, subtype="html")
    if attach:
        msg.add_attachment(
            result.content,
            maintype=XLSX_TYPE[0],
            subtype=XLSX_TYPE[1],
            filename=result.file_name,
        )
    return msg


def _temporary(exc: BaseException) -> bool:
    """Worth retrying: connection problems and 4xx (temporary) server replies. 5xx replies are permanent."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return False
    if isinstance(exc, smtplib.SMTPResponseException):
        return 400 <= exc.smtp_code < 500
    return isinstance(
        exc,
        (
            smtplib.SMTPServerDisconnected,
            smtplib.SMTPConnectError,
            ConnectionError,
            TimeoutError,
            socket.timeout,
            socket.gaierror,
        ),
    )


def _send_once(message, settings, smtp_cls, smtp_ssl_cls) -> dict:
    context = ssl.create_default_context()
    kwargs = {"timeout": settings.timeout}
    if settings.ehlo_name:
        kwargs["local_hostname"] = settings.ehlo_name
    if settings.security == "ssl":
        conn = smtp_ssl_cls(settings.host, settings.port, context=context, **kwargs)
    else:
        conn = smtp_cls(settings.host, settings.port, **kwargs)
    try:
        conn.ehlo()
        if settings.security == "starttls":
            conn.starttls(context=context)
            conn.ehlo()
        if settings.username:
            conn.login(settings.username, settings.password)
        refused = conn.send_message(message) or {}
    except Exception:
        try:
            conn.close()
        except Exception:  # closing must never hide the original error
            pass
        raise
    try:
        conn.quit()  # the message is already accepted: a failure here is not retried
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
    return refused


def send(
    message: EmailMessage,
    settings: MailSettings,
    smtp_cls=smtplib.SMTP,
    smtp_ssl_cls=smtplib.SMTP_SSL,
    sleep=time.sleep,
) -> dict:
    """Sends the message, retrying temporary failures (SMTP_RETRIES times, waiting SMTP_RETRY_DELAY_SECONDS, then
    longer each time). Returns the recipients the server refused ({} when all were accepted). Permanent failures, and
    temporary ones that outlast the retries, propagate, so the run is recorded as failed and the alert fires."""
    attempts = settings.retries + 1
    for attempt in range(1, attempts + 1):
        try:
            return _send_once(message, settings, smtp_cls, smtp_ssl_cls)
        except Exception as exc:
            if attempt == attempts or not _temporary(exc):
                raise
            sleep(settings.retry_delay * attempt)
    return {}  # not reached
