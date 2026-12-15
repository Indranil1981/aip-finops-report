"""What each Function App entry point does, with no Azure Functions dependency, so every path can be tested.

function_app.py only connects these to Azure's triggers:
  report    GET/POST /api/report   builds the workbook; ?format=xlsx downloads it, otherwise a JSON summary
  send      POST     /api/send     builds the workbook and emails it now ("send now")
  scheduled timer (REPORT_SCHEDULE) builds the workbook for REPORT_PERIOD and emails it

Logs carry counts and status only: never recipient addresses, never cost figures.
"""

from __future__ import annotations

import json
import logging
import os
import smtplib
from dataclasses import dataclass, field

from . import mailer, service
from .errors import ReportError
from .periods import PeriodError

log = logging.getLogger("aip.finops.report")


@dataclass
class Response:
    status: int
    body: bytes
    mimetype: str = "application/json"
    headers: dict = field(default_factory=dict)


def _json(obj, status: int = 200) -> Response:
    return Response(status, json.dumps(obj).encode("utf-8"))


def _explained(exc: ReportError, what: str) -> Response:
    log.error("%s failed (%s): %s", what, exc.kind, exc.message)
    return _json(exc.payload(), exc.status)


def _unexpected(exc: Exception, what: str) -> Response:
    """Anything not foreseen: a 500 naming the error's type; the full details (traceback) go to the logs."""
    log.exception("%s failed unexpectedly (%s)", what, type(exc).__name__)
    return _json(
        {
            "error": f"The {what} failed unexpectedly ({type(exc).__name__}). "
            "The details are in Application Insights (exceptions).",
            "kind": "unexpected",
        },
        500,
    )


def default_period(env: dict | None = None) -> str:
    e = os.environ if env is None else env
    return (e.get("REPORT_PERIOD") or "previous-month").strip()


def _period(params: dict, body: dict, default: str) -> str:
    return (body or {}).get("period") or (params or {}).get("period") or default


def report(params: dict, body: dict, generate=None) -> Response:
    generate = generate or service.generate_from_env
    spec = _period(params, body, "previous-month")
    try:
        result = generate(spec)
    except PeriodError as exc:
        return _json({"error": str(exc), "kind": "period"}, 400)
    except service.NoData as exc:
        return _json({"error": str(exc), "kind": "no-data"}, 404)
    except ReportError as exc:
        return _explained(exc, "report")
    except Exception as exc:  # noqa: BLE001 - every failure gets a clear answer
        return _unexpected(exc, "report")
    log.info(
        "report built: period=%s bytes=%d reconciles=%s warnings=%d",
        result.period,
        len(result.content),
        result.report["reconciles"],
        len(result.report["warnings"]),
    )
    if (params or {}).get("format") == "xlsx":
        return Response(
            200,
            result.content,
            service.XLSX,
            {"Content-Disposition": f'attachment; filename="{result.file_name}"'},
        )
    return _json(service.to_payload(result))


def send(params: dict, body: dict, sender=None, env: dict | None = None) -> Response:
    """Send now. Optional body: {"period": "2026-11", "recipients": ["a@infineum.com"]}. Test recipients replace
    REPORT_RECIPIENTS for this one send and are still filtered to the allowed domains."""
    sender = sender or service.send_from_env
    spec = _period(params, body, default_period(env))
    recipients = (body or {}).get("recipients") or None
    try:
        summary = sender(spec, recipients) if recipients else sender(spec)
    except PeriodError as exc:
        return _json({"error": str(exc), "kind": "period"}, 400)
    except service.NoData as exc:
        return _json({"error": str(exc), "kind": "no-data"}, 404)
    except mailer.NoAllowedRecipients as exc:
        return _json({"error": str(exc), "kind": "recipients"}, 422)
    except service.NotReconciled as exc:
        return _json({"error": str(exc), "kind": "not-reconciled"}, 409)
    except mailer.EmailNotConfigured as exc:
        return _json(
            {
                "error": str(exc),
                "kind": "email-not-configured",
                "hint": "Until email is configured, download the workbook from /api/report?format=xlsx.",
            },
            503,
        )
    except ReportError as exc:
        return _explained(exc, "send")
    except (smtplib.SMTPException, OSError) as exc:
        log.error("email not sent: %s", exc.__class__.__name__)
        return _json(
            {
                "error": f"The mail server did not accept the email ({exc.__class__.__name__}: {exc}).",
                "kind": "mail-server",
                "hint": "Check SMTP_HOST, SMTP_PORT and SMTP_SECURITY, and that the mail route accepts "
                "the sender.",
            },
            502,
        )
    except Exception as exc:  # noqa: BLE001 - every failure gets a clear answer
        return _unexpected(exc, "send")
    _log_sent(
        summary,
        trigger="send now (test recipients)" if summary.get("testSend") else "send now",
    )
    return _json(summary)


def scheduled(past_due: bool = False, sender=None, env: dict | None = None) -> dict:
    """The monthly run. Errors are not caught: the run is then recorded as failed, and the failure alert fires."""
    sender = sender or service.send_from_env
    if past_due:
        log.warning("The scheduled run started late (past due); sending now.")
    try:
        summary = sender(default_period(env))
    except ReportError as exc:
        log.error("scheduled run failed (%s): %s %s", exc.kind, exc.message, exc.hint)
        raise
    except (
        PeriodError,
        service.NoData,
        mailer.NoAllowedRecipients,
        service.NotReconciled,
        mailer.EmailNotConfigured,
    ) as exc:
        log.error("scheduled run failed: %s", exc)
        raise
    except Exception as exc:
        log.exception("scheduled run failed unexpectedly (%s)", type(exc).__name__)
        raise
    _log_sent(summary, trigger="schedule")
    return summary


def _log_sent(summary: dict, trigger: str) -> None:
    log.info(
        "report sent (%s): period=%s sent=%d dropped=%d refused=%d reconciles=%s warnings=%d",
        trigger,
        summary["period"],
        summary["recipientsSent"],
        summary["recipientsDropped"],
        summary["recipientsRefused"],
        summary["reconciles"],
        summary["warnings"],
    )
    if summary["recipientsDropped"]:
        log.warning(
            "%d recipient(s) outside the allowed domain were dropped.",
            summary["recipientsDropped"],
        )
    if summary["recipientsRefused"]:
        log.warning(
            "The mail server refused %d recipient(s).", summary["recipientsRefused"]
        )
    if summary.get("attached") is False:
        log.warning(
            "The workbook was not attached (switched off, or larger than the size limit)."
        )
