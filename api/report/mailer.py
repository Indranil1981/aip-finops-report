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


def subject(result, settings: MailSettings) -> str:
    rep = result.report
    return settings.subject_template.format(
        prefix=settings.subject_prefix,
        period=result.period,
        period_label=result.period_label,
        environment=f" ({rep['environment']['environment'].upper()})"
        if rep.get("environment")
        else "",
        month_to_date=" (month to date)" if result.partial else "",
        total=f"{rep['totals']['total']:,.2f}",
        currency=rep.get("currency", ""),
    )


def build_message(
    result,
    settings: MailSettings,
    to: list[str],
    cc=(),
    bcc=(),
    attach: bool = True,
    no_attachment_reason: str = "",
) -> EmailMessage:
    """The email: optional intro, a short summary in plain text and HTML, and the workbook attached (when allowed)."""
    rep, t = result.report, result.report["totals"]
    cur = rep.get("currency", "")
    when = " (month to date)" if result.partial else ""
    lines = [
        ("Total cost", _money(t["total"], cur)),
        ("Charged to use cases", _money(t["chargedToUseCases"], cur)),
        ("Kept by the platform", _money(t["platformBaseline"], cur)),
        ("Unattributed (missing tags)", _money(t["unattributed"], cur)),
    ]
    status = (
        "The statement reconciles with the Azure bill."
        if rep["reconciles"]
        else "WARNING: the statement does not reconcile with the Azure bill. See the Notes sheet."
    )
    warnings, limit = rep.get("warnings", []), settings.max_notes
    shown = warnings[:limit]
    attachment_line = (
        "The workbook is attached."
        if attach
        else f"The workbook is not attached ({no_attachment_reason}). Ask the FinOps team for a copy, or download it from the report."
    )

    text = ([settings.intro, ""] if settings.intro else []) + [
        f"AI Platform chargeback report for {result.period_label}{when}.",
        "",
    ]
    text += [f"{k}: {v}" for k, v in lines]
    text += ["", status]
    if warnings and limit:
        text += ["", f"Notes ({len(warnings)}):"] + [f"- {w}" for w in shown]
        if len(warnings) > len(shown):
            text.append(
                f"- and {len(warnings) - len(shown)} more in the workbook's Notes sheet"
            )
    elif warnings:
        text += ["", f"Notes: {len(warnings)}, listed in the workbook's Notes sheet."]
    extra = [
        (
            len(rep.get("tagFindings", [])),
            "tag finding(s) against the tagging standard",
        ),
        (len(rep.get("policy", [])), "policy note(s)"),
        (len(rep.get("openDecisions", [])), "open decision(s)"),
    ]
    extra = [f"{n} {what}" for n, what in extra if n]
    if extra:
        text += ["", "Also in the Notes sheet: " + ", ".join(extra) + "."]
    text += ["", attachment_line]
    if settings.footer:
        text += ["", settings.footer]

    rows = "".join(
        f"<tr><td style='padding:2px 12px 2px 0'>{html.escape(k)}</td>"
        f"<td style='padding:2px 0;text-align:right'><b>{html.escape(v)}</b></td></tr>"
        for k, v in lines
    )
    notes = ""
    if warnings and limit:
        items = "".join(f"<li>{html.escape(w)}</li>" for w in shown)
        more = (
            f"<li>and {len(warnings) - len(shown)} more in the workbook's Notes sheet</li>"
            if len(warnings) > len(shown)
            else ""
        )
        notes = f"<p><b>Notes ({len(warnings)}):</b></p><ul>{items}{more}</ul>"
    elif warnings:
        notes = f"<p>Notes: {len(warnings)}, listed in the workbook's Notes sheet.</p>"
    intro_html = f"<p>{html.escape(settings.intro)}</p>" if settings.intro else ""
    footer_html = (
        f"<p style='color:#666;font-size:12px'>{html.escape(settings.footer)}</p>"
        if settings.footer
        else ""
    )
    body_html = (
        f"<html><body style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>{intro_html}"
        f"<p>AI Platform chargeback report for <b>{html.escape(result.period_label)}</b>{html.escape(when)}.</p>"
        f"<table>{rows}</table><p>{html.escape(status)}</p>{notes}"
        f"<p>{html.escape(attachment_line)}</p>{footer_html}</body></html>"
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
