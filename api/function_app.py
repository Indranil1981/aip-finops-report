"""Azure Functions app (Python v2 model): builds the chargeback Excel report on request.

Called by the Logic App, which owns the schedule, recipients and email. One endpoint:
  POST /api/report        body {"period": "previous-month" | "month-to-date" | "YYYY-MM"}
                          returns JSON with the workbook in base64 (for the email attachment) and key figures
  GET  /api/report?period=2026-11&format=xlsx    returns the workbook itself (for testing in a browser)
  GET  /api/health        liveness check (no data, no key needed)

Access: function key (x-functions-key header or ?code=), kept as a secure parameter in the Logic App.
"""
import json
import logging

import azure.functions as func

from report import service
from report.periods import PeriodError

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)


def _json(body, status=200):
    return func.HttpResponse(json.dumps(body), status_code=status, mimetype="application/json")


@app.route(route="report", methods=["GET", "POST"])
def report(req: func.HttpRequest) -> func.HttpResponse:
    try:
        body = req.get_json() or {}
    except ValueError:
        body = {}
    spec = body.get("period") or req.params.get("period") or "previous-month"
    try:
        result = service.generate_from_env(spec)
    except PeriodError as exc:
        return _json({"error": str(exc)}, 400)
    except service.NoData as exc:
        return _json({"error": str(exc)}, 404)
    logging.info("report built: %s (%d bytes, reconciles=%s, warnings=%d)", result.period, len(result.content),
                 result.report["reconciles"], len(result.report["warnings"]))
    if req.params.get("format") == "xlsx":
        return func.HttpResponse(result.content, mimetype=service.XLSX,
                                 headers={"Content-Disposition": f'attachment; filename="{result.file_name}"'})
    return _json(service.to_payload(result))


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    return _json({"status": "ok"})
